"""The deliberately narrow serialization of external activity for one user."""

# pylint: disable=missing-function-docstring

import threading
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout

from django.core.exceptions import PermissionDenied
from django.db import connection

import pytest

from core import factories, models
from core.services import interactions, user_transactions

pytestmark = pytest.mark.django_db(transaction=True)


def _connected(call):
    """Give each worker its own connection and propagate its exceptions."""
    try:
        return call()
    finally:
        connection.close()


def _report(user, *addresses):
    return interactions.record(
        user,
        "email_sent",
        [{"type": interactions.EMAIL, "value": address} for address in addresses],
    )


def test_concurrent_adds_keep_one_contact_and_one_pick(api, user):
    barrier = threading.Barrier(2)

    def add():
        barrier.wait(10)
        return api.post(
            "/external_api/v1.0/contacts/",
            {"email": "sam@example.org"},
            format="json",
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        adds = [pool.submit(_connected, add) for _ in range(2)]
        assert sorted(future.result(timeout=10) for future in adds) == [200, 201]

    sam = models.Contact.objects.get(owner=user)
    assert models.Interaction.objects.get(contact=sam, user=user).count == 1


def test_a_report_waits_for_the_same_users_activity_transaction(user):
    contacts = [
        factories.ContactFactory(owner=user, emails=[{"value": address}])
        for address in ("a@example.org", "b@example.org")
    ]
    with ThreadPoolExecutor(max_workers=1) as pool:
        with user_transactions.serialize_for_user(user):
            assert _report(user, "a@example.org", "b@example.org") == 2
            future = pool.submit(
                _connected, lambda: _report(user, "b@example.org", "a@example.org")
            )
            with pytest.raises(FutureTimeout):
                future.result(timeout=0.2)
        assert future.result(timeout=10) == 2
    assert sorted(
        models.Interaction.objects.filter(contact__in=contacts).values_list(
            "count", flat=True
        )
    ) == [2, 2]


def test_other_users_and_foreign_key_inserts_do_not_wait(user):
    colleague = factories.UserFactory(organization=user.organization)

    def other_user():
        with user_transactions.serialize_for_user(colleague):
            return True

    def ordinary_contact_write():
        return factories.ContactFactory(owner=user).pk

    with ThreadPoolExecutor(max_workers=2) as pool:
        with user_transactions.serialize_for_user(user):
            other = pool.submit(_connected, other_user)
            contact = pool.submit(_connected, ordinary_contact_write)
            assert other.result(timeout=10)
            assert contact.result(timeout=10)


def test_a_failed_report_rolls_back_earlier_picks(user, monkeypatch):
    for address in ("a@example.org", "b@example.org"):
        factories.ContactFactory(owner=user, emails=[{"value": address}])
    original = models.Interaction.record
    calls = 0

    def fail_second(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("write failed")
        return original(*args, **kwargs)

    monkeypatch.setattr(models.Interaction, "record", fail_second)
    with pytest.raises(RuntimeError, match="write failed"):
        _report(user, "a@example.org", "b@example.org")
    assert not models.Interaction.objects.filter(user=user).exists()


@pytest.mark.parametrize("change", ["move", "delete", "deactivate"])
def test_a_stale_user_is_refused_before_activity_is_written(user, change):
    rows = models.User.objects.filter(pk=user.pk)
    if change == "move":
        rows.update(organization=factories.OrganizationFactory())
    elif change == "delete":
        rows.delete()
    else:
        rows.update(is_active=False)
    with pytest.raises(PermissionDenied), user_transactions.serialize_for_user(user):
        pytest.fail("a stale user must be authorized again")
