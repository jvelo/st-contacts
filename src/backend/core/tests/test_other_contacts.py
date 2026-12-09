"""Collected rows ("Other contacts"): the model, the web API, and every place
of the address book that must not show them."""

# pylint: disable=missing-function-docstring,redefined-outer-name,unused-argument

from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

import pytest
from rest_framework.test import APIClient

from core import factories, models
from core.authentication.backends import _move_user_data
from core.enums import Scope
from core.services.interactions import collect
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


@pytest.fixture
def other(user):
    """A collected row of *user*, with an interaction."""
    row = collect(user, "Bob@Example.org", "Bob")
    models.Interaction.record(user, contact=row, weight=1.0)
    return row


def _ids(response):
    data = response.json()
    rows = data["results"] if isinstance(data, dict) else data
    return [row["id"] for row in rows]


def _interaction(user, contact):
    return models.Interaction.objects.get(user=user, contact=contact)


# --- the model -----------------------------------------------------------


def test_a_collected_row_stores_its_address_normalized(other):
    assert other.emails == [{"type": "", "value": "bob@example.org"}]
    assert (other.scope, other.collected, other.full_name) == (
        Scope.PERSONAL,
        True,
        "Bob",
    )


def test_the_address_book_manager_leaves_collected_rows_out(user, other):
    assert not models.Contact.objects.filter(pk=other.pk).exists()
    assert models.Contact.all_objects.filter(pk=other.pk).exists()


def test_a_collected_row_is_personal(user):
    row = models.Contact(
        owner=None,
        organization=user.organization,
        scope=Scope.ORGANIZATION,
        collected=True,
        emails=[{"type": "", "value": "a@example.org"}],
    )
    with pytest.raises(ValidationError):
        row.save()


def test_a_collected_row_holds_one_address(user):
    row = models.Contact(
        owner=user,
        organization=user.organization,
        collected=True,
        emails=[
            {"type": "", "value": "a@example.org"},
            {"type": "", "value": "b@example.org"},
        ],
    )
    with pytest.raises(ValidationError):
        row.save()


def test_a_user_has_one_collected_row_per_address(user, other):
    with pytest.raises(IntegrityError), transaction.atomic():
        models.Contact(
            owner=user,
            organization=user.organization,
            collected=True,
            emails=[{"type": "", "value": "BOB@example.org"}],
        ).save()
    assert collect(user, "bob@EXAMPLE.org") == other


def test_two_users_each_have_their_row(user, other):
    colleague = factories.UserFactory(organization=user.organization)

    assert collect(colleague, "bob@example.org") != other


def test_merge_adds_the_decayed_scores(user, settings):
    settings.INTERACTION_HALF_LIFE_DAYS = 10
    now = timezone.now()
    source = collect(user, "bob@example.org")
    target = factories.ContactFactory(owner=user, emails=[])
    models.Interaction.record(
        user, contact=source, weight=4.0, now=now - timedelta(days=10)
    )
    models.Interaction.record(user, contact=target, weight=1.0, now=now)

    models.Interaction.merge(source, target)

    merged = _interaction(user, target)
    assert (merged.count, merged.score, merged.last_interaction_at) == (2, 3.0, now)


# --- promotion -----------------------------------------------------------


def test_a_new_contact_absorbs_the_collected_row(client, user, other):
    response = client.post(
        CONTACTS_URL,
        {"full_name": "Bob Martin", "emails": [{"value": "bob@example.org"}]},
        format="json",
    )

    assert response.status_code == 201
    assert not models.Contact.all_objects.filter(pk=other.pk).exists()
    assert _interaction(user, response.json()["id"]).count == 1


def test_an_edited_contact_absorbs_the_collected_row(client, user, other):
    bob = factories.ContactFactory(owner=user, emails=[])

    response = client.patch(
        f"{CONTACTS_URL}{bob.pk}/",
        {"emails": [{"value": "BOB@example.org"}]},
        format="json",
    )

    assert response.status_code == 200
    assert not models.Contact.all_objects.filter(pk=other.pk).exists()
    assert _interaction(user, bob).count == 1


def test_a_restored_contact_absorbs_the_collected_row(client, user):
    bob = factories.ContactFactory(
        owner=user,
        emails=[{"value": "bob@example.org"}],
        deleted_at=timezone.now(),
    )
    row = collect(user, "bob@example.org")

    assert client.post(f"{CONTACTS_URL}{bob.pk}/restore/").status_code == 200

    assert not models.Contact.all_objects.filter(pk=row.pk).exists()


def test_an_organization_contact_absorbs_the_rows_of_its_members(user, other):
    colleague = factories.UserFactory(organization=user.organization)
    theirs = collect(colleague, "bob@example.org")
    elsewhere = collect(factories.UserFactory(), "bob@example.org")

    shared = factories.ContactFactory(
        owner=None,
        organization=user.organization,
        emails=[{"value": "bob@example.org"}],
    )

    remaining = models.Contact.all_objects.filter(collected=True)
    assert list(remaining) == [elsewhere]
    assert {row.user_id for row in shared.interactions.all()} == {user.pk}
    assert theirs.pk not in {row.pk for row in remaining}


def test_another_users_contact_absorbs_nothing(user, other):
    colleague = factories.UserFactory(organization=user.organization)

    factories.ContactFactory(owner=colleague, emails=[{"value": "bob@example.org"}])

    assert models.Contact.all_objects.filter(pk=other.pk).exists()


def test_promote_moves_the_row_into_the_address_book(client, user, other):
    label = models.ContactLabel.objects.create(owner=user, name="Friends")

    response = client.post(
        f"{URL}{other.pk}/promote/",
        {"full_name": "Bob Martin", "label_ids": [str(label.pk)]},
        format="json",
    )

    assert response.status_code == 200
    data = response.json()
    assert (data["id"], data["display_name"], data["label_ids"]) == (
        str(other.pk),
        "Bob Martin",
        [str(label.pk)],
    )
    other.refresh_from_db()
    assert other.collected is False
    assert _interaction(user, other).count == 1
    assert client.get(f"{CONTACTS_URL}{other.pk}/").status_code == 200


def test_promote_checks_the_fields(client, other):
    response = client.post(
        f"{URL}{other.pk}/promote/",
        {"emails": [{"value": "not an address"}]},
        format="json",
    )

    assert response.status_code == 400
    other.refresh_from_db()
    assert other.collected is True


def test_a_vcard_import_absorbs_the_collected_row(user, other):
    vcard = (
        "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Bob Martin\r\n"
        "EMAIL:bob@example.org\r\nEND:VCARD\r\n"
    )

    result = import_contacts(user, "vcf", vcard.encode())

    assert (result["imported"], result["skipped"]) == (1, 0)
    contact = models.Contact.objects.get(owner=user)
    assert contact.full_name == "Bob Martin"
    assert not models.Contact.all_objects.filter(pk=other.pk).exists()
    assert _interaction(user, contact).count == 1


def test_an_import_that_restores_a_contact_absorbs_the_collected_row(user):
    bob = factories.ContactFactory(
        owner=user,
        emails=[{"value": "bob@example.org"}],
        deleted_at=timezone.now(),
    )
    row = collect(user, "bob@example.org")
    csv = "Prénom,email\nBob,bob@example.org\n"

    result = import_contacts(user, "csv", csv.encode())

    assert result["imported"] == 1
    bob.refresh_from_db()
    assert bob.deleted_at is None
    assert not models.Contact.all_objects.filter(pk=row.pk).exists()


# --- the web API ---------------------------------------------------------


def test_the_list_puts_the_most_used_first(client, user, other):
    rare = collect(user, "rare@example.org")
    unused = collect(user, "unused@example.org")
    models.Interaction.record(user, contact=other, weight=1.0)
    models.Interaction.record(user, contact=rare, weight=0.5)

    response = client.get(URL)

    assert response.status_code == 200
    assert _ids(response) == [str(other.pk), str(rare.pk), str(unused.pk)]
    assert response.json()["results"][0] == {
        "id": str(other.pk),
        "display_name": "Bob",
        "full_name": "Bob",
        "emails": [{"type": "", "value": "bob@example.org"}],
        "created_at": other.created_at.isoformat().replace("+00:00", "Z"),
    }


def test_the_list_searches(client, user, other):
    collect(user, "alice@example.org")

    assert _ids(client.get(URL, {"q": "bob"})) == [str(other.pk)]


def test_the_list_holds_only_the_users_rows(client, user, other):
    collect(factories.UserFactory(organization=user.organization), "x@example.org")
    factories.ContactFactory(owner=user)

    assert _ids(client.get(URL)) == [str(other.pk)]


def test_delete_removes_the_row(client, other):
    assert client.delete(f"{URL}{other.pk}/").status_code == 204

    assert not models.Contact.all_objects.filter(pk=other.pk).exists()


def test_another_users_row_is_not_found(user, other):
    client = APIClient()
    client.force_login(factories.UserFactory(organization=user.organization))

    assert client.delete(f"{URL}{other.pk}/").status_code == 404
    assert client.post(f"{URL}{other.pk}/promote/", {}).status_code == 404


def test_a_contact_is_not_an_other_contact(client, user):
    bob = factories.ContactFactory(owner=user)

    assert client.delete(f"{URL}{bob.pk}/").status_code == 404


# --- the address book does not show collected rows -------------------------


def test_the_contact_list_leaves_them_out(client, user, other):
    bob = factories.ContactFactory(owner=user)

    assert _ids(client.get(CONTACTS_URL)) == [str(bob.pk)]
    assert _ids(client.get(CONTACTS_URL, {"q": "bob@example"})) == []
    assert _ids(client.get(CONTACTS_URL, {"trash": "true"})) == []


def test_the_contact_endpoints_do_not_find_them(client, other):
    detail = f"{CONTACTS_URL}{other.pk}/"

    assert client.get(detail).status_code == 404
    assert client.patch(detail, {"full_name": "X"}, format="json").status_code == 404
    assert client.delete(detail).status_code == 404
    assert client.post(f"{detail}favorite/").status_code == 404
    assert client.post(f"{detail}restore/").status_code == 404
    assert not other.favorited_by.exists()


def test_exports_leave_them_out(client, user, other):
    factories.ContactFactory(owner=user, full_name="Carol")

    vcf = client.get(f"{CONTACTS_URL}export-vcf/").content.decode()
    csv = client.get(f"{CONTACTS_URL}export-csv/").content.decode()

    assert "Carol" in vcf
    assert "Carol" in csv
    assert "bob@example.org" not in vcf
    assert "bob@example.org" not in csv


def test_a_group_does_not_take_them(client, user, other):
    team = factories.ContactGroupFactory(owner=user)

    response = client.post(
        f"/api/v1.0/groups/{team.pk}/add-contact/",
        {"contact_id": str(other.pk)},
        format="json",
    )

    assert response.status_code == 404
    assert not team.memberships.exists()


def test_group_counts_and_lists_leave_them_out(client, user, other):
    team = factories.ContactGroupFactory(owner=user)
    models.ContactGroupMembership.objects.create(group=team, contact=other)
    member = factories.ContactFactory(owner=user)
    models.ContactGroupMembership.objects.create(group=team, contact=member)

    groups = client.get("/api/v1.0/groups/").json()
    contacts = client.get(f"/api/v1.0/groups/{team.pk}/contacts/").json()

    assert groups[0]["members_count"] == 1
    assert [row["id"] for row in contacts] == [str(member.pk)]


def test_labels_do_not_count_them(client, user, other):
    label = models.ContactLabel.objects.create(owner=user, name="Friends")
    factories.ContactFactory(owner=user).labels.add(label)
    # No endpoint puts a label on a collected row; the count holds anyway.
    other.labels.add(label)

    labels = client.get("/api/v1.0/labels/").json()

    assert [(row["name"], row["contacts_count"]) for row in labels] == [("Friends", 1)]


def test_an_import_does_not_skip_a_card_because_of_them(user, other):
    vcard = (
        "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Bob\r\nEMAIL:bob@example.org\r\nEND:VCARD\r\n"
    )

    assert import_contacts(user, "vcf", vcard.encode())["skipped"] == 0


def test_a_new_organization_takes_them_along(user, other):
    new_org = factories.OrganizationFactory()
    old_org_id = user.organization_id
    user.organization = new_org
    user.save()

    _move_user_data(user, old_org_id, new_org)

    other.refresh_from_db()
    assert other.organization == new_org
