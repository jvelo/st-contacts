"""Tests for a permanent delete and a restore of the same contact at once."""

# pylint: disable=missing-function-docstring

import threading
import time

from django.db import connection
from django.utils import timezone

import pytest
from rest_framework.test import APIClient

from core import factories, models
from core.api.viewsets import ContactViewSet

CONTACTS_URL = "/api/v1.0/contacts/"


def client_for(user):
    client = APIClient()
    client.force_login(user)
    return client


def in_thread(target):
    """Run ``target`` in a thread with its own database connection."""

    def run():
        try:
            target()
        finally:
            connection.close()

    thread = threading.Thread(target=run)
    thread.start()
    return thread


@pytest.mark.django_db(transaction=True)
def test_a_restore_after_the_read_of_a_permanent_delete_waits(monkeypatch):
    """A restore that starts once the delete has read the contact waits for it.

    The delete reads the contact in the write boundary, so no restore can
    commit between that read and the delete.
    """
    user = factories.UserFactory()
    contact = factories.ContactFactory(owner=user, deleted_at=timezone.now())
    url = f"{CONTACTS_URL}{contact.id}/"
    original = ContactViewSet._check_writable  # pylint: disable=protected-access
    results = {}
    restorers = []

    def restore_after_the_read(view, row):
        original(view, row)
        if view.action != "destroy" or restorers:
            return
        restorers.append(
            in_thread(
                lambda: results.update(
                    restored=client_for(user).post(f"{url}restore/").status_code
                )
            )
        )
        restorers[0].join(0.5)
        assert restorers[0].is_alive()

    monkeypatch.setattr(ContactViewSet, "_check_writable", restore_after_the_read)

    response = client_for(user).delete(f"{url}?permanent=true")
    restorers[0].join(10)

    assert response.status_code == 204
    assert results == {"restored": 404}
    assert not models.Contact.objects.filter(pk=contact.pk).exists()

    models.User.objects.all().delete()


@pytest.mark.django_db(transaction=True)
def test_restore_waits_for_a_permanent_delete(monkeypatch):
    """A restore that starts during a permanent delete waits, then finds no row."""
    user = factories.UserFactory()
    contact = factories.ContactFactory(owner=user, deleted_at=timezone.now())
    url = f"{CONTACTS_URL}{contact.id}/"
    original = models.Contact.delete
    deleting = threading.Event()
    release = threading.Event()
    results = {}

    def pause_before_delete(row, *args, **kwargs):
        if row.pk == contact.pk:
            deleting.set()
            release.wait(10)
        return original(row, *args, **kwargs)

    monkeypatch.setattr(models.Contact, "delete", pause_before_delete)

    deleter = in_thread(
        lambda: results.update(
            deleted=client_for(user).delete(f"{url}?permanent=true").status_code
        )
    )
    assert deleting.wait(10)
    restorer = in_thread(
        lambda: results.update(
            restored=client_for(user).post(f"{url}restore/").status_code
        )
    )
    time.sleep(0.3)
    # The restore waits for the lock of the delete.
    assert "restored" not in results

    release.set()
    deleter.join(10)
    restorer.join(10)

    assert results == {"deleted": 204, "restored": 404}
    assert not models.Contact.objects.filter(pk=contact.pk).exists()

    models.User.objects.all().delete()


@pytest.mark.django_db(transaction=True)
def test_restore_returns_the_contact_before_a_delete_can_remove_it(monkeypatch):
    """A delete that starts during a restore waits.

    It continues when the restore has serialized the contact.
    """
    user = factories.UserFactory()
    contact = factories.ContactFactory(owner=user, deleted_at=timezone.now())
    url = f"{CONTACTS_URL}{contact.id}/"
    original = ContactViewSet.get_queryset
    reads = 0
    deleters = []
    results = {}

    def delete_after_the_first_read(view):
        nonlocal reads
        if view.action == "restore":
            reads += 1
            if reads == 2:
                deleters.append(
                    in_thread(
                        lambda: results.update(
                            trashed=client_for(user).delete(url).status_code,
                            deleted=client_for(user)
                            .delete(f"{url}?permanent=true")
                            .status_code,
                        )
                    )
                )
                # The delete waits for the lock of the restore.
                deleters[0].join(1)
        return original(view)

    monkeypatch.setattr(ContactViewSet, "get_queryset", delete_after_the_first_read)

    response = client_for(user).post(f"{url}restore/")
    deleters[0].join(10)

    assert response.status_code == 200
    assert response.json()["deleted_at"] is None
    assert results == {"trashed": 204, "deleted": 204}

    models.User.objects.all().delete()
