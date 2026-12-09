"""The card a user knows under an address, as the search shows it."""

# pylint: disable=missing-function-docstring

import pytest

from core import factories, models
from core.enums import Scope
from core.services import address_book, search

pytestmark = pytest.mark.django_db

ADDRESS = "sam@example.org"


@pytest.fixture(name="user")
def fixture_user():
    """A user of an organization."""
    return factories.UserFactory()


def _emails(*addresses):
    return [{"type": "work", "value": address} for address in addresses]


def _parent(user, scope):
    """A read-only card with ADDRESS: a personal synced one or the organization's."""
    if scope == Scope.PERSONAL:
        return factories.ContactFactory(
            owner=user,
            source="directory",
            external_id="uid=sam",
            emails=_emails(ADDRESS),
        )
    return factories.ContactFactory(
        owner=None,
        organization=user.organization,
        scope=Scope.ORGANIZATION,
        emails=_emails(ADDRESS),
    )


def _overlay(user, parent, emails=None, **fields):
    """*user*'s overlay of *parent*; with *emails*, it overrides the addresses."""
    overlay = models.Contact(
        owner=user,
        organization=user.organization,
        overlay_of=parent,
        emails=emails or [],
        overridden_fields=["emails"] if emails is not None else [],
        **fields,
    )
    overlay.save()
    return overlay


def _searched(user, text):
    """The ids of the contacts the search finds for *text*."""
    return {row.pk for _kind, row in search.search(user, text, kinds=(search.CONTACT,))}


SCOPES = [Scope.PERSONAL, Scope.ORGANIZATION]


@pytest.mark.parametrize("scope", SCOPES)
def test_a_card_without_overlay_is_found(user, scope):
    parent = _parent(user, scope)

    match = address_book.find(user, ADDRESS.upper())

    assert (match.contact, match.target) == (parent, parent)
    assert _searched(user, ADDRESS) == {parent.pk}


@pytest.mark.parametrize("scope", SCOPES)
def test_an_overlay_that_inherits_the_addresses_is_found(user, scope):
    parent = _parent(user, scope)
    overlay = _overlay(user, parent)

    match = address_book.find(user, ADDRESS)

    assert (match.contact, match.target) == (overlay, parent)
    assert _searched(user, ADDRESS) == {overlay.pk}


@pytest.mark.parametrize("scope", SCOPES)
def test_an_overlay_finds_an_address_its_parent_gets_later(user, scope):
    parent = _parent(user, scope)
    parent.emails = []
    parent.save()
    overlay = _overlay(user, parent)

    parent.emails = _emails(ADDRESS)
    parent.save()

    assert address_book.find(user, ADDRESS).contact == overlay
    assert _searched(user, ADDRESS) == {overlay.pk}


@pytest.mark.parametrize("scope", SCOPES)
def test_an_overlay_that_replaces_the_addresses_hides_the_old_one(user, scope):
    parent = _parent(user, scope)
    overlay = _overlay(user, parent, _emails("other@example.org"))

    assert address_book.find(user, ADDRESS) is None
    assert _searched(user, ADDRESS) == set()
    match = address_book.find(user, "other@example.org")
    assert (match.contact, match.target) == (overlay, parent)


@pytest.mark.parametrize("scope", SCOPES)
def test_an_overlay_that_clears_the_addresses_hides_them(user, scope):
    parent = _parent(user, scope)
    _overlay(user, parent, [])

    assert address_book.find(user, ADDRESS) is None
    assert _searched(user, ADDRESS) == set()


@pytest.mark.parametrize("scope", SCOPES)
def test_a_trashed_overlay_hides_the_card(user, scope):
    parent = _parent(user, scope)
    overlay = _overlay(user, parent)
    overlay.deleted_at = overlay.created_at
    overlay.save()

    assert address_book.find(user, ADDRESS) is None
    assert _searched(user, ADDRESS) == set()


def test_another_users_overlay_changes_nothing(user):
    parent = _parent(user, Scope.ORGANIZATION)
    colleague = factories.UserFactory(organization=user.organization)
    _overlay(colleague, parent, [])

    assert address_book.find(user, ADDRESS).contact == parent


def test_a_trashed_card_is_not_found(user):
    parent = _parent(user, Scope.ORGANIZATION)
    parent.deleted_at = parent.created_at
    parent.save()

    assert address_book.find(user, ADDRESS) is None


def test_a_personal_card_comes_before_an_older_organization_card(user):
    _parent(user, Scope.ORGANIZATION)
    mine = factories.ContactFactory(owner=user, emails=_emails(ADDRESS))

    assert address_book.find(user, ADDRESS).contact == mine


def test_the_oldest_card_of_a_book_comes_first(user):
    first = factories.ContactFactory(owner=user, emails=_emails(ADDRESS))
    factories.ContactFactory(owner=user, emails=_emails(ADDRESS))

    assert address_book.find(user, ADDRESS).contact == first


def test_cards_of_other_users_and_organizations_are_not_found(user):
    factories.ContactFactory(
        owner=factories.UserFactory(organization=user.organization),
        emails=_emails(ADDRESS),
    )
    factories.ContactFactory(
        owner=None,
        organization=factories.OrganizationFactory(),
        scope=Scope.ORGANIZATION,
        emails=_emails(ADDRESS),
    )

    assert address_book.find(user, ADDRESS) is None
