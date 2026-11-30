"""Tests for the kind and the form of address of a vCard."""

# pylint: disable=missing-function-docstring

import pytest

from core import factories, models
from core.services.vcf_service import parse_vcf, serialize_contacts

pytestmark = pytest.mark.django_db


def round_trip(fields):
    """Store *fields* as a contact, serialize it, parse it back."""
    user = factories.UserFactory()
    contact = models.Contact.objects.create(
        owner=user, organization=user.organization, **fields
    )
    output = serialize_contacts([contact])
    (card,), errors = parse_vcf(output)
    assert errors == 0
    return card, output


def _card(*lines):
    body = "".join(f"{line}\r\n" for line in lines)
    return f"BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Brigny\r\n{body}END:VCARD\r\n"


@pytest.mark.parametrize(
    "line, kind",
    [
        ("KIND:org", "org"),
        ("KIND:Individual", "individual"),
        ("X-ABShowAs:COMPANY", "org"),
    ],
)
def test_kind_is_read_from_kind_and_apple_show_as(line, kind):
    (card,), _errors = parse_vcf(_card(line))
    assert card["kind"] == kind
    assert card["vcard_extra"] == {}


def test_an_unmodeled_kind_stays_a_raw_line():
    (card,), _errors = parse_vcf(_card("KIND:location"))
    assert card["kind"] == ""
    assert card["vcard_extra"] == {"KIND": ["KIND:location"]}


def test_an_org_card_writes_kind_and_apple_show_as():
    card, output = round_trip({"full_name": "Médiathèque de Brigny", "kind": "org"})
    assert "\r\nKIND:org\r\nX-ABShowAs:COMPANY\r\n" in output
    assert card["kind"] == "org"


def test_a_card_with_no_kind_writes_no_kind_line():
    card, output = round_trip({"full_name": "Ada"})
    assert "KIND" not in output
    assert "X-ABShowAs" not in output
    assert card["kind"] == ""


@pytest.mark.parametrize(
    "prefix, form_of_address",
    [
        ("M.", "mr"),
        ("Mme", "ms"),
        ("Mrs", "ms"),
        ("Herr", "mr"),
        ("Frau", "ms"),
        ("De heer", "mr"),
        ("Mevr.", "ms"),
        ("Señora", "ms"),
        ("Srta.", "ms"),
        ("Sig.ra", "ms"),
        ("Senhor", "mr"),
    ],
)
def test_the_honorific_of_n_gives_the_form_of_address(prefix, form_of_address):
    (card,), _errors = parse_vcf(_card(f"N:Lovelace;Ada;;{prefix};"))
    assert card["form_of_address"] == form_of_address
    assert card["honorific_prefix"] == ""


@pytest.mark.parametrize("prefix", ["Fr.", "Sr."])
def test_an_ambiguous_abbreviation_stays_a_honorific_prefix(prefix):
    """Fr. (Frau, Father) and Sr. (Señor, Sister) are not read."""
    (card,), _errors = parse_vcf(_card(f"N:Smith;Mary;;{prefix};"))
    assert card["form_of_address"] == ""
    assert card["honorific_prefix"] == prefix


def test_gramgender_does_not_give_a_form_of_address():
    (card,), _errors = parse_vcf(_card("N:Lovelace;Ada;;;", "GRAMGENDER:feminine"))
    assert card["form_of_address"] == ""
    assert card["vcard_extra"] == {"GRAMGENDER": ["GRAMGENDER:feminine"]}


@pytest.mark.parametrize(
    "form_of_address, n_line",
    [
        ("ms", "N:Lovelace;Ada;;Mme;"),
        ("mr", "N:Lovelace;Ada;;M.;"),
        ("", "N:Lovelace;Ada;;;"),
    ],
)
def test_the_form_of_address_writes_an_honorific_only(form_of_address, n_line):
    card, output = round_trip(
        {
            "full_name": "Ada",
            "given_name": "Ada",
            "family_name": "Lovelace",
            "form_of_address": form_of_address,
        }
    )
    assert f"\r\n{n_line}\r\n" in output
    assert "GRAMGENDER" not in output
    assert card["form_of_address"] == form_of_address


def test_a_stored_gramgender_line_is_written_back_as_it_is():
    contact = factories.ContactFactory(
        full_name="Ada",
        family_name="Lovelace",
        form_of_address="ms",
        vcard_extra={"GRAMGENDER": ["GRAMGENDER:neuter"]},
    )
    output = serialize_contacts([contact])
    assert "\r\nN:Lovelace;;;Mme;\r\n" in output
    assert output.count("GRAMGENDER:") == 1
    assert "\r\nGRAMGENDER:neuter\r\n" in output


def test_stored_kind_lines_are_not_written_twice():
    contact = factories.ContactFactory(
        full_name="Brigny",
        kind="org",
        vcard_extra={
            "KIND": ["KIND:org"],
            "X-ABSHOWAS": ["X-ABShowAs:COMPANY"],
        },
    )
    output = serialize_contacts([contact])
    assert output.count("KIND:") == 1
    assert output.count("X-ABShowAs:") == 1
