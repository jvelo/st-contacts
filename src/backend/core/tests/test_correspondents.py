"""Correspondents in the web app: list, delete, promotion and reconciliation.

A correspondent merges into a contact when the user sees
that contact under its address: its score moves to the contact. A contact
write queues that merge for after the commit (``on_commit``).
"""

# pylint: disable=missing-function-docstring,redefined-outer-name,unused-argument

import datetime
import io
import threading

from django.core.management import call_command
from django.db import connection, transaction
from django.utils import timezone

import pytest
from rest_framework.test import APIClient

from core import factories, models
from core.authentication.backends import resolve_organization
from core.entitlements.backends.local import LocalEntitlementsBackend
from core.enums import Scope
from core.services import correspondents, interactions
from core.tasks import import_contacts, reconcile_correspondents_task

from carddav.models import ContactChange

pytestmark = pytest.mark.django_db

URL = "/api/v1.0/correspondents/"
CONTACTS_URL = "/api/v1.0/contacts/"


@pytest.fixture
def user():
    return factories.UserFactory()


@pytest.fixture
def client(user):
    client = APIClient()
    client.force_login(user)
    return client


@pytest.fixture
def committed(django_capture_on_commit_callbacks):
    """Run the commit hooks of the block, as after a real commit."""
    return lambda: django_capture_on_commit_callbacks(execute=True)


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


def test_anonymous_cannot_list_correspondents():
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


def test_delete_removes_the_correspondent_and_its_score(client, user):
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


# Reconciliation: a contact write covers the address


def test_web_create_takes_the_correspondent_over(client, user, committed):
    _correspondent(user, "sam@example.org", score=3.0)

    with committed():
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


def test_web_update_takes_the_correspondent_over(client, user, committed):
    sam = _contact(user, "old@example.org", full_name="Sam")
    _correspondent(user, "sam@example.org", score=2.0, days_ago=30)
    models.Interaction.record(user, contact=sam, weight=1.0)

    with committed():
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


def test_restore_takes_the_correspondent_over(client, user, committed):
    sam = _contact(user, "sam@example.org", deleted_at=timezone.now())
    _correspondent(user, "sam@example.org")

    with committed():
        assert client.post(f"{CONTACTS_URL}{sam.pk}/restore/").status_code == 200

    assert not models.Correspondent.objects.exists()
    assert models.Interaction.objects.get().contact == sam


def test_a_trashed_contact_does_not_take_it(user, committed):
    _correspondent(user, "sam@example.org")

    with committed():
        _contact(user, "sam@example.org", deleted_at=timezone.now())

    assert models.Correspondent.objects.exists()


def test_an_organization_contact_takes_the_correspondents_of_its_members(
    user, committed
):
    colleague = factories.UserFactory(organization=user.organization)
    stranger = factories.UserFactory()
    for each in (user, colleague, stranger):
        _correspondent(each, "sam@example.org")

    with committed():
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
def test_an_overlay_that_overrides_the_addresses_keeps_the_correspondent(
    user, scope, committed
):
    _correspondent(user, "sam@example.org")
    parent = _parent_with_overlay(user, scope, ["other@example.org"])

    with committed():
        parent.emails = [{"type": "", "value": "sam@example.org"}]
        parent.save()

    assert models.Correspondent.objects.filter(user=user).exists()


@pytest.mark.parametrize("scope", [Scope.PERSONAL, Scope.ORGANIZATION])
def test_an_overlay_that_keeps_the_addresses_takes_the_correspondent(
    user, scope, committed
):
    _correspondent(user, "sam@example.org")
    parent = _parent_with_overlay(user, scope, [])

    with committed():
        parent.emails = [{"type": "", "value": "sam@example.org"}]
        parent.save()

    assert not models.Correspondent.objects.exists()
    assert models.Interaction.objects.get().contact == parent


def test_any_save_takes_the_correspondent_over(user, committed):
    """The Django admin, a shell or a script save through the model too."""
    _correspondent(user, "sam@example.org")

    with committed():
        sam = _contact(user, "sam@example.org")

    assert not models.Correspondent.objects.exists()
    assert models.Interaction.objects.get().contact == sam


def test_a_save_that_keeps_the_addresses_takes_nothing(user, committed):
    sam = _contact(user, "sam@example.org")
    _correspondent(user, "sam@example.org")
    sam.full_name = "Sam"

    with committed():
        sam.save(update_fields=["full_name", "updated_at"])

    assert models.Correspondent.objects.exists()


def test_a_personal_contact_takes_only_its_owners_correspondent(user, committed):
    colleague = factories.UserFactory(organization=user.organization)
    _correspondent(colleague, "sam@example.org")

    with committed():
        _contact(user, "sam@example.org")

    assert models.Correspondent.objects.get().user == colleague


def test_import_takes_the_correspondents_over(user, committed):
    _correspondent(user, "ada@example.org")
    _correspondent(user, "kept@example.org")
    data = (
        "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Ada\r\nEMAIL:ADA@example.org\r\nEND:VCARD\r\n"
    ).encode()

    with committed():
        result = import_contacts(user, "vcf", data)

    assert result["imported"] == 1
    assert list(models.Correspondent.objects.values_list("value", flat=True)) == [
        "kept@example.org"
    ]
    assert models.Interaction.objects.get(contact__isnull=False).contact.full_name == (
        "Ada"
    )


def test_import_does_not_match_correspondents(user):
    """A correspondent is no contact: the import creates the card."""
    _correspondent(user, "ada@example.org", name="Ada")
    data = b"BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Ada\r\nEMAIL:ada@example.org\r\nEND:VCARD\r\n"

    assert import_contacts(user, "vcf", data)["imported"] == 1


def test_deleting_an_overlay_lets_its_parent_take_the_correspondent(user, committed):
    """Without the overlay, the user sees the parent's address again."""
    parent = factories.ContactFactory(
        owner=None,
        organization=user.organization,
        scope=Scope.ORGANIZATION,
        emails=[{"type": "", "value": "sam@example.org"}],
    )
    overlay = models.Contact.objects.create(
        owner=user,
        organization=user.organization,
        overlay_of=parent,
        emails=[],
        overridden_fields=["emails"],
    )
    _correspondent(user, "sam@example.org")

    with committed():
        overlay.delete()

    assert not models.Correspondent.objects.exists()
    assert models.Interaction.objects.get().contact == parent


def test_a_move_to_another_organization_merges_into_its_contacts(committed):
    new_org = factories.OrganizationFactory(external_id="new.example")
    shared = factories.ContactFactory(
        owner=None,
        organization=new_org,
        scope=Scope.ORGANIZATION,
        emails=[{"type": "", "value": "sam@example.org"}],
    )
    user = factories.UserFactory(email="alice@new.example")
    _correspondent(user, "sam@example.org")

    with committed():
        resolve_organization(user, claims={}, entitlements={})

    assert not models.Correspondent.objects.exists()
    assert models.Interaction.objects.get().contact == shared


def test_a_second_reconciliation_does_nothing(user, committed):
    _correspondent(user, "sam@example.org", score=2.0)
    with committed():
        sam = _contact(user, "sam@example.org")

    assert correspondents.reconcile_contact(sam.pk) == 0
    assert correspondents.reconcile(user) == 0
    assert models.Interaction.objects.get().score == pytest.approx(2.0)


def test_a_late_reconciliation_merges_into_the_current_card(user):
    """The task reads the contact as it is when it runs, not as it was saved."""
    _correspondent(user, "sam@example.org")
    sam = _contact(user, "old@example.org")
    sam.emails = [{"type": "", "value": "sam@example.org"}]
    sam.save()

    assert correspondents.reconcile_contact(sam.pk) == 1
    assert models.Interaction.objects.get().contact == sam


def test_a_reconciliation_of_a_deleted_contact_does_nothing(user):
    _correspondent(user, "sam@example.org")
    sam = _contact(user, "sam@example.org")
    pk = sam.pk
    sam.delete()

    assert correspondents.reconcile_contact(pk) == 0
    assert models.Correspondent.objects.exists()


def test_the_command_merges_what_a_lost_task_left(user):
    _correspondent(user, "sam@example.org")
    _correspondent(user, "kept@example.org")
    sam = _contact(user, "sam@example.org")  # the commit hooks never run

    assert models.Correspondent.objects.count() == 2
    call_command("reconcile_correspondents", stdout=io.StringIO())

    assert list(models.Correspondent.objects.values_list("value", flat=True)) == [
        "kept@example.org"
    ]
    assert models.Interaction.objects.get(contact__isnull=False).contact == sam


# Promotion: the user adds a correspondent to their contacts


def _promote(client, correspondent, **fields):
    """Promote *correspondent* with the form of a contact named Sam."""
    return client.post(
        f"{URL}{correspondent.pk}/promote/",
        {
            "email": correspondent.value,
            "contact": {
                "full_name": "Sam",
                "emails": [{"type": "work", "value": correspondent.value}],
                **fields,
            },
        },
        format="json",
    )


def test_promote_creates_the_contact_with_the_score(client, user):
    correspondent = _correspondent(user, "sam@example.org", score=3.0)

    response = _promote(client, correspondent, job_title="Engineer")

    assert response.status_code == 201, response.content
    sam = models.Contact.objects.get()
    assert response.json()["id"] == str(sam.pk)
    assert (sam.owner, sam.full_name, sam.job_title) == (user, "Sam", "Engineer")
    assert not models.Correspondent.objects.exists()
    interaction = models.Interaction.objects.get()
    assert (interaction.contact, interaction.score) == (sam, pytest.approx(3.0))


@pytest.fixture
def admin(monkeypatch, user):
    """Make *user* an administrator of their organization."""

    def entitlements(self, user_sub, user_email, user_info=None, force_refresh=False):  # pylint: disable=unused-argument
        return {"can_access": True, "is_admin": user_sub == user.sub}

    monkeypatch.setattr(LocalEntitlementsBackend, "get_user_entitlements", entitlements)
    return user


def test_promote_makes_a_personal_contact(client, user):
    correspondent = _correspondent(user, "sam@example.org")

    response = _promote(client, correspondent)

    assert response.status_code == 201
    assert models.Contact.objects.get().owner == user


def test_only_an_admin_can_promote_to_the_organization(client, user):
    correspondent = _correspondent(user, "sam@example.org")

    response = _promote(client, correspondent, is_org_contact=True)

    assert response.status_code == 403
    assert not models.Contact.objects.exists()
    assert models.Correspondent.objects.exists()


def test_an_admin_promotes_to_the_organization(client, admin, committed):
    """Every member who collected the address gets the shared contact."""
    colleague = factories.UserFactory(organization=admin.organization)
    mine = _correspondent(admin, "sam@example.org", score=2.0)
    _correspondent(colleague, "sam@example.org", score=3.0)

    with committed():
        response = _promote(client, mine, is_org_contact=True)

    assert response.status_code == 201, response.content
    shared = models.Contact.objects.get()
    assert (shared.owner, shared.scope) == (None, Scope.ORGANIZATION)
    assert not models.Correspondent.objects.exists()
    scores = {i.user: i.score for i in models.Interaction.objects.all()}
    assert scores == {admin: 2.0, colleague: 3.0}
    assert all(i.contact == shared for i in models.Interaction.objects.all())


def test_promote_merges_into_a_contact_the_user_already_sees(client, user):
    """A reconciliation not done yet: the promotion merges, and creates nothing."""
    sam = _contact(user, "sam@example.org", full_name="Sam Known")
    correspondent = _correspondent(user, "sam@example.org", score=2.0)

    response = _promote(client, correspondent)

    assert response.status_code == 200, response.content
    assert response.json()["id"] == str(sam.pk)
    assert models.Contact.objects.count() == 1
    assert not models.Correspondent.objects.exists()
    assert models.Interaction.objects.get().contact == sam


def test_promote_twice_returns_the_contact_made_first(client, user):
    correspondent = _correspondent(user, "sam@example.org")

    first = _promote(client, correspondent)
    second = _promote(client, correspondent)

    assert (first.status_code, second.status_code) == (201, 200)
    assert second.json()["id"] == first.json()["id"]
    assert models.Contact.objects.count() == 1


def test_promote_after_a_reconciliation_returns_the_contact_that_took_it(
    client, user, committed
):
    """A contact got the address while the user filled the form."""
    correspondent = _correspondent(user, "sam@example.org", score=2.0)
    with committed():
        shared = factories.ContactFactory(
            owner=None,
            organization=user.organization,
            scope=Scope.ORGANIZATION,
            emails=[{"type": "", "value": "sam@example.org"}],
        )
    assert not models.Correspondent.objects.exists()

    response = _promote(client, correspondent)

    assert response.status_code == 200, response.content
    assert response.json()["id"] == str(shared.pk)
    assert models.Contact.objects.count() == 1
    assert models.Interaction.objects.get().contact == shared


def test_promote_of_a_deleted_correspondent_is_not_found(client, user):
    """The user deleted the correspondent meanwhile: nothing is created."""
    correspondent = _correspondent(user, "sam@example.org")
    pk = correspondent.pk
    correspondent.delete()
    correspondent.pk = pk

    response = _promote(client, correspondent)

    assert response.status_code == 404, response.content
    assert not models.Contact.objects.exists()


def test_promote_retry_with_an_edited_address_creates_no_second_contact(client, user):
    """The form changed the address: a retry finds no source, and stops."""
    correspondent = _correspondent(user, "sam@example.org")

    first = _promote(
        client, correspondent, emails=[{"type": "work", "value": "sam.b@example.org"}]
    )
    second = _promote(
        client, correspondent, emails=[{"type": "work", "value": "sam.b@example.org"}]
    )

    assert (first.status_code, second.status_code) == (201, 404)
    assert models.Contact.objects.get().email_values == ["sam.b@example.org"]


def test_promote_needs_the_address_and_the_contact(client, user):
    correspondent = _correspondent(user, "sam@example.org")
    url = f"{URL}{correspondent.pk}/promote/"

    def errors(body):
        response = client.post(url, body, format="json")
        assert response.status_code == 400
        return {error["attr"] for error in response.json()["errors"]}

    assert errors({"contact": {}}) == {"email"}
    assert errors({"email": "x", "contact": {}}) == {"email"}
    assert errors({"email": "sam@example.org"}) == {"contact"}
    assert errors({"email": "sam@example.org", "contact": "Sam"}) == {"contact"}
    assert models.Correspondent.objects.exists()


def test_promote_into_a_contact_the_user_sees_ignores_the_form(client, user):
    """The fields of the form are checked only when a contact is created."""
    sam = _contact(user, "sam@example.org")
    correspondent = _correspondent(user, "sam@example.org")

    response = _promote(client, correspondent, emails="not a list")

    assert response.status_code == 200, response.content
    assert response.json()["id"] == str(sam.pk)


def test_promote_checks_the_fields(client, user):
    correspondent = _correspondent(user, "sam@example.org")

    response = _promote(client, correspondent, emails=[{"value": "not-an-address"}])

    assert response.status_code == 400
    assert not models.Contact.objects.exists()
    assert models.Correspondent.objects.exists()


def test_cannot_promote_another_users_correspondent(client, user):
    other = factories.UserFactory(organization=user.organization)
    correspondent = _correspondent(other, "sam@example.org")

    assert _promote(client, correspondent).status_code == 404

    assert not models.Contact.objects.exists()
    assert models.Correspondent.objects.get().user == other
    assert models.Interaction.objects.get().correspondent == correspondent


def test_promote_of_a_malformed_id_is_not_found(client):
    response = client.post(
        f"{URL}not-a-uuid/promote/",
        {"email": "sam@example.org", "contact": {}},
        format="json",
    )

    assert response.status_code == 404


# Out of the address book


def test_correspondents_stay_out_of_the_address_book(client, user):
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


class _Worker:
    """Run *target* in a thread with its own database connection.

    It keeps what *target* returns or raises.
    """

    def __init__(self, target):
        self._done = threading.Event()
        self._result = None
        self._error = None

        def run():
            try:
                self._result = target()
            except Exception as error:  # noqa: BLE001  # pylint: disable=broad-exception-caught
                self._error = error
            finally:
                connection.close()
                self._done.set()

        threading.Thread(target=run, daemon=True).start()

    def finished(self, timeout):
        """Whether *target* ended within *timeout* seconds."""
        return self._done.wait(timeout)

    def result(self, timeout=10):
        """What *target* returned. Raise what it raised."""
        assert self._done.wait(timeout), "The worker did not end in time."
        if self._error is not None:
            raise self._error
        return self._result


@pytest.mark.django_db(transaction=True)
def test_a_merge_waits_for_a_report_of_the_address():
    user = factories.UserFactory()
    _correspondent(user, "sam@example.org")

    with transaction.atomic():
        _report(user, "sam@example.org")
        merge = _Worker(lambda: _contact(user, "sam@example.org"))
        assert not merge.finished(0.5)
    merge.result()

    assert not models.Correspondent.objects.exists()
    assert models.Interaction.objects.get().count == 2

    models.Contact.objects.all().delete()
    models.User.objects.all().delete()


@pytest.mark.django_db(transaction=True)
def test_a_report_during_a_save_merges_after_the_commit():
    """The report does not wait for the save; the merge after it takes both."""
    user = factories.UserFactory()
    _correspondent(user, "sam@example.org")

    with transaction.atomic():
        sam = _contact(user, "sam@example.org")
        _Worker(lambda: _report(user, "sam@example.org")).result()
        assert models.Correspondent.objects.exists()

    assert not models.Correspondent.objects.exists()
    interaction = models.Interaction.objects.get()
    assert (interaction.contact, interaction.count) == (sam, 2)

    models.Contact.objects.all().delete()
    models.User.objects.all().delete()


def test_the_uid_of_a_merged_correspondent_matches_nothing(user, committed):
    correspondent = _correspondent(user, "sam@example.org")
    with committed():
        sam = _contact(user, "sam@example.org")

    bumped = interactions.record(
        user, "share", [{"type": interactions.UID, "id": correspondent.pk}]
    )

    assert bumped == 0
    assert models.Interaction.objects.get().contact == sam


@pytest.mark.django_db(transaction=True)
def test_a_report_waits_for_another_report_of_the_user():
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
        report = _Worker(lambda: share(high, low))
        assert not report.finished(0.5)
        share(high)

    assert report.result() == 2
    assert [i.count for i in models.Interaction.objects.all()] == [2, 2]

    models.Contact.objects.all().delete()
    models.User.objects.all().delete()


@pytest.mark.django_db(transaction=True)
def test_a_report_by_uid_during_a_save_counts_on_the_contact():
    user = factories.UserFactory()
    correspondent = _correspondent(user, "sam@example.org")

    with transaction.atomic():
        sam = _contact(user, "sam@example.org")
        report = _Worker(
            lambda: interactions.record(
                user, "share", [{"type": interactions.UID, "id": correspondent.pk}]
            )
        )
        assert report.result() == 1

    assert not models.Correspondent.objects.exists()
    interaction = models.Interaction.objects.get()
    assert (interaction.contact, interaction.count) == (sam, 2)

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
        report = _Worker(
            lambda: interactions.record(
                user,
                "email_received",
                [{"type": interactions.EMAIL, "value": "sam@example.org"}],
            )
        )
        assert not report.finished(0.5)

    assert report.result() == 0
    assert not models.Correspondent.objects.exists()
    assert not models.Interaction.objects.exists()

    models.User.objects.all().delete()


@pytest.fixture
def broker_down(monkeypatch):
    """A broker that refuses every message."""

    def refuse(*args, **kwargs):
        raise ConnectionError("The broker is down.")

    monkeypatch.setattr(reconcile_correspondents_task, "send", refuse)


@pytest.mark.django_db(transaction=True)
def test_a_save_succeeds_and_is_journaled_when_the_broker_is_down(broker_down):
    """The merge is best effort: the write and its CardDAV entry go on."""
    user = factories.UserFactory()

    sam = _contact(user, "sam@example.org")

    assert ContactChange.objects.filter(contact_id=sam.pk).exists()

    models.Contact.objects.all().delete()
    models.User.objects.all().delete()


def test_a_web_create_succeeds_when_the_broker_is_down(
    client, user, committed, broker_down
):
    with committed():
        response = client.post(
            CONTACTS_URL,
            {
                "full_name": "Sam",
                "emails": [{"type": "work", "value": "s@example.org"}],
            },
            format="json",
        )

    assert response.status_code == 201, response.content
