"""Other contacts from the external API: interactions collect unknown
addresses, the search suggests them, "Add as contact" promotes them."""

import pytest

from core import factories, models
from core.services.interactions import collect, record

from .conftest import card_id, contact, group, vendor

pytestmark = pytest.mark.django_db

INTERACTIONS_URL = "/external_api/v1.0/interactions/"
SEARCH_URL = "/external_api/v1.0/search/"
CONTACTS_URL = "/external_api/v1.0/contacts/"


def _send(client, *items, kind="email_sent"):
    return client.post(
        INTERACTIONS_URL, {"kind": kind, "items": list(items)}, format="json"
    )


def _collected():
    return models.Contact.all_objects.filter(collected=True)


def test_an_unknown_address_is_collected(messages_api, user):
    """An unknown address becomes a collected row, with the interaction."""
    response = _send(messages_api, {"email": "Stranger@Example.org", "name": "Sam"})

    assert response.status_code == 204
    row = _collected().get()
    assert (row.owner, row.full_name, row.email_values) == (
        user,
        "Sam",
        ["stranger@example.org"],
    )
    assert models.Interaction.objects.get(user=user).contact_id == row.pk


@pytest.mark.parametrize("kind", ["share", "email_sent", "event_invite", "mention"])
def test_the_listed_kinds_collect(user, kind):
    """Every kind of OTHER_CONTACTS_KINDS collects."""
    record(user, kind, [{"type": "email", "value": "sam@example.org"}])

    assert _collected().count() == 1


def test_an_email_received_does_not_collect(messages_api):
    """An email received does not collect: anyone can send one."""
    _send(messages_api, {"email": "spam@example.org"}, kind="email_received")

    assert not _collected().exists()


def test_the_kinds_follow_the_setting(messages_api, settings):
    """OTHER_CONTACTS_KINDS decides which kinds collect."""
    settings.OTHER_CONTACTS_KINDS = ["email_received"]

    _send(messages_api, {"email": "sam@example.org"}, kind="email_received")
    _send(messages_api, {"email": "kim@example.org"}, kind="email_sent")

    assert [row.email_values for row in _collected()] == [["sam@example.org"]]


def test_the_users_own_address_is_not_collected(messages_api, user):
    """The user's own address is not collected."""
    _send(messages_api, {"email": user.email.upper()})

    assert not _collected().exists()


def test_a_known_address_is_not_collected(messages_api, user):
    """An address of a contact or a group is not collected."""
    bob = contact(user, full_name="Bob", emails=("bob@example.org",))
    group(org=user.organization, name="Accueil", email="accueil@example.org")

    _send(messages_api, {"email": "bob@example.org"}, {"email": "accueil@example.org"})

    assert not _collected().exists()
    assert models.Interaction.objects.get(contact=bob).count == 1


def test_a_trashed_contacts_address_is_collected(messages_api, user):
    """The address of a trashed contact is collected: the user sees no card."""
    contact(user, emails=("bob@example.org",), deleted_at="2026-01-01T00:00:00Z")

    _send(messages_api, {"email": "bob@example.org"})

    assert _collected().count() == 1


def test_repeated_reports_hit_one_row(messages_api, user):
    """Repeated reports of any kind hit the same row."""
    _send(messages_api, {"email": "sam@example.org"})
    _send(messages_api, {"email": "SAM@example.org"}, kind="email_received")
    _send(messages_api, {"email": "sam@example.org"}, {"email": "Sam@example.org"})

    row = _collected().get()
    assert models.Interaction.objects.get(user=user, contact=row).count == 3


def test_the_first_name_stays(messages_api):
    """The row takes the first name it is given, and keeps it."""
    _send(messages_api, {"email": "sam@example.org"})
    _send(messages_api, {"email": "sam@example.org", "name": "Sam"})
    _send(messages_api, {"email": "sam@example.org", "name": "Samuel"})

    assert _collected().get().full_name == "Sam"


def test_a_concurrent_create_reads_the_winner(user, monkeypatch):
    """A create that loses the race to the unique index reads the winner."""
    winner = collect(user, "sam@example.org")
    # The lookup before the insert misses the row, as in a race.
    monkeypatch.setattr("django.db.models.QuerySet.first", lambda queryset: None)

    assert collect(user, "sam@example.org", "Sam") == winner
    assert _collected().get().full_name == "Sam"


def test_a_uid_of_a_collected_row_counts(api, user):
    """A pick of a collected row from the search counts for it."""
    row = collect(user, "sam@example.org")

    api.post(
        INTERACTIONS_URL,
        {"items": [{"uid": f"urn:uuid:{row.pk}"}]},
        format="json",
    )

    assert models.Interaction.objects.get(contact=row).count == 1


def test_the_search_suggests_collected_rows_with_a_flag(api, user):
    """The search suggests collected rows, flagged isOther."""
    row = collect(user, "sam.martin@example.org", "Sam Martin")
    bob = contact(user, full_name="Bob Martin", emails=("bob@example.org",))

    results = api.get(SEARCH_URL, {"q": "martin"}).json()["results"]

    assert [(card_id(card), vendor(card, "isOther")) for card in results] == [
        (str(bob.pk), False),
        (str(row.pk), True),
    ]


def test_the_search_ranks_collected_rows(api, user):
    """A collected row the user writes to comes first in an empty search."""
    row = collect(user, "sam@example.org")
    models.Interaction.record(user, contact=row)

    results = api.get(SEARCH_URL).json()["results"]

    assert [card_id(card) for card in results] == [str(row.pk)]


def _ranked(api):
    return [card_id(card) for card in api.get(SEARCH_URL).json()["results"]]


def _scores():
    return sorted(models.Interaction.objects.values_list("score", flat=True))


def test_a_collected_row_ranks_after_a_contact_with_the_same_score(api, user):
    """A collected row ranks after a contact with the same stored score."""
    row = collect(user, "sam@example.org", "Abel Sam")
    bob = contact(user, full_name="Bob", emails=("bob@example.org",))
    models.Interaction.record(user, contact=bob)
    models.Interaction.record(user, contact=row)

    assert _ranked(api) == [str(bob.pk), str(row.pk)]
    assert _scores() == [1.0, 1.0]


def test_a_collected_row_with_more_than_twice_the_score_ranks_first(api, user):
    """A collected row with more than twice the score ranks first."""
    row = collect(user, "sam@example.org")
    bob = contact(user, full_name="Bob", emails=("bob@example.org",))
    models.Interaction.record(user, contact=row, weight=2.5)
    models.Interaction.record(user, contact=bob)

    assert _ranked(api) == [str(row.pk), str(bob.pk)]


def test_a_promoted_row_ranks_with_its_full_score(api, user):
    """Once promoted, the row ranks with its full score."""
    row = collect(user, "sam@example.org", "Zed Sam")
    bob = contact(user, full_name="Bob", emails=("bob@example.org",))
    models.Interaction.record(user, contact=row, weight=1.5)
    models.Interaction.record(user, contact=bob)
    assert _ranked(api) == [str(bob.pk), str(row.pk)]

    models.Contact.all_objects.filter(pk=row.pk).update(collected=False)

    assert _ranked(api) == [str(row.pk), str(bob.pk)]
    assert _scores() == [1.0, 1.5]


@pytest.mark.parametrize(
    ("weight", "first"), [(1.0, "row"), (0.5, "bob"), (0.0, "bob")]
)
def test_the_rank_weight_follows_the_setting(api, user, settings, weight, first):
    """OTHER_CONTACTS_RANK_WEIGHT sets how much a collected row's rank counts."""
    settings.OTHER_CONTACTS_RANK_WEIGHT = weight
    row = collect(user, "sam@example.org", "Abel Sam")
    bob = contact(user, full_name="Bob", emails=("bob@example.org",))
    models.Interaction.record(user, contact=row, weight=1.5)
    models.Interaction.record(user, contact=bob)

    ids = {"row": str(row.pk), "bob": str(bob.pk)}
    assert _ranked(api)[0] == ids[first]
    assert _scores() == [1.0, 1.5]


def test_the_search_leaves_other_users_rows_out(api, user):
    """Another user's collected rows are not suggested."""
    collect(factories.UserFactory(organization=user.organization), "sam@example.org")

    assert api.get(SEARCH_URL, {"q": "sam"}).json()["results"] == []


def test_add_as_contact_promotes_the_collected_row(api, user):
    """ "Add as contact" moves the collected row into the address book."""
    row = collect(user, "sam@example.org", "Sam")
    models.Interaction.record(user, contact=row, weight=1.0)

    response = api.post(
        CONTACTS_URL, {"email": "sam@example.org", "name": "Sam Martin"}, format="json"
    )

    assert response.status_code == 201
    assert card_id(response.json()) == str(row.pk)
    assert vendor(response.json(), "isOther") is False
    row.refresh_from_db()
    assert (row.collected, row.full_name) == (False, "Sam Martin")
    assert models.Interaction.objects.get(contact=row).count == 2


def test_add_as_contact_keeps_the_collected_name(api, user):
    """Without a name, the promoted row keeps the name it had."""
    row = collect(user, "sam@example.org", "Sam")

    api.post(CONTACTS_URL, {"email": "sam@example.org"}, format="json")

    row.refresh_from_db()
    assert (row.collected, row.full_name) == (False, "Sam")


def test_group_members_leave_collected_rows_out(api, user):
    """The group members endpoint does not list collected rows."""
    row = collect(user, "sam@example.org")
    team = group(user, name="Team")
    models.ContactGroupMembership.objects.create(group=team, contact=row)

    data = api.get(f"/external_api/v1.0/groups/{team.pk}/members/").json()

    assert data["results"] == []
