"""Shared export language and text formatting."""

from django.conf import settings

from core.models import FormOfAddress

# The honorific of each form of address, by language.
_FORM_OF_ADDRESS_ABBREVIATIONS = {
    "en": {FormOfAddress.MR.value: "Mr", FormOfAddress.MS.value: "Ms"},
    "fr": {FormOfAddress.MR.value: "M.", FormOfAddress.MS.value: "Mme"},
    "nl": {FormOfAddress.MR.value: "Dhr.", FormOfAddress.MS.value: "Mevr."},
}


def export_language():
    """The language of the text that the exports write: en, fr or nl.

    It is the language of LANGUAGE_CODE, not the language of the request.
    Thus all users get the same card. An unknown language gives French.
    """
    language = settings.LANGUAGE_CODE.split("-")[0].lower()
    return language if language in _FORM_OF_ADDRESS_ABBREVIATIONS else "fr"


def form_of_address_abbreviation(form_of_address):
    """The honorific of *form_of_address* in the export language.

    An empty form of address gives an empty string.
    """
    return _FORM_OF_ADDRESS_ABBREVIATIONS[export_language()].get(form_of_address, "")
