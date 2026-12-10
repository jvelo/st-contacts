"""Interactions other Suite apps report: shares, emails, invitations...

Each kind weighs what ``INTERACTION_KINDS`` says. One call is one event (a
share, a message, an invitation) and its items are the people or groups in
it: past ``INTERACTION_MASS_THRESHOLD`` of them, each one weighs less, since
a message to 200 people says little about any of them.

An item names a contact or group by the uid of its card (an app that picked
it from the search) or by email address (an app that only knows addresses,
like Messages): ``resolve_email`` finds the row behind an address. A uid
doesn't say whether it is a contact or a group, and doesn't need to: ids
are random UUIDs, so one exists in at most one of the two tables.

An address that matches nothing becomes a collected row ("Other contacts")
for the kinds in ``OTHER_CONTACTS_KINDS``. Collected rows are contacts, so
the next report of any kind finds them.
"""

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Case, IntegerField, Value, When
from django.utils import timezone

from core import models
from core.enums import Scope
from core.services import address_book, user_transactions

CONTACT = "contact"
GROUP = "group"
UID = "uid"
EMAIL = "email"
ITEM_TYPES = (UID, EMAIL)


def kinds():
    """The interaction kinds this instance knows."""
    return tuple(settings.INTERACTION_KINDS)


def weight(kind, people=1):
    """What one interaction of *kind*, in an event with *people*, adds."""
    base = float(settings.INTERACTION_KINDS[kind]["weight"])
    threshold = settings.INTERACTION_MASS_THRESHOLD
    if people > threshold:
        return base * threshold / people
    return base


def _personal_first(user):
    return Case(
        When(owner_id=user.pk, then=Value(0)),
        default=Value(1),
        output_field=IntegerField(),
    )


def is_own_address(user, address):
    """Whether *address* is *user*'s own."""
    return models.normalize_email(address) == models.normalize_email(user.email)


def resolve_email(user, address):
    """The contact or group *user* knows under *address*, or None.

    A contact first (``address_book.find``), then a group with that address
    (a shared mailbox). The user's own address is never resolved.
    """
    address = models.normalize_email(address)
    if not address or is_own_address(user, address):
        return None
    if (contact := address_book.find(user, address)) is not None:
        return contact
    return (
        models.ContactGroup.objects.visible_to(user)
        .filter(email__iexact=address)
        .order_by(_personal_first(user), "created_at", "pk")
        .first()
    )


def _name(row, name):
    """Give the collected *row* the *name*, when it has none yet."""
    name = (name or "").strip()
    if not name or row.full_name:
        return
    row.full_name = name
    row.save()


def collect(user, address, name=""):
    """The collected row of *user* for *address*, created when missing.

    Two reports at the same time make one row: the unique index refuses
    the second insert, which then reads the first.
    """
    address = address.strip().lower()
    rows = (
        models.Contact.all_objects.filter(owner=user, collected=True)
        .alias(address=models.collected_address())
        .filter(address=address)
    )
    if (row := rows.first()) is None:
        try:
            with transaction.atomic():
                row = models.Contact(
                    owner=user,
                    organization_id=user.organization_id,
                    scope=Scope.PERSONAL,
                    collected=True,
                    emails=[{"type": "", "value": address}],
                    created_by=user,
                    updated_by=user,
                )
                row.save()
        except IntegrityError:
            row = rows.get()
    _name(row, name)
    return row


def _visible(user, items):
    """The contacts and groups *items* name by uid that *user* can see.

    Each uid is looked up in both tables: it matches in at most one.
    """
    ids = {item["id"] for item in items}
    contacts = (
        models.Contact.all_objects.visible_to(user)
        .filter(pk__in=ids, deleted_at__isnull=True)
        .select_related("overlay_of")
    )
    groups = models.ContactGroup.objects.visible_to(user).filter(pk__in=ids)
    return list(contacts), list(groups)


def _target(row):
    """The key the score of *row* is stored under: a contact's canonical row."""
    if isinstance(row, models.ContactGroup):
        return (GROUP, row.pk)
    return (CONTACT, row.overlay_of_id or row.pk)


def _item_key(item):
    if item["type"] == EMAIL:
        return (EMAIL, models.normalize_email(item["value"]))
    return (UID, str(item["id"]))


def record(user, kind, items):
    """Record one event of *kind* between *user* and *items*.

    Items the user can't see are ignored (but still count as people in the
    event); so is the user's own address. An address matching nothing they
    know is collected for the kinds in ``OTHER_CONTACTS_KINDS``, and
    ignored for the others. A row named twice, by id or by address, counts
    once, on the row its overlay covers. Returns how many rows were bumped.
    Serializes with other reports and external contact additions for this
    user.
    """
    with user_transactions.serialize_for_user(user):
        return _record(user, kind, items)


def _record(user, kind, items):
    unique = {_item_key(item): item for item in items}
    contacts, groups = _visible(
        user, [item for item in unique.values() if item["type"] != EMAIL]
    )
    targets = {_target(row): row for row in [*contacts, *groups]}
    people = len(unique)
    for key, item in unique.items():
        if key[0] != EMAIL:
            continue
        if is_own_address(user, key[1]):
            people -= 1  # the user themself (a copy to self)
            continue
        row = resolve_email(user, key[1])
        if row is None and kind in settings.OTHER_CONTACTS_KINDS:
            row = collect(user, key[1], item.get("name"))
        elif isinstance(row, models.Contact) and row.collected:
            _name(row, item.get("name"))
        if row is not None:
            if _target(row) in targets:
                people -= 1  # also named by id
            targets[_target(row)] = row

    amount = weight(kind, people=max(people, 1))
    # One timestamp for the whole event: the people in it get the same
    # rank, so the name orders them, not microseconds apart.
    now = timezone.now()
    for (target_type, _pk), row in targets.items():
        models.Interaction.record(user, **{target_type: row}, weight=amount, now=now)
    return len(targets)
