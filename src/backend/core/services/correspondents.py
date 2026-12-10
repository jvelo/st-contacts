"""Other contacts: the addresses a user interacts with but has no contact for.

A ``Correspondent`` holds one of them. Interactions reported by address
create it (for the kinds that collect, see ``interactions.collects``), and
the search suggests it.

When the user sees a contact under its address, the correspondent merges
into that contact: its score moves to the contact, then it goes away. One
person never shows twice. Two triggers lead to the merge:

- Promotion (``promote``): the user adds the correspondent to their
  contacts. It runs at once.
- Reconciliation (``reconcile``): a contact write makes the address resolve
  to a card. A save queues it for after the commit
  (``core.tasks.reconcile_correspondents_later``), so a write takes no lock
  for it, and the correspondent can show for a few seconds more. Delivery
  is best effort: the command ``reconcile_correspondents`` merges what a
  lost task left.

Both run under the user lock (``user_transactions.serialize_for_user``), like
the reports, so a report and a merge never run at the same time. Ordinary
contact edits do not take that lock: a merge reads the current state, and
the card can change right after it.
"""

from django.core.exceptions import PermissionDenied
from django.db.models import Q

from core import models
from core.enums import Scope
from core.services import address_book, user_transactions

# The contact fields that can change the card a user sees under an address.
RESOLUTION_FIELDS = frozenset(
    {
        "emails",
        "deleted_at",
        "overridden_fields",
        "overlay_of",
        "owner",
        "scope",
        "organization",
    }
)


def find(user, address, *, name="", create=False):
    """The correspondent of *user* for the email *address*, or None.

    With *create*, a missing correspondent is created. Two calls at the same
    time create one correspondent. *name* fills the name of a correspondent
    that has none.
    """
    address = models.normalize_email(address)
    name = (name or "").strip()[:255]
    correspondents = models.Correspondent.objects.filter(
        user=user, kind=models.CorrespondentKind.EMAIL, value=address
    )
    if create:
        correspondent = models.Correspondent(
            user=user, kind=models.CorrespondentKind.EMAIL, value=address, name=name
        )
        correspondent.search_text, correspondent.sort_key = (
            correspondent.compute_search_fields()
        )
        models.Correspondent.objects.bulk_create([correspondent], ignore_conflicts=True)
    correspondent = correspondents.first()
    if correspondent is None or correspondent.name or not name:
        return correspondent
    correspondent.name = name
    correspondent.search_text, correspondent.sort_key = (
        correspondent.compute_search_fields()
    )
    correspondents.filter(name="").update(
        name=name,
        search_text=correspondent.search_text,
        sort_key=correspondent.sort_key,
    )
    return correspondent


def merge_correspondent_into_contact(correspondent, contact):
    """Move the history of *correspondent* to *contact*, then delete it.

    The score and the count join those of the contact (``Interaction.add``;
    the history of an overlay goes to the row it covers). Call it under the
    lock of the correspondent's user, in one transaction.
    """
    for interaction in correspondent.interactions.all():
        models.Interaction.add(
            correspondent.user,
            contact=contact,
            weight=interaction.score,
            count=interaction.count,
            at=interaction.last_interaction_at,
        )
    correspondent.delete()


def merge_address(user, address, contact):
    """Merge the correspondent of *user* for *address* into *contact*, if any.

    Call it under the lock of *user*.
    """
    correspondent = find(user, address)
    if correspondent is None:
        return
    correspondent.user = user
    merge_correspondent_into_contact(correspondent, contact)


def reconcile(user, addresses=None):
    """Merge each correspondent of *user* that now resolves to a card.

    Only the correspondents of *addresses*, when given. A correspondent
    merges into the card that ``address_book.find`` gives for its address.
    Runs again without effect. Returns how many merged. Raises
    ``PermissionDenied`` for a deleted, inactive or moved user.
    """
    with user_transactions.serialize_for_user(user):
        rows = models.Correspondent.objects.filter(
            user=user, kind=models.CorrespondentKind.EMAIL
        ).prefetch_related("interactions")
        if addresses is not None:
            rows = rows.filter(
                value__in={models.normalize_email(value) for value in addresses}
            )
        merged = 0
        for correspondent in rows:
            contact = address_book.find(user, correspondent.value)
            if contact is None:
                continue
            correspondent.user = user
            merge_correspondent_into_contact(correspondent, contact)
            merged += 1
        return merged


def reconcile_contact(contact_id, user_id=None):
    """Reconcile the users who can see *contact_id* under its addresses.

    The user *user_id* only, when given; else the owner of a personal
    contact, or the members of the organization of a shared one. Only the
    users with a correspondent for one of its addresses. A user who changed
    meanwhile is skipped. Returns how many correspondents merged.
    """
    contact = (
        models.Contact.objects.filter(pk=contact_id)
        .select_related("overlay_of")
        .first()
    )
    if contact is None or contact.deleted_at is not None:
        return 0
    addresses = contact.email_values
    if not addresses:
        return 0
    if user_id is not None:
        audience = Q(pk=user_id)
    elif contact.scope == Scope.PERSONAL:
        audience = Q(pk=contact.owner_id)
    else:
        audience = Q(organization_id=contact.organization_id)
    users = models.User.objects.filter(
        audience,
        correspondents__kind=models.CorrespondentKind.EMAIL,
        correspondents__value__in=addresses,
    ).distinct()
    merged = 0
    for user in users:
        try:
            merged += reconcile(user, addresses)
        except PermissionDenied:
            continue
    return merged


def promote(user, correspondent_id, address, create):
    """Make sure *user* has a contact for an other contact, with its score.

    *correspondent_id* names the other contact, and *address* is its address
    as the user saw it. Under the user lock, the address is looked up again
    (the correspondent's own address, while it exists). When the user sees a
    card under it, that card is the contact. Else, if the correspondent
    exists, ``create()`` makes one. The correspondent, if still there,
    merges into the contact. A retry, or a reconciliation that ran while the
    user filled the form, finds the contact made before. Returns
    ``(contact, created)``.

    Raises ``Correspondent.DoesNotExist`` when the correspondent is gone and
    no card has the address: the request is stale, and nothing is created.
    """
    with user_transactions.serialize_for_user(user):
        correspondent = models.Correspondent.objects.filter(
            user=user, pk=correspondent_id
        ).first()
        if correspondent is not None:
            correspondent.user = user
            address = correspondent.value
        contact = address_book.find(user, address)
        if correspondent is None:
            if contact is None:
                raise models.Correspondent.DoesNotExist
            return contact, False
        created = contact is None
        if created:
            contact = create()
        merge_correspondent_into_contact(correspondent, contact)
        return contact, created
