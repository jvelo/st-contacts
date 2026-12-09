"""Other contacts: the addresses a user interacts with but has no contact for.

A ``Handle`` holds one of them. Interactions reported by address create it
(for the kinds in ``OTHER_CONTACTS_KINDS``) and the search suggests it.
When a contact the user sees gets the address, ``absorb`` moves the
handle's score to that contact and deletes the handle: one person never
shows twice.
"""

from collections import defaultdict

from django.db.models import Q

from core import models
from core.enums import Scope


def find(user, address, *, name="", create=False):
    """The handle of *user* for the email *address*, or None.

    With *create*, a missing handle is created. Two calls at the same time
    create one handle. *name* fills the name of a handle that has none.
    """
    address = (address or "").strip().lower()
    name = (name or "").strip()[:255]
    handles = models.Handle.objects.filter(
        user=user, kind=models.HandleKind.EMAIL, value=address
    )
    if create:
        handle = models.Handle(
            user=user, kind=models.HandleKind.EMAIL, value=address, name=name
        )
        handle.search_text, handle.sort_key = handle.compute_search_fields()
        models.Handle.objects.bulk_create([handle], ignore_conflicts=True)
    handle = handles.first()
    if handle is None or handle.name or not name:
        return handle
    handle.name = name
    handle.search_text, handle.sort_key = handle.compute_search_fields()
    handles.filter(name="").update(
        name=name, search_text=handle.search_text, sort_key=handle.sort_key
    )
    return handle


def _sees(user, contact):
    if contact.scope == Scope.PERSONAL:
        return contact.owner_id == user.pk
    return contact.organization_id == user.organization_id


def absorb(contacts):
    """Merge into *contacts* the handles of their addresses, then delete them.

    A handle merges into a contact when its user sees the contact and the
    contact has the handle's address. Its score and count go to the
    contact's interaction (``Interaction.add``). Trashed contacts take
    nothing. Returns how many handles were merged.
    """
    by_address = defaultdict(list)
    owners, organizations = set(), set()
    for contact in contacts:
        if contact.deleted_at is not None:
            continue
        for address in contact.email_values:
            by_address[address].append(contact)
        if contact.scope == Scope.PERSONAL:
            owners.add(contact.owner_id)
        else:
            organizations.add(contact.organization_id)
    if not by_address:
        return 0
    handles = (
        models.Handle.objects.filter(
            Q(user_id__in=owners) | Q(user__organization_id__in=organizations),
            kind=models.HandleKind.EMAIL,
            value__in=by_address,
        )
        .select_related("user")
        .prefetch_related("interactions")
    )
    merged = 0
    for handle in handles:
        target = next(
            (
                contact
                for contact in by_address[handle.value]
                if _sees(handle.user, contact)
            ),
            None,
        )
        if target is None:
            continue
        for interaction in handle.interactions.all():
            models.Interaction.add(
                handle.user,
                contact=target,
                weight=interaction.score,
                count=interaction.count,
                at=interaction.last_interaction_at,
            )
        handle.delete()
        merged += 1
    return merged
