"""Other contacts: the addresses a user interacts with but has no contact for.

A ``Correspondent`` holds one of them. Interactions reported by address create it
(for the kinds in ``OTHER_CONTACTS_KINDS``) and the search suggests it.
When a contact the user sees gets the address, ``Correspondent.absorb`` moves the
correspondent's score to that contact and deletes the correspondent: one person never
shows twice.
"""

from core import models


def find(user, address, *, name="", create=False):
    """The correspondent of *user* for the email *address*, or None.

    With *create*, a missing correspondent is created. Two calls at the same time
    create one correspondent. *name* fills the name of a correspondent that has none.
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
