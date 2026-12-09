"""The write boundary of contacts: one transaction, locked per organization.

A write to contacts, groups, labels or interactions runs inside
``organization_write``. The boundary opens the transaction and takes a
PostgreSQL advisory lock for each organization it writes to. The locks are
released when the transaction commits or rolls back.

Lock order, for every write:

1. the organization locks, sorted by id;
2. reads of the current state (rows loaded before the boundary are stale:
   load them again);
3. row locks and writes on contacts, groups, labels and interactions;
4. the CardDAV journal (``carddav.signals``), from the signals of the
   writes;
5. commit.

So two writes to one organization run one after the other, and a write
never waits for a lock that a later step of another write holds. This is
a deliberate simplicity trade-off: writes to one organization do not run
in parallel. The CardDAV journal already serializes them from their first
contact write to their commit (one counter row per organization); the
boundary moves that point to the start of the transaction. Writes to two
organizations run in parallel.

Keep the work inside the boundary short: parse files, call other services
and build the values before entering it.

A bulk update (``QuerySet.update``, ``bulk_create``) of contacts skips
``Contact.save`` and its signals. When it changes addresses, overlays,
scope, owner or trash, run it inside the boundary and journal the cards it
changes (``carddav.signals.record_contacts``).
"""

import time
import uuid
from contextlib import contextmanager
from logging import getLogger

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import connection, transaction

logger = getLogger(__name__)

# Namespace of the lock keys, apart from other advisory locks.
NAMESPACE = "contacts:organization"
# A wait for the locks longer than this, in seconds, is logged.
SLOW_WAIT = 1.0
# Attribute of the database connection: the organizations whose locks the
# open boundary holds, or None outside a boundary.
_HELD = "contacts_organization_locks"


@contextmanager
def organization_write(*organization_ids):
    """Run the block in a transaction that holds the locks of *organization_ids*.

    Outside a boundary, this opens the transaction (it must be the
    outermost one, see ``transaction.atomic(durable=True)``) and takes the
    locks first. Inside a boundary, the block runs in a savepoint and
    reuses the locks; asking for an organization the boundary does not hold
    raises ``RuntimeError``, because a lock taken in the middle of a
    transaction breaks the lock order.
    """
    ids = sorted(organization_keys(organization_ids))
    held = getattr(connection, _HELD, None)
    if held is not None:
        if missing := set(ids) - held:
            raise RuntimeError(
                f"The write boundary does not hold organizations {sorted(missing)}."
            )
        with transaction.atomic():
            yield
        return
    with transaction.atomic(durable=True):
        _lock(ids)
        setattr(connection, _HELD, set(ids))
        try:
            yield
        finally:
            setattr(connection, _HELD, None)


def organization_keys(organization_ids):
    """The canonical text of each organization id, as a set; None is left out.

    A UUID, its text with hyphens and its hexadecimal text name the same
    organization and get the same lock. An id that is not a UUID raises
    ``ValueError``.
    """
    return {str(uuid.UUID(str(pk))) for pk in organization_ids if pk is not None}


class UserChanged(PermissionDenied):
    """The user moved or was deleted after the request was authorized."""


@contextmanager
def user_write(user):
    """Run the block in the write boundary of *user*'s organization.

    A login can move the user to another organization
    (``core.authentication.backends``) after the request was authorized
    with *user* as it was loaded. Once the lock is held, the user's
    organization is read again: if it changed, or if the user was deleted,
    the write is refused with ``UserChanged``, a 403. A new request
    authorizes it again.
    """
    with organization_write(user.organization_id):
        current = (
            get_user_model()
            .objects.filter(pk=user.pk)
            .values_list("organization_id", flat=True)
            .first()
        )
        if current is None or current != user.organization_id:
            raise UserChanged("The user moved or was deleted.")
        yield


def after_transaction(write):
    """Call *write* now, or when the open transaction commits.

    A boundary must be the outermost transaction. Code that runs inside the
    transaction of another library (the resource server opens one around the
    creation of a user) hands its write over to this function. A rollback
    of that transaction drops the write.
    """
    try:
        with transaction.atomic(durable=True):
            pass
    except RuntimeError:
        transaction.on_commit(write)
        return
    write()


def _lock(ids):
    started = time.monotonic()
    with connection.cursor() as cursor:
        for pk in ids:
            cursor.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                [f"{NAMESPACE}:{pk}"],
            )
    waited = time.monotonic() - started
    if waited > SLOW_WAIT:
        logger.warning(
            "Waited %.2fs for the write locks of organizations %s.", waited, ids
        )
