"""Tests for the language of the form of address in the exports."""

# pylint: disable=missing-function-docstring

from django.utils import translation

import pytest

from core import factories, models
from core.services import jscontact
from core.services.vcf_service import parse_vcf, serialize_contacts

pytestmark = pytest.mark.django_db


def _contact(form_of_address="ms"):
    user = factories.UserFactory()
    return models.Contact.objects.create(
        owner=user,
        organization=user.organization,
        form_of_address=form_of_address,
        honorific_prefix="Dr",
        given_name="Ada",
        family_name="Lovelace",
    )


def _n_line(contact):
    output = serialize_contacts([contact])
    return next(line for line in output.split("\r\n") if line.startswith("N:"))


def _titles(contact):
    components = jscontact.contact_card(contact)["name"]["components"]
    return [c["value"] for c in components if c["kind"] == "title"]


@pytest.mark.parametrize(
    "language, mr, ms",
    [
        ("fr", "M.", "Mme"),
        ("en", "Mr", "Ms"),
        ("nl", "Dhr.", "Mevr."),
        ("en-us", "Mr", "Ms"),
        ("de", "M.", "Mme"),
    ],
)
def test_the_exports_use_the_language_of_the_instance(settings, language, mr, ms):
    settings.LANGUAGE_CODE = language
    for form_of_address, honorific in (("mr", mr), ("ms", ms)):
        contact = _contact(form_of_address)
        assert _n_line(contact) == f"N:Lovelace;Ada;;{honorific},Dr;"
        assert _titles(contact) == [honorific, "Dr"]


@pytest.mark.parametrize("request_language", ["en-us", "fr-fr", "nl-nl"])
def test_the_language_of_the_request_does_not_change_the_card(
    settings, request_language
):
    settings.LANGUAGE_CODE = "en"
    contact = _contact()
    with translation.override(request_language):
        assert _n_line(contact) == "N:Lovelace;Ada;;Ms,Dr;"
        assert _titles(contact) == ["Ms", "Dr"]


@pytest.mark.parametrize("language", ["en", "fr", "nl"])
def test_an_exported_honorific_reads_back_as_the_form_of_address(settings, language):
    settings.LANGUAGE_CODE = language
    for form_of_address in ("mr", "ms"):
        output = serialize_contacts([_contact(form_of_address)])
        (card,), _errors = parse_vcf(output)
        assert card["form_of_address"] == form_of_address
        assert card["honorific_prefix"] == "Dr"


def test_a_contact_with_no_form_of_address_has_no_honorific(settings):
    settings.LANGUAGE_CODE = "en"
    contact = _contact("")
    assert _n_line(contact) == "N:Lovelace;Ada;;Dr;"
    assert _titles(contact) == ["Dr"]


def _imported(line):
    vcard = f"BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Ada\r\n{line}\r\nEND:VCARD\r\n"
    (fields,), _errors = parse_vcf(vcard)
    fields.pop("label_names", None)
    user = factories.UserFactory()
    return models.Contact.objects.create(
        owner=user, organization=user.organization, **fields
    )


@pytest.mark.parametrize(
    "line", ["N:Lovelace;Ada;;Mme;", "N:Lovelace;Ada,Augusta;;Mme,Dr;"]
)
def test_an_imported_honorific_keeps_its_spelling(settings, line):
    settings.LANGUAGE_CODE = "nl-nl"
    contact = _imported(line)
    assert f"\r\n{line}\r\n" in serialize_contacts([contact])


def test_an_edited_form_of_address_uses_the_export_language(settings):
    settings.LANGUAGE_CODE = "nl-nl"
    contact = _imported("N:Lovelace;Ada;;Mme;")
    contact.form_of_address = "mr"
    contact.save()
    assert _n_line(contact) == "N:Lovelace;Ada;;Dhr.;"


def test_an_imported_spelling_equal_to_the_generated_one_is_not_kept(settings):
    settings.LANGUAGE_CODE = "fr-fr"
    contact = _imported("N:Lovelace;Ada;;Mme;")
    settings.LANGUAGE_CODE = "en-us"
    assert _n_line(contact) == "N:Lovelace;Ada;;Ms;"
