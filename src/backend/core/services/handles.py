"""Other contacts: the addresses a user interacts with but has no contact for.

A ``CollectedHandle`` holds one of them. Interactions reported by address create it
(for the kinds in ``OTHER_CONTACTS_KINDS``) and the search suggests it.
When a contact the user sees gets the address, ``CollectedHandle.absorb`` moves the
handle's score to that contact and deletes the handle: one person never
shows twice.
"""

from core import models


def find(user, address, *, name="", create=False):
    """The handle of *user* for the email *address*, or None.

    With *create*, a missing handle is created. Two calls at the same time
    create one handle. *name* fills the name of a handle that has none.
    """
    address = models.normalize_email(address)
    name = (name or "").strip()[:255]
    handles = models.CollectedHandle.objects.filter(
        user=user, kind=models.HandleKind.EMAIL, value=address
    )
    if create:
        handle = models.CollectedHandle(
            user=user, kind=models.HandleKind.EMAIL, value=address, name=name
        )
        handle.search_text, handle.sort_key = handle.compute_search_fields()
        models.CollectedHandle.objects.bulk_create([handle], ignore_conflicts=True)
    handle = handles.first()
    if handle is None or handle.name or not name:
        return handle
    handle.name = name
    handle.search_text, handle.sort_key = handle.compute_search_fields()
    handles.filter(name="").update(
        name=name, search_text=handle.search_text, sort_key=handle.sort_key
    )
    return handle
