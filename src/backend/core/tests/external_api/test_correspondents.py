"""Correspondents: unknown addresses kept from interactions, in the search."""

import datetime
import threading

from django.db import connection, transaction
from django.utils import timezone

import pytest
from rest_framework.test import APIClient

from core import factories, models
from core.services import correspondents, interactions, user_transactions

from .conftest import card_email, card_id, card_name, contact, uid, vendor

pytestmark = pytest.mark.django_db

INTERACTIONS = "/external_api/v1.0/interactions/"
SEARCH = "/external_api/v1.0/search/"
ADD = "/external_api/v1.0/contacts/"


def _send(client, *items, kind="email_sent"):
    response = client.post(
        INTERACTIONS, {"kind": kind, "items": list(items)}, format="json"
    )
    assert response.status_code == 204, response.content
    return response


def _correspondent(user, address, *, name="", score=1.0, days_ago=0):
    """A correspondent of *user* with one interaction, *days_ago* days ago."""
    correspondent = correspondents.collect(user, address, name=name)
    models.Interaction.add(
        user,
        correspondent=correspondent,
        weight=score,
        count=1,
        at=timezone.now() - datetime.timedelta(days=days_ago),
    )
    return correspondent


def _results(response):
    assert response.status_code == 200, response.content
    return response.json()["results"]


# Creation from interactions


def test_an_unknown_address_becomes_a_correspondent(messages_api, user):
    """An unknown address becomes a correspondent, with its score."""
    _send(messages_api, {"email": "Stranger@Example.org", "name": "Sam Stranger"})

    correspondent = models.Correspondent.objects.get()
    assert (
        correspondent.user,
        correspondent.kind,
        correspondent.value,
        correspondent.name,
    ) == (
        user,
        models.CorrespondentKind.EMAIL,
        "stranger@example.org",
        "Sam Stranger",
    )
    interaction = models.Interaction.objects.get()
    assert (interaction.correspondent, interaction.count, interaction.score) == (
        correspondent,
        1,
        1.0,
    )
    assert not models.Contact.objects.exists()


def test_the_same_address_twice_is_one_correspondent(messages_api):
    """The same address reported twice is one correspondent, picked twice."""
    _send(messages_api, {"email": "sam@example.org"})
    _send(messages_api, {"email": "SAM@example.org"})

    assert models.Correspondent.objects.count() == 1
    assert models.Interaction.objects.get().count == 2


def test_collect_creates_one_correspondent_only(user):
    """Two creations of the same correspondent make one row."""
    first = correspondents.collect(user, "sam@example.org")
    second = correspondents.collect(user, "sam@example.org")

    assert first == second
    assert models.Correspondent.objects.count() == 1


def test_the_first_name_stays(messages_api):
    """A later name does not replace the name of a correspondent."""
    _send(messages_api, {"email": "sam@example.org"})
    _send(messages_api, {"email": "sam@example.org", "name": "Sam"})
    _send(messages_api, {"email": "sam@example.org", "name": "Samuel"})

    correspondent = models.Correspondent.objects.get()
    assert correspondent.name == "Sam"
    assert " sam" in correspondent.search_text
    assert correspondent.sort_key == "sam"


def test_a_kind_off_the_list_creates_nothing(messages_api):
    """An email received does not create a correspondent."""
    _send(messages_api, {"email": "spam@example.org"}, kind="email_received")

    assert not models.Correspondent.objects.exists()
    assert not models.Interaction.objects.exists()


def test_a_kind_off_the_list_counts_on_an_existing_correspondent(messages_api):
    """An email received still counts on a correspondent that exists."""
    _send(messages_api, {"email": "sam@example.org"})
    _send(messages_api, {"email": "sam@example.org"}, kind="email_received")

    assert models.Interaction.objects.get().count == 2


def test_a_kind_off_the_list_names_an_existing_correspondent(messages_api):
    """An email received gives its name to a correspondent with no name."""
    _send(messages_api, {"email": "sam@example.org"})
    _send(
        messages_api,
        {"email": "sam@example.org", "name": "Sam"},
        kind="email_received",
    )

    assert models.Correspondent.objects.get().name == "Sam"


def test_the_kinds_that_collect_create_correspondents(messages_api, settings):
    """Only the kinds with "collects" in INTERACTION_KINDS create one."""
    settings.INTERACTION_KINDS = {
        **settings.INTERACTION_KINDS,
        "email_sent": {"weight": 1.0},
        "email_received": {"weight": 0.2, "collects": True},
    }

    _send(messages_api, {"email": "sam@example.org"})
    assert not models.Correspondent.objects.exists()

    _send(messages_api, {"email": "sam@example.org"}, kind="email_received")
    assert models.Correspondent.objects.count() == 1


def test_the_users_own_address_creates_nothing(messages_api, user):
    """The user's own address never becomes a correspondent."""
    _send(messages_api, {"email": user.email.upper()})

    assert not models.Correspondent.objects.exists()


def test_a_known_address_counts_on_the_contact(messages_api, user):
    """An address of a contact counts on the contact, not on a correspondent."""
    bob = contact(user, full_name="Bob", emails=("bob@example.org",))
    org_card = contact(org=user.organization, emails=("org@example.org",))

    _send(messages_api, {"email": "bob@example.org"}, {"email": "org@example.org"})

    assert not models.Correspondent.objects.exists()
    assert {row.contact_id for row in models.Interaction.objects.all()} == {
        bob.pk,
        org_card.pk,
    }


def test_another_users_contact_is_unknown(messages_api, user):
    """A personal contact of another user does not stop the creation."""
    contact(factories.UserFactory(organization=user.organization), emails=("b@x.org",))

    _send(messages_api, {"email": "b@x.org"})

    assert models.Correspondent.objects.get().user == user


def test_a_uid_of_a_correspondent_counts_on_it(api, user):
    """The uid of a correspondent's card counts on that correspondent."""
    correspondent = _correspondent(user, "sam@example.org")

    _send(api, {"uid": uid(correspondent)}, kind="share")

    assert models.Interaction.objects.get(correspondent=correspondent).count == 2


def test_a_uid_of_another_users_correspondent_is_ignored(api, user):
    """The uid of another user's correspondent is ignored."""
    other = factories.UserFactory(organization=user.organization)
    correspondent = _correspondent(other, "sam@example.org")

    _send(api, {"uid": uid(correspondent)}, kind="share")

    assert models.Interaction.objects.get(correspondent=correspondent).count == 1
    assert not models.Interaction.objects.filter(user=user).exists()


# Search


def test_the_search_returns_a_correspondent_with_the_flag(api, user):
    """The search returns a correspondent, flagged isCollected."""
    correspondent = _correspondent(
        user, "sam.stranger@example.org", name="Sam Stranger"
    )

    (card,) = _results(api.get(SEARCH, {"q": "stran"}))

    assert card == {
        "@type": "Card",
        "version": "1.0",
        "uid": f"urn:uuid:{correspondent.pk}",
        "kind": "individual",
        "name": {"full": "Sam Stranger"},
        "emails": {"e1": {"address": "sam.stranger@example.org", "pref": 1}},
        "numerique.gouv.fr:isOrg": False,
        "numerique.gouv.fr:source": "",
        "numerique.gouv.fr:isCollected": True,
    }


def test_contact_cards_have_no_other_flag(api, user):
    """A contact's card carries no isCollected flag."""
    contact(user, full_name="Bob", emails=("bob@example.org",))

    (card,) = _results(api.get(SEARCH, {"q": "bob"}))

    assert "numerique.gouv.fr:isCollected" not in card


def test_correspondents_rank_with_the_contacts(api, user):
    """Correspondents rank with the contacts, by score."""
    bob = contact(user, full_name="Bob", emails=("bob@example.org",))
    models.Interaction.record(user, contact=bob, weight=2.0)
    _correspondent(user, "often@example.org", score=5.0)
    _correspondent(user, "rare@example.org", score=0.5)

    results = _results(api.get(SEARCH))

    assert [card_email(card) for card in results] == [
        "often@example.org",
        "bob@example.org",
        "rare@example.org",
    ]


def _emails(api):
    return [card_email(card) for card in _results(api.get(SEARCH))]


def test_a_contact_comes_before_a_correspondent_with_the_same_score(api, user):
    """The weight puts a contact first, before the names."""
    bob = contact(user, full_name="Zoe", emails=("zoe@example.org",))
    models.Interaction.record(user, contact=bob, weight=2.0)
    _correspondent(user, "amy@example.org", name="Amy", score=2.0)

    assert _emails(api) == ["zoe@example.org", "amy@example.org"]


def test_a_correspondent_with_more_than_twice_the_score_comes_first(api, user):
    """Half of 4.5 is more than 2."""
    bob = contact(user, full_name="Bob", emails=("bob@example.org",))
    models.Interaction.record(user, contact=bob, weight=2.0)
    _correspondent(user, "sam@example.org", score=4.5)

    assert _emails(api) == ["sam@example.org", "bob@example.org"]


@pytest.mark.parametrize(
    ("weight", "first"),
    [(1.0, "sam@example.org"), (0.5, "bob@example.org"), (0.0, "bob@example.org")],
)
def test_the_setting_sets_the_weight(api, user, settings, weight, first):
    """Sam's 3 counts as 3, 1.5 or 0 against Bob's 2."""
    settings.CORRESPONDENTS_RANK_WEIGHT = weight
    bob = contact(user, full_name="Bob", emails=("bob@example.org",))
    models.Interaction.record(user, contact=bob, weight=2.0)
    _correspondent(user, "sam@example.org", score=3.0)

    assert _emails(api)[0] == first


def test_the_weight_leaves_the_stored_score(api, user):
    """The search weighs the rank it reads, not the score it stores."""
    correspondent = _correspondent(user, "sam@example.org", score=3.0)

    _results(api.get(SEARCH))

    assert models.Interaction.objects.get(
        correspondent=correspondent
    ).score == pytest.approx(3.0)


def test_a_promoted_contact_ranks_with_its_whole_score(
    api, user, django_capture_on_commit_callbacks
):
    """The contact gets the whole score, and the weight no longer applies."""
    bob = contact(user, full_name="Bob", emails=("bob@example.org",))
    models.Interaction.record(user, contact=bob, weight=2.0)
    _correspondent(user, "sam@example.org", score=3.0)
    assert _emails(api) == ["bob@example.org", "sam@example.org"]

    with django_capture_on_commit_callbacks(execute=True):
        sam = contact(user, full_name="Sam", emails=("sam@example.org",))

    assert models.Interaction.objects.get(contact=sam).score == pytest.approx(3.0)
    assert _emails(api) == ["sam@example.org", "bob@example.org"]


def test_a_query_matches_a_correspondent_by_name_or_address(api, user):
    """A query matches a correspondent on its name or address."""
    _correspondent(user, "sam@example.org", name="Sam Stranger")
    _correspondent(user, "ann@stranger.example")

    names = [card_name(card) for card in _results(api.get(SEARCH, {"q": "stranger"}))]

    assert set(names) == {"ann@stranger.example", "Sam Stranger"}


def test_the_group_kind_leaves_correspondents_out(api, user):
    """A search for groups only leaves correspondents out."""
    _correspondent(user, "sam@example.org")

    assert _results(api.get(SEARCH, {"kind": "group"})) == []


def test_another_users_correspondents_are_not_found(api, user):
    """The search never returns another user's correspondents."""
    _correspondent(
        factories.UserFactory(organization=user.organization), "sam@example.org"
    )

    assert _results(api.get(SEARCH, {"q": "sam"})) == []


def test_a_search_uid_round_trips(api, user):
    """A card from the search names the correspondent in /interactions/."""
    _correspondent(user, "sam@example.org")
    (card,) = _results(api.get(SEARCH, {"q": "sam"}))

    _send(api, {"uid": card["uid"]}, kind="share")

    assert models.Interaction.objects.get(correspondent_id=card_id(card)).count == 2


def test_the_schema_documents_the_flag():
    """The card schema documents the isCollected flag."""
    schema = APIClient().get("/external_api/v1.0/swagger.json").json()

    contact_card = schema["components"]["schemas"]["ContactCard"]["properties"]
    assert "numerique.gouv.fr:isCollected" in contact_card
    item = schema["components"]["schemas"]["InteractionItemRequest"]["properties"]
    assert "name" in item


# Add as contact


def test_add_as_contact_takes_the_correspondent_over(api, user):
    """ "Add as contact" moves the score and deletes the correspondent."""
    _correspondent(user, "sam@example.org", name="Sam", score=3.0)

    response = api.post(ADD, {"email": "sam@example.org"}, format="json")

    assert response.status_code == 201
    assert not models.Correspondent.objects.exists()
    created = models.Contact.objects.get()
    interaction = models.Interaction.objects.get(user=user)
    assert interaction.contact == created
    # The correspondent's score plus the "added_as_contact" boost.
    assert interaction.score == pytest.approx(5.0)
    assert interaction.count == 2
    assert vendor(response.json(), "isOrg") is False


@pytest.mark.django_db(transaction=True)
def test_add_as_contact_waits_for_a_report_of_the_address(api, user):
    """A report holds the user and the address until it commits."""
    outcome = {}

    def add():
        try:
            outcome["status"] = api.post(
                ADD, {"email": "sam@example.org"}, format="json"
            ).status_code
        finally:
            connection.close()

    with user_transactions.serialize_for_user(user):
        interactions.record(
            user,
            "email_sent",
            [{"type": interactions.EMAIL, "value": "sam@example.org"}],
        )
        thread = threading.Thread(target=add)
        thread.start()
        thread.join(0.5)
        assert thread.is_alive()
    thread.join(10)

    assert outcome == {"status": 201}
    assert not models.Correspondent.objects.exists()
    assert models.Interaction.objects.get().count == 2

    models.Contact.objects.all().delete()
    models.User.objects.all().delete()


@pytest.mark.django_db(transaction=True)
def test_add_as_contact_waits_for_a_save_of_the_address(api, user):
    """A save holds the CardDAV counter: the addition waits, no deadlock."""
    outcome = {}

    def add():
        try:
            outcome["status"] = api.post(
                ADD, {"email": "sam@example.org"}, format="json"
            ).status_code
        finally:
            connection.close()

    with transaction.atomic():
        contact(user, emails=["other@example.org"])
        thread = threading.Thread(target=add)
        thread.start()
        thread.join(0.5)
        assert thread.is_alive()
        contact(user, emails=["sam@example.org"])
    thread.join(10)

    assert outcome == {"status": 201}
    assert models.Contact.objects.count() == 3

    models.Contact.objects.all().delete()
    models.User.objects.all().delete()


def test_an_address_too_long_to_keep_is_refused(messages_api):
    """The address of a correspondent has at most 254 characters."""
    address = f"{'a' * 64}@{'b' * 60}.{'c' * 60}.{'d' * 60}.{'e' * 10}.org"
    assert len(address) > 254

    response = messages_api.post(
        INTERACTIONS,
        {"kind": "email_sent", "items": [{"email": address}]},
        format="json",
    )

    assert response.status_code == 400
    assert not models.Correspondent.objects.exists()
