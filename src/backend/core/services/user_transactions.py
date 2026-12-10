"""One transaction at a time per user, with stale-user rejection."""

from collections.abc import Iterator
from contextlib import contextmanager

from django.core.exceptions import PermissionDenied
from django.db import transaction

from core import models


@contextmanager
def serialize_for_user(user: models.User) -> Iterator[None]:
    """Lock the user row to serialize transactions and refuse a stale user.

    Call before resolving addresses or locking interaction rows. The user
    row is the shared lock; NO KEY UPDATE lets unrelated writes refer to
    that user through foreign keys. Nested calls reuse the transaction.

    Acquire locks in this order: user, contact or interaction, then CardDAV
    journal. Never acquire the user lock from a save hook or signal after
    taking those locks. A deleted, inactive or moved user is refused before
    any activity is written.

    Serialization applies only to transactions that acquire this lock;
    writes that do not acquire it can run concurrently.
    """
    with transaction.atomic():
        current = (
            models.User.objects.select_for_update(no_key=True)
            .filter(pk=user.pk)
            .values("organization_id", "is_active")
            .first()
        )
        if (
            current is None
            or not current["is_active"]
            or current["organization_id"] != user.organization_id
        ):
            raise PermissionDenied("The user changed; authorize a new request.")
        yield
