"""The contact a user knows under an email address.

The books are those of the search (``ContactQuerySet.personal_book`` and
``organization_book``): the cards the user sees, with their overlays in
place of the rows they cover, and no trash. An address matches a card when
the card shows it: an overlay shows the addresses it inherits, or the ones
it overrides them with.
"""

from dataclasses import dataclass

from core import models
from core.utils import fold

# Maximum candidates per book to check for an exact effective email match.
MAX_CANDIDATES = 20


@dataclass(frozen=True)
class Match:
    """An effective card and the row that holds its interaction history.

    ``contact`` is the card the user sees. If it is a personal overlay,
    ``target`` is the underlying card it covers, so personal edits keep
    the history attached to that underlying card. Without an overlay,
    ``contact`` and ``target`` are the same row.
    """

    contact: models.Contact

    @property
    def target(self) -> models.Contact:
        """The row that holds the user's history of the card.

        The row an overlay covers, else the card itself (see
        ``Interaction``).
        """
        return self.contact.overlay_of if self.contact.overlay_of_id else self.contact


def find(user: models.User, address: str | None) -> Match | None:
    """The card *user* knows under the email *address*, as a ``Match``, or None.

    A card of the user's own book comes before one of the organization's.
    In a book, the oldest card comes first, then the smallest id.
    """
    address = models.normalize_email(address)
    if not address:
        return None
    for book in (
        models.Contact.objects.personal_book(user).select_related("overlay_of"),
        models.Contact.objects.organization_book(user),
    ):
        # Every address the card shows is a word of its search_text (an
        # overlay's includes what it inherits), so the trigram index finds
        # the candidates. The filter also matches a longer address
        # (bob@example.org.uk) or the address typed in another field: the
        # exact address is checked on each candidate.
        candidates = book.filter(search_text__contains=f" {fold(address)}").order_by(
            "created_at", "pk"
        )[:MAX_CANDIDATES]
        for contact in candidates:
            if address in contact.email_values:
                return Match(contact)
    return None
