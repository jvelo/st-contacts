"""Interactions other Suite apps report: shares, emails, invitations...

Each kind weighs what ``INTERACTION_KINDS`` says. One call is one event (a
share, a message, an invitation) and its items are the people or groups in
it: past ``INTERACTION_MASS_THRESHOLD`` of them, each one weighs less, since
a message to 200 people says little about any of them.

An item names a contact, group or correspondent by the uid of its card (an app
that picked it from the search) or by email address (an app that only
knows addresses, like Messages): ``resolve_email`` finds the row behind an
address. A uid doesn't say which table it is in, and doesn't need to: ids
are random UUIDs, so one exists in at most one of them.

An address that matches no contact or group goes to the user's other
contacts (``core.services.correspondents``): a correspondent is created for
the kinds that collect (``collects``), and an existing correspondent counts
for every kind.
"""

from django.conf import settings
from django.db.models import Case, IntegerField, Value, When
from django.utils import timezone

from core import models
from core.services import address_book, correspondents, user_transactions

CONTACT = "contact"
GROUP = "group"
CORRESPONDENT = "correspondent"
UID = "uid"
EMAIL = "email"
ITEM_TYPES = (UID, EMAIL)


def kinds():
    """The interaction kinds this instance knows."""
    return tuple(settings.INTERACTION_KINDS)


def collects(kind):
    """Whether *kind* adds an unknown address to the user's other contacts."""
    return bool(settings.INTERACTION_KINDS[kind].get("collects"))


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


def _visible(user, items):
    """The contacts, groups and correspondents *items* name by uid that *user* sees.

    Each uid is looked up in every table: it matches in at most one.
    """
    ids = {item["id"] for item in items}
    contacts = (
        models.Contact.objects.visible_to(user)
        .filter(pk__in=ids, deleted_at__isnull=True)
        .select_related("overlay_of")
    )
    groups = models.ContactGroup.objects.visible_to(user).filter(pk__in=ids)
    own_correspondents = models.Correspondent.objects.filter(user=user, pk__in=ids)
    return [*contacts, *groups, *own_correspondents]


def _target(row):
    """The key the score of *row* is stored under: a contact's canonical row."""
    if isinstance(row, models.ContactGroup):
        return (GROUP, row.pk)
    if isinstance(row, models.Correspondent):
        return (CORRESPONDENT, row.pk)
    return (CONTACT, row.overlay_of_id or row.pk)


def _item_key(item):
    if item["type"] == EMAIL:
        return (EMAIL, models.normalize_email(item["value"]))
    return (UID, str(item["id"]))


def record(user, kind, items):
    """Record one event of *kind* between *user* and *items*.

    Items the user can't see are ignored (but still count as people in the
    event); so is the user's own address. An address matching no contact
    or group counts on the user's correspondent for it (see the module's
    docstring); without one, it is ignored too. A row named twice, by id
    or by address, counts once, on the row its overlay covers. Returns how
    many rows were bumped. Serializes with other reports and external
    contact additions for this user. The event holds the locks of its
    addresses and of the correspondents it names by uid (``models.lock_addresses``)
    until it is recorded. It bumps its rows in a fixed order, so two events
    cannot wait for each other.
    """
    with user_transactions.serialize_for_user(user):
        return _record(user, kind, items)


def _correspondent_addresses(user, items):
    """The addresses of the correspondents of *user* that *items* name by uid."""
    return models.Correspondent.objects.filter(
        user=user,
        kind=models.CorrespondentKind.EMAIL,
        pk__in={item["id"] for item in items},
    ).values_list("value", flat=True)


def _record(user, kind, items):
    unique = {_item_key(item): item for item in items}
    by_uid = [item for item in unique.values() if item["type"] != EMAIL]
    models.lock_addresses(
        models.CorrespondentKind.EMAIL,
        [
            *(key[1] for key in unique if key[0] == EMAIL),
            *_correspondent_addresses(user, by_uid),
        ],
    )
    # Loaded after the locks: a correspondent merged in the meantime is gone.
    rows = _visible(user, by_uid)
    targets = {_target(row): row for row in rows}
    create = collects(kind)
    people = len(unique)
    for key, item in unique.items():
        if key[0] != EMAIL:
            continue
        if is_own_address(user, key[1]):
            people -= 1  # the user themself (a copy to self)
            continue
        row = resolve_email(user, item["value"]) or correspondents.find(
            user, key[1], name=item.get("name", ""), create=create
        )
        if row is not None:
            if _target(row) in targets:
                people -= 1  # also named by id
            targets[_target(row)] = row

    amount = weight(kind, people=max(people, 1))
    # One timestamp for the whole event: the people in it get the same
    # rank, so the name orders them, not microseconds apart.
    now = timezone.now()
    for (target_type, _pk), row in sorted(
        targets.items(), key=lambda entry: (entry[0][0], str(entry[0][1]))
    ):
        models.Interaction.record(user, **{target_type: row}, weight=amount, now=now)
    return len(targets)
