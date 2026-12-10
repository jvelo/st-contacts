"""Other contacts in the web app: list, delete, and the address book writes.

An other contact (``Correspondent``) goes away when a contact the user sees gets
its address: its score moves to the contact.
"""

# pylint: disable=missing-function-docstring,redefined-outer-name,unused-argument

import datetime
import threading

from django.db import connection, transaction
from django.utils import timezone

import pytest
from rest_framework.test import APIClient

from core import factories, models
from core.enums import Scope
from core.services import correspondents, interactions
from core.tasks import import_contacts

pytestmark = pytest.mark.django_db

URL = "/api/v1.0/other-contacts/"
CONTACTS_URL = "/api/v1.0/contacts/"


@pytest.fixture
def user():
    return factories.UserFactory()


@pytest.fixture
def client(user):
    client = APIClient()
    client.force_login(user)
    return client


def _correspondent(user, address, *, name="", score=1.0, days_ago=0):
    correspondent = correspondents.find(user, address, name=name, create=True)
    models.Interaction.add(
        user,
        correspondent=correspondent,
        weight=score,
        count=1,
        at=timezone.now() - datetime.timedelta(days=days_ago),
    )
    return correspondent


def _contact(user, *emails, **fields):
    return factories.ContactFactory(
        owner=user,
        emails=[{"type": "work", "value": email} for email in emails],
        **fields,
    )


# List and delete


def test_anonymous_cannot_list_other_contacts():
    assert APIClient().get(URL).status_code == 401


def test_list_by_rank(client, user):
    _correspondent(user, "rare@example.org", name="Rare", score=0.5)
    _correspondent(user, "often@example.org", score=4.0)
    _correspondent(user, "old@example.org", score=4.0, days_ago=120)

    response = client.get(URL)

    assert response.status_code == 200
    assert response.json()["results"] == [
        {
            "id": str(models.Correspondent.objects.get(value="often@example.org").pk),
            "name": "",
            "email": "often@example.org",
        },
        {
            "id": str(models.Correspondent.objects.get(value="rare@example.org").pk),
            "name": "Rare",
            "email": "rare@example.org",
        },
        {
            "id": str(models.Correspondent.objects.get(value="old@example.org").pk),
            "name": "",
            "email": "old@example.org",
        },
    ]


def test_list_filters_with_q(client, user):
    _correspondent(user, "sam@example.org", name="Sam Stranger")
    _correspondent(user, "ann@example.org")

    response = client.get(URL, {"q": "strang"})

    assert [row["email"] for row in response.json()["results"]] == ["sam@example.org"]


def test_list_shows_only_the_users_own(client, user):
    _correspondent(
        factories.UserFactory(organization=user.organization), "x@example.org"
    )

    assert client.get(URL).json()["results"] == []


def test_delete_removes_the_other_contact_and_its_score(client, user):
    correspondent = _correspondent(user, "sam@example.org")

    assert client.delete(f"{URL}{correspondent.pk}/").status_code == 204

    assert not models.Correspondent.objects.exists()
    assert not models.Interaction.objects.exists()


def test_cannot_delete_another_users(client, user):
    correspondent = _correspondent(factories.UserFactory(), "sam@example.org")

    assert client.delete(f"{URL}{correspondent.pk}/").status_code == 404
    assert models.Correspondent.objects.exists()


def test_no_other_write(client, user):
    correspondent = _correspondent(user, "sam@example.org")

    assert client.post(URL, {"email": "a@b.org"}, format="json").status_code == 405
    assert client.patch(f"{URL}{correspondent.pk}/", {"name": "x"}).status_code == 405


# Promotion: a contact gets the address


def test_web_create_takes_the_other_contact_over(client, user):
    _correspondent(user, "sam@example.org", score=3.0)

    response = client.post(
        CONTACTS_URL,
        {
            "full_name": "Sam",
            "emails": [{"type": "work", "value": "Sam@Example.org"}],
        },
        format="json",
    )

    assert response.status_code == 201, response.content
    assert not models.Correspondent.objects.exists()
    interaction = models.Interaction.objects.get()
    assert str(interaction.contact_id) == response.json()["id"]
    assert (interaction.score, interaction.count) == (pytest.approx(3.0), 1)


def test_web_update_takes_the_other_contact_over(client, user):
    sam = _contact(user, "old@example.org", full_name="Sam")
    _correspondent(user, "sam@example.org", score=2.0, days_ago=30)
    models.Interaction.record(user, contact=sam, weight=1.0)

    response = client.patch(
        f"{CONTACTS_URL}{sam.pk}/",
        {"emails": [{"type": "work", "value": "sam@example.org"}]},
        format="json",
    )

    assert response.status_code == 200, response.content
    assert not models.Correspondent.objects.exists()
    interaction = models.Interaction.objects.get()
    # The correspondent's score, decayed by one half-life, joins the contact's.
    assert interaction.score == pytest.approx(2.0, rel=1e-3)
    assert interaction.count == 2


def test_restore_takes_the_other_contact_over(client, user):
    sam = _contact(user, "sam@example.org", deleted_at=timezone.now())
    _correspondent(user, "sam@example.org")

    assert client.post(f"{CONTACTS_URL}{sam.pk}/restore/").status_code == 200

    assert not models.Correspondent.objects.exists()
    assert models.Interaction.objects.get().contact == sam


def test_a_trashed_contact_does_not_take_it(user):
    sam = _contact(user, "sam@example.org", deleted_at=timezone.now())
    _correspondent(user, "sam@example.org")

    assert models.Correspondent.absorb([sam]) == 0
    assert models.Correspondent.objects.exists()


def test_an_organization_contact_takes_the_correspondents_of_its_members(user):
    colleague = factories.UserFactory(organization=user.organization)
    stranger = factories.UserFactory()
    for each in (user, colleague, stranger):
        _correspondent(each, "sam@example.org")
    shared = factories.ContactFactory(
        owner=None,
        organization=user.organization,
        scope=Scope.ORGANIZATION,
        emails=[{"type": "", "value": "sam@example.org"}],
    )

    assert list(models.Correspondent.objects.values_list("user", flat=True)) == [
        stranger.pk
    ]
    assert models.Interaction.objects.filter(contact=shared).count() == 2


def _parent_with_overlay(user, scope, overlay_emails):
    """A read-only contact in *scope* and *user*'s overlay of it.

    With *overlay_emails*, the overlay overrides the addresses.
    """
    if scope == Scope.PERSONAL:
        parent = factories.ContactFactory(
            owner=user, source="directory", external_id="uid=sam"
        )
    else:
        parent = factories.ContactFactory(
            owner=None, organization=user.organization, scope=Scope.ORGANIZATION
        )
    models.Contact.objects.create(
        owner=user,
        organization=user.organization,
        overlay_of=parent,
        emails=[{"type": "", "value": email} for email in overlay_emails],
        overridden_fields=["emails"] if overlay_emails else [],
    )
    return parent


@pytest.mark.parametrize("scope", [Scope.PERSONAL, Scope.ORGANIZATION])
def test_an_overlay_that_overrides_the_addresses_keeps_the_correspondent(user, scope):
    _correspondent(user, "sam@example.org")
    parent = _parent_with_overlay(user, scope, ["other@example.org"])

    parent.emails = [{"type": "", "value": "sam@example.org"}]
    parent.save()

    assert models.Correspondent.objects.filter(user=user).exists()


@pytest.mark.parametrize("scope", [Scope.PERSONAL, Scope.ORGANIZATION])
def test_an_overlay_that_keeps_the_addresses_takes_the_correspondent(user, scope):
    _correspondent(user, "sam@example.org")
    parent = _parent_with_overlay(user, scope, [])

    parent.emails = [{"type": "", "value": "sam@example.org"}]
    parent.save()

    assert not models.Correspondent.objects.exists()
    assert models.Interaction.objects.get().contact == parent


def test_any_save_takes_the_other_contact_over(user):
    """The Django admin, a shell or a script save through the model too."""
    _correspondent(user, "sam@example.org")

    sam = _contact(user, "sam@example.org")

    assert not models.Correspondent.objects.exists()
    assert models.Interaction.objects.get().contact == sam


def test_a_save_that_keeps_the_addresses_takes_nothing(user):
    sam = _contact(user, "sam@example.org")
    _correspondent(user, "sam@example.org")
    sam.full_name = "Sam"

    sam.save(update_fields=["full_name", "updated_at"])

    assert models.Correspondent.objects.exists()


def test_a_personal_contact_takes_only_its_owners_correspondent(user):
    colleague = factories.UserFactory(organization=user.organization)
    _correspondent(colleague, "sam@example.org")

    assert models.Correspondent.absorb([_contact(user, "sam@example.org")]) == 0
    assert models.Correspondent.objects.get().user == colleague


def test_import_takes_the_other_contacts_over(user):
    _correspondent(user, "ada@example.org")
    _correspondent(user, "kept@example.org")
    data = (
        "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Ada\r\nEMAIL:ADA@example.org\r\nEND:VCARD\r\n"
    ).encode()

    result = import_contacts(user, "vcf", data)

    assert result["imported"] == 1
    assert list(models.Correspondent.objects.values_list("value", flat=True)) == [
        "kept@example.org"
    ]
    assert models.Interaction.objects.get(contact__isnull=False).contact.full_name == (
        "Ada"
    )


def test_import_does_not_match_other_contacts(user):
    """An other contact is no contact: the import creates the card."""
    _correspondent(user, "ada@example.org", name="Ada")
    data = b"BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Ada\r\nEMAIL:ada@example.org\r\nEND:VCARD\r\n"

    assert import_contacts(user, "vcf", data)["imported"] == 1


# Out of the address book


def test_other_contacts_stay_out_of_the_address_book(client, user):
    _correspondent(user, "sam@example.org", name="Sam Stranger")

    assert client.get(CONTACTS_URL).json()["count"] == 0
    assert client.get(CONTACTS_URL, {"q": "sam"}).json()["count"] == 0
    assert (
        "sam@example.org"
        not in client.get(f"{CONTACTS_URL}export-vcf/").content.decode()
    )
    assert (
        "sam@example.org"
        not in client.get(f"{CONTACTS_URL}export-csv/").content.decode()
    )


# Reports and merges at the same time


def _report(user, address):
    interactions.record(
        user, "email_sent", [{"type": interactions.EMAIL, "value": address}]
    )


def _in_thread(target):
    """Start ``target`` in a thread with its own database connection."""
    done = threading.Event()

    def run():
        try:
            target()
        finally:
            connection.close()
            done.set()

    threading.Thread(target=run).start()
    return done


@pytest.mark.django_db(transaction=True)
def test_a_merge_waits_for_a_report_of_the_address():
    user = factories.UserFactory()
    _correspondent(user, "sam@example.org")

    with transaction.atomic():
        _report(user, "sam@example.org")
        merged = _in_thread(lambda: _contact(user, "sam@example.org"))
        assert not merged.wait(0.5)
    assert merged.wait(10)

    assert not models.Correspondent.objects.exists()
    assert models.Interaction.objects.get().count == 2

    models.Contact.objects.all().delete()
    models.User.objects.all().delete()


@pytest.mark.django_db(transaction=True)
def test_a_report_waits_for_a_merge_and_goes_to_the_contact():
    user = factories.UserFactory()
    _correspondent(user, "sam@example.org")

    with transaction.atomic():
        sam = _contact(user, "sam@example.org")
        reported = _in_thread(lambda: _report(user, "sam@example.org"))
        assert not reported.wait(0.5)
    assert reported.wait(10)

    assert not models.Correspondent.objects.exists()
    interaction = models.Interaction.objects.get()
    assert (interaction.contact, interaction.count) == (sam, 2)

    models.Contact.objects.all().delete()
    models.User.objects.all().delete()


def test_the_uid_of_a_merged_correspondent_matches_nothing(user):
    correspondent = _correspondent(user, "sam@example.org")
    sam = _contact(user, "sam@example.org")

    bumped = interactions.record(
        user, "share", [{"type": interactions.UID, "id": correspondent.pk}]
    )

    assert bumped == 0
    assert models.Interaction.objects.get().contact == sam


def _in_thread_with_result(target):
    """Like ``_in_thread``, and keep what ``target`` returns or raises."""
    outcome = {}

    def run():
        try:
            outcome["result"] = target()
        except Exception as error:  # noqa: BLE001  # pylint: disable=broad-exception-caught
            outcome["error"] = error

    return _in_thread(run), outcome


@pytest.mark.django_db(transaction=True)
def test_two_events_bump_their_rows_in_the_same_order():
    user = factories.UserFactory()
    low, high = sorted(
        (_contact(user, "a@example.org"), _contact(user, "b@example.org")),
        key=lambda contact: str(contact.pk),
    )

    def share(*contacts):
        return interactions.record(
            user, "share", [{"type": interactions.UID, "id": c.pk} for c in contacts]
        )

    with transaction.atomic():
        share(low)
        done, outcome = _in_thread_with_result(lambda: share(high, low))
        assert not done.wait(0.5)
        share(high)
    assert done.wait(10)

    assert outcome == {"result": 2}
    assert [i.count for i in models.Interaction.objects.all()] == [2, 2]

    models.Contact.objects.all().delete()
    models.User.objects.all().delete()


@pytest.mark.django_db(transaction=True)
def test_a_report_by_uid_waits_for_a_merge_and_matches_nothing():
    user = factories.UserFactory()
    correspondent = _correspondent(user, "sam@example.org")

    with transaction.atomic():
        sam = _contact(user, "sam@example.org")
        done, outcome = _in_thread_with_result(
            lambda: interactions.record(
                user, "share", [{"type": interactions.UID, "id": correspondent.pk}]
            )
        )
        assert not done.wait(0.5)
    assert done.wait(10)

    assert outcome == {"result": 0}
    interaction = models.Interaction.objects.get()
    assert (interaction.contact, interaction.count) == (sam, 1)

    models.Contact.objects.all().delete()
    models.User.objects.all().delete()


@pytest.mark.django_db(transaction=True)
def test_a_report_waits_for_a_delete_of_the_address():
    user = factories.UserFactory()
    correspondent = _correspondent(user, "sam@example.org")
    client = APIClient()
    client.force_login(user)

    with transaction.atomic():
        assert client.delete(f"{URL}{correspondent.pk}/").status_code == 204
        done, outcome = _in_thread_with_result(
            lambda: interactions.record(
                user,
                "email_received",
                [{"type": interactions.EMAIL, "value": "sam@example.org"}],
            )
        )
        assert not done.wait(0.5)
    assert done.wait(10)

    assert outcome == {"result": 0}
    assert not models.Correspondent.objects.exists()
    assert not models.Interaction.objects.exists()

    models.User.objects.all().delete()
