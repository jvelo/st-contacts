"""Collected rows ("Other contacts") are in no address book."""

# pylint: disable=missing-function-docstring,redefined-outer-name,unused-argument

from django.test import Client

import pytest

from core import factories, models
from core.services.interactions import collect

from carddav.models import ContactChange
from carddav.tests.test_carddav import (
    PERSONAL,
    dav,
    get,
    hrefs,
    make_channel,
    put,
    sync,
)

pytestmark = pytest.mark.django_db

VCARD = (
    "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Sam Martin\r\n"
    "EMAIL;TYPE=WORK:sam@example.org\r\nEND:VCARD\r\n"
)


@pytest.fixture
def user():
    return factories.UserFactory(email="user@example.org")


@pytest.fixture
def auth(user):
    _channel, headers = make_channel(user)
    return headers


@pytest.fixture
def other(user):
    return collect(user, "sam@example.org", "Sam")


def _listed(auth):
    return hrefs(dav(Client(), "PROPFIND", PERSONAL, headers=auth, depth="1"))


def test_the_personal_book_leaves_them_out(auth, user, other):
    bob = factories.ContactFactory(owner=user)

    listed = _listed(auth)

    assert f"{PERSONAL}{bob.pk}.vcf" in listed
    assert f"{PERSONAL}{other.pk}.vcf" not in listed
    assert get(auth, f"{PERSONAL}{other.pk}.vcf").status_code == 404


def test_they_are_not_journaled(user, other):
    other.full_name = "Samuel"
    other.save()
    other.delete()

    assert not ContactChange.objects.exists()


def test_a_sync_does_not_report_them(auth, user):
    _response, token = sync(auth, PERSONAL)
    row = collect(user, "sam@example.org", "Sam")
    row.full_name = "Samuel"
    row.save()

    response, _token = sync(auth, PERSONAL, token)

    assert f"{PERSONAL}{row.pk}.vcf" not in hrefs(response)


def test_a_promoted_row_shows_at_the_next_sync(auth, user, other):
    _response, token = sync(auth, PERSONAL)
    other.collected = False
    other.save()

    response, _token = sync(auth, PERSONAL, token)

    assert f"{PERSONAL}{other.pk}.vcf" in hrefs(response)


def test_a_put_under_their_name_does_not_write_them(auth, user, other):
    response = put(auth, f"{PERSONAL}{other.pk}.vcf", VCARD)

    assert response.status_code == 201
    contact = models.Contact.objects.get(owner=user)
    assert contact.pk != other.pk


def test_a_new_card_absorbs_the_collected_row(auth, user, other):
    models.Interaction.record(user, contact=other)

    assert put(auth, f"{PERSONAL}new.vcf", VCARD).status_code == 201

    contact = models.Contact.objects.get(owner=user)
    assert not models.Contact.all_objects.filter(pk=other.pk).exists()
    assert models.Interaction.objects.get(user=user).contact_id == contact.pk


def test_a_group_card_does_not_take_them(user, other):
    _channel, auth = make_channel(user, groups=True)
    group_card = (
        "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Team\r\nN:Team;;;;\r\n"
        "X-ADDRESSBOOKSERVER-KIND:group\r\n"
        f"X-ADDRESSBOOKSERVER-MEMBER:urn:uuid:{other.pk}\r\nEND:VCARD\r\n"
    )

    assert put(auth, f"{PERSONAL}team.vcf", group_card).status_code == 201

    assert not models.ContactGroupMembership.objects.exists()
