"""CSV import/export for contacts.

Reference CSV model (header required, comma or semicolon separated,
UTF-8 with optional BOM)::

    kind,form_of_address,honorific_prefix,first_name,middle_name,last_name,
    honorific_suffix,full_name,nickname,organization,department,job_title,
    email_1,email_1_type,phone_1,phone_1_type,address_1,address_1_type,
    website_1,website_1_type,notes,labels

- ``kind``: ``individual`` or ``org``; empty when not stated.
- ``form_of_address``: ``mr`` (Mr) or ``ms`` (Ms). An honorific
  is read too: ``M.``, ``Mme``, ``Mr``, ``Mrs``... (``Mlle`` is read as
  ``Mme``). A ``civilite`` column is read as this column. Anything else is
  treated as not stated.
- ``full_name``: the name as displayed; when empty, the name parts
  joined. A row needs a name in one of these columns.
- ``email_N``, ``phone_N``, ``address_N``, ``website_N``: as many as the
  export needs, each with an optional ``_type`` column (``work``,
  ``home``, ``cell``, ``other``..., French words accepted). Without one,
  emails, phones and addresses are ``work``.
- ``labels``: label names separated by ``;`` inside the cell. In a file
  separated by ``;``, a cell without ``;`` is split on ``,``.

Unknown columns are ignored, and the import result names those with data.
A file with no known column is refused. Common alternative headers are mapped:
French ones (``prenom``, ``nom``, ``courriel``, ``telephone``,
``organisme``, ``service``, ``poste``...), plain ``email`` / ``phone`` /
``phone2`` columns, and Google Contacts and Outlook exports. The import
decodes a file as UTF-8, then as Windows-1252, then as Latin-1.
"""

import csv
import io
import logging
import re
import unicodedata

from core.models import (
    FORM_OF_ADDRESS_ALIASES,
    NAME_PARTS,
    ContactKind,
    FormOfAddress,
    compose_name,
)
from core.utils import decode_text

logger = logging.getLogger(__name__)

# Characters that make spreadsheet apps read a cell as a formula (CSV
# injection). Phone numbers such as "+33 6 39 98 56 78" are left alone.
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_PHONE_LIKE = re.compile(r"^\+?[\d\s().-]+$")

# CSV kind of a typed column -> Contact field.
TYPED_KINDS = {
    "email": "emails",
    "phone": "phones",
    "address": "addresses",
    "website": "urls",
}
_DEFAULT_TYPES = {"email": "work", "phone": "work", "address": "work", "website": ""}

_LEADING_COLUMNS = [
    "kind",
    "form_of_address",
    "honorific_prefix",
    "first_name",
    "middle_name",
    "last_name",
    "honorific_suffix",
    "full_name",
    "nickname",
    "organization",
    "department",
    "job_title",
]
_TRAILING_COLUMNS = ["notes", "labels"]


def csv_columns(counts=None):
    """The export header, with ``counts[kind]`` entries per typed kind."""
    columns = list(_LEADING_COLUMNS)
    for kind in TYPED_KINDS:
        for index in range(1, (counts or {}).get(kind, 1) + 1):
            columns += [f"{kind}_{index}", f"{kind}_{index}_type"]
    return columns + _TRAILING_COLUMNS


# Accepted header aliases (normalized by _normalize_header) -> column.
HEADER_ALIASES = {
    "kind": "kind",
    "form_of_address": "form_of_address",
    "civilite": "form_of_address",
    "honorific_prefix": "honorific_prefix",
    "name_prefix": "honorific_prefix",  # Google
    "prefix": "honorific_prefix",
    "prefixe": "honorific_prefix",
    "first_name": "first_name",
    "firstname": "first_name",
    "prenom": "first_name",
    "given_name": "first_name",
    "middle_name": "middle_name",
    "additional_name": "middle_name",
    "autres_prenoms": "middle_name",
    "last_name": "last_name",
    "lastname": "last_name",
    "nom": "last_name",
    "family_name": "last_name",
    "honorific_suffix": "honorific_suffix",
    "name_suffix": "honorific_suffix",  # Google
    "suffix": "honorific_suffix",
    "suffixe": "honorific_suffix",
    "full_name": "full_name",
    "display_name": "full_name",
    "name": "full_name",
    "nom_complet": "full_name",
    "nickname": "nickname",
    "surnom": "nickname",
    "organization": "organization",
    "organisation": "organization",
    "organisme": "organization",
    "company": "organization",
    "collectivite": "organization",
    "organization_name": "organization",
    "organization_1_-_name": "organization",
    "department": "department",
    "direction": "department",
    "service": "department",
    "organization_department": "department",
    "organization_1_-_department": "department",
    "job_title": "job_title",
    "poste": "job_title",
    "title": "job_title",
    "fonction": "job_title",
    "organization_title": "job_title",
    "organization_1_-_title": "job_title",
    "notes": "notes",
    "note": "notes",
    "commentaire": "notes",
    "commentaires": "notes",
    "remarques": "notes",
    "labels": "labels",
    "libelles": "labels",
    "tags": "labels",
    "statut": "labels",
    "status": "labels",
    "categories": "labels",
    "group_membership": "labels",
}

# Typed columns whose header fixes the type: kind, type, and the slot
# number when the header names one.
_FIXED_TYPED_HEADERS = {
    # Plain columns.
    "phone2": ("phone", "cell", 2),
    "telephone2": ("phone", "cell", 2),
    "tel2": ("phone", "cell", 2),
    "mobile": ("phone", "cell", None),
    "portable": ("phone", "cell", None),
    "telephone_mobile": ("phone", "cell", None),
    # Outlook.
    "business_phone": ("phone", "work", None),
    "business_phone_2": ("phone", "work", None),
    "company_main_phone": ("phone", "work", None),
    "home_phone": ("phone", "home", None),
    "home_phone_2": ("phone", "home", None),
    "mobile_phone": ("phone", "cell", None),
    "other_phone": ("phone", "other", None),
    "primary_phone": ("phone", "other", None),
    "business_fax": ("phone", "fax", None),
    "home_fax": ("phone", "fax", None),
    "other_fax": ("phone", "fax", None),
    "web_page": ("website", "", None),
    "personal_web_page": ("website", "home", None),
}

_KIND_ALIASES = {
    "email": "email",
    "e-mail": "email",
    "mail": "email",
    "courriel": "email",
    "adresse_mail": "email",
    "adresse_email": "email",
    "adresse_e-mail": "email",
    "adresse_electronique": "email",
    "phone": "phone",
    "telephone": "phone",
    "tel": "phone",
    "address": "address",
    "adresse": "address",
    "adresse_postale": "address",
    "website": "website",
    "site_web": "website",
    "url": "website",
}

# Parts of a structured address, as Google and Outlook split them, in the
# order they are written back as text.
_ADDRESS_PARTS = {
    "po_box": "po_box",
    "extended_address": "extended",
    "street": "street",
    "street_2": "street_2",
    "street_3": "street_3",
    "postal_code": "postal_code",
    "city": "city",
    "region": "region",
    "state": "region",
    "country": "country",
    "country/region": "country",
}

# ours: email_1, email_1_type, phone2; Google: e-mail_1_-_value,
# e-mail_1_-_label, address_1_-_city; Outlook: e-mail_2_address.
_TYPED_HEADER_RE = re.compile(
    r"^(?P<kind>[a-z_-]+?)_?(?P<index>\d+)?(?:_-)?"
    r"(?:_(?P<part>value|type|label|formatted|address|"
    + "|".join(re.escape(part) for part in _ADDRESS_PARTS)
    + r"))?$"
)
# Outlook: business_street, home_postal_code, other_country/region...
_OUTLOOK_ADDRESS_RE = re.compile(
    r"^(?P<prefix>business|home|other)_(?P<part>"
    + "|".join(re.escape(part) for part in _ADDRESS_PARTS)
    + r")$"
)
_OUTLOOK_ADDRESS_TYPES = {"business": "work", "home": "home", "other": "other"}

_TYPE_ALIASES = {
    "work": "work",
    "travail": "work",
    "pro": "work",
    "professionnel": "work",
    "professionnelle": "work",
    "business": "work",
    "bureau": "work",
    "home": "home",
    "domicile": "home",
    "perso": "home",
    "personnel": "home",
    "personnelle": "home",
    "personal": "home",
    "cell": "cell",
    "mobile": "cell",
    "portable": "cell",
    "other": "other",
    "autre": "other",
    "fax": "fax",
    "home_fax": "fax",
    "work_fax": "fax",
}
_TYPE_RE = re.compile(r"^[a-z0-9-]{1,32}$")

_FORM_OF_ADDRESS_VALUES = {
    **FORM_OF_ADDRESS_ALIASES,
    **{value: value for value in FormOfAddress.values if value},
}
_KIND_VALUES = frozenset(ContactKind.values)


def _normalize_header(value):
    """Lowercase a header cell and strip accents/spaces."""
    value = (value or "").strip().lower().replace(" ", "_")
    value = unicodedata.normalize("NFD", value)
    return "".join(c for c in value if not unicodedata.combining(c))


def _typed_column(header, position):
    """``(kind, slot, part, fixed_type)`` for a typed column, or None.

    *slot* orders and groups the columns of one entry: numbered columns
    share ``(0, number)``, others each get their own, after them.
    """
    if header in _FIXED_TYPED_HEADERS:
        kind, fixed_type, index = _FIXED_TYPED_HEADERS[header]
        slot = (0, index) if index else (1, position)
        return kind, slot, "value", fixed_type
    if match := _OUTLOOK_ADDRESS_RE.match(header):
        prefix = match.group("prefix")
        part = _ADDRESS_PARTS[match.group("part")]
        return "address", (2, prefix), part, _OUTLOOK_ADDRESS_TYPES[prefix]
    match = _TYPED_HEADER_RE.match(header)
    if not match or match.group("kind") not in _KIND_ALIASES:
        return None
    kind = _KIND_ALIASES[match.group("kind")]
    part = match.group("part") or "value"
    if part in ("label", "type"):
        part = "type"
    elif part in _ADDRESS_PARTS:
        if kind != "address":
            return None
        part = _ADDRESS_PARTS[part]
    else:
        part = "value"
    index = int(match.group("index") or 1)
    return kind, (0, index), part, None


def _resolve_header(cells):
    """Map each header cell to what it holds (see _read_row), or None."""
    normalized = [_normalize_header(cell) for cell in cells]
    columns = []
    for position, header in enumerate(normalized):
        if header in HEADER_ALIASES:
            columns.append(("field", HEADER_ALIASES[header]))
        elif typed := _typed_column(header, position):
            columns.append(("typed", *typed))
        else:
            columns.append(None)
    # Outlook's "Title" is the honorific prefix (Mr., Dr.) next to "Job Title".
    if "job_title" in normalized:
        columns = [
            ("field", "honorific_prefix") if header == "title" else column
            for header, column in zip(normalized, columns, strict=True)
        ]
    return columns


class NoKnownColumnError(ValueError):
    """The header of a CSV file has no column that the import reads."""


def parse_csv(data):
    """Parse CSV bytes/str into Contact field dicts.

    Returns ``(cards, errors)``; each card holds the same Contact fields and
    ``label_names`` as a ``vcf_service.parse_vcf`` card, without ``photo``
    or ``vcard_extra``. A card also holds ``line``: the line of the file
    where its row starts, counted from 1, header included. Raises
    ``NoKnownColumnError`` as ``parse_csv_file``.
    """
    cards, _ignored, errors = parse_csv_file(data)
    return cards, errors


def parse_csv_file(data):
    """Parse CSV bytes/str into ``(cards, ignored_columns, errors)``.

    *cards* and *errors* as ``parse_csv``. *ignored_columns* are the header
    names of the columns that the parser does not read and that have a
    value in at least one row: the data that the import loses.

    Raises ``NoKnownColumnError`` when no header cell is known. The parser
    refuses such a file, so that it does not import wrong data.
    """
    data = decode_text(data)

    try:
        dialect = csv.Sniffer().sniff(data[:2048], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel

    rows, lines, errors = _read_rows(data, dialect)
    if not rows:
        return [], [], errors

    columns = _resolve_header(rows[0])
    if not any(columns):
        raise NoKnownColumnError

    label_separator = "," if dialect.delimiter == ";" else ";"
    cards = []
    failures = 0
    for row, line in zip(rows[1:], lines[1:], strict=True):
        if not any(cell.strip() for cell in row):
            continue
        try:
            card = _to_fields(*_read_row(columns, row), label_separator)
            cards.append({**card, "line": line})
        except Exception:  # pylint: disable=broad-exception-caught
            # One traceback is sufficient. A file can contain many bad rows.
            if not failures:
                logger.exception("Failed to parse a CSV row")
            failures += 1
    if failures > 1:
        logger.error("Failed to parse %d CSV rows", failures)
    return cards, _ignored_columns(rows, columns), errors + failures


def _ignored_columns(rows, columns):
    """The header names of the unread columns that have a value in a row."""
    header = rows[0]
    unread = [
        position
        for position, column in enumerate(columns)
        if column is None and header[position].strip()
    ]
    return [
        header[position].strip()
        for position in unread
        if any(position < len(row) and row[position].strip() for row in rows[1:])
    ]


def _read_rows(data, dialect):
    """Read every row, skipping the ones the csv module rejects.

    Returns ``(rows, lines, errors)``. *lines* holds the line of the file
    where each row starts. A row can span lines: a quoted cell can contain
    line breaks. A malformed row (e.g. a field over the csv module's size
    limit) counts as one error instead of aborting the file.
    """
    reader = csv.reader(io.StringIO(data), dialect)
    rows, lines = [], []
    errors = 0
    first_error = None
    while True:
        line = reader.line_num + 1
        try:
            row = next(reader)
        except StopIteration:
            break
        except csv.Error as error:
            first_error = first_error or error
            errors += 1
            continue
        rows.append(row)
        lines.append(line)
    if errors:
        # Write one record for the file. A small binary file can contain
        # thousands of unreadable rows.
        logger.warning(
            "Skipped %d unreadable CSV rows, the first one: %s", errors, first_error
        )
    return rows, lines, errors


def _read_row(columns, row):
    """Split one row into ``(values, entries)``.

    *values* maps plain columns to their cell; *entries* maps each typed
    slot to ``{"kind", "type", "value", <address parts>}``.
    """
    values, entries = {}, {}
    for column, raw in zip(columns, row, strict=False):
        cell = _unescape_cell(raw.strip())
        if column is None or not cell:
            continue
        if column[0] == "field":
            values.setdefault(column[1], cell)
            continue
        kind, slot, part, fixed_type = column[1:]
        entry = entries.setdefault((kind, slot), {"kind": kind})
        if fixed_type is not None:
            entry.setdefault("type", fixed_type)
        if part == "type":
            entry["type"] = _normalize_type(cell, kind)
        else:
            entry.setdefault(part, cell)
    return values, entries


def _normalize_type(cell, kind):
    """A type cell as a stored type: known words mapped, else kept if safe."""
    value = cell.strip().lstrip("*").strip().lower().replace(" ", "_")
    value = _TYPE_ALIASES.get(value, value)
    return value if _TYPE_RE.match(value) else _DEFAULT_TYPES[kind]


def _address_text(entry):
    """An address entry as text: its formatted value, else its parts."""
    if entry.get("value"):
        return entry["value"]
    city = " ".join(
        part for part in (entry.get("postal_code"), entry.get("city")) if part
    )
    lines = (
        entry.get("po_box"),
        entry.get("extended"),
        entry.get("street"),
        entry.get("street_2"),
        entry.get("street_3"),
        city,
        entry.get("region"),
        entry.get("country"),
    )
    return "\n".join(line for line in lines if line)


def _typed_lists(entries):
    """The emails/phones/addresses/urls lists of one row, in slot order.

    Google puts the values of one label in one cell, separated by " ::: "
    ("a@x.org ::: b@y.org"). Each value becomes an entry with the type of
    the cell. The spaces are part of the separator: a URL can contain
    ":::". An address is one value: it can contain any text.
    """
    lists = {field: [] for field in TYPED_KINDS.values()}
    for (kind, _slot), entry in sorted(entries.items(), key=lambda item: item[0][1]):
        if kind == "address":
            values = [_address_text(entry)]
        else:
            values = [part.strip() for part in entry.get("value", "").split(" ::: ")]
        entry_type = entry.get("type", _DEFAULT_TYPES[kind])
        lists[TYPED_KINDS[kind]] += [
            {"type": entry_type, "value": value} for value in values if value
        ]
    return lists


def _label_names(cell, separator):
    """Label names of a cell, Google's " ::: " lists too.

    Google marks its system groups with "* " ("* myContacts ::: * starred");
    the mark is dropped, the import decides what they stand for (see
    ``core.tasks.GOOGLE_SYSTEM_LABELS``).
    """
    if ":::" in cell:
        parts = cell.split(":::")
    elif ";" in cell:
        # A spreadsheet app can save the file with another separator: the
        # ";" of the cell stays the separator of its labels.
        parts = cell.split(";")
    else:
        parts = cell.split(separator)
    names = (part.strip().removeprefix("*").strip() for part in parts)
    return [name for name in names if name]


def _to_fields(values, entries, label_separator):
    """Convert one row into Contact constructor kwargs."""
    kind = (values.get("kind") or "").strip().lower()
    names = {
        "given_name": values.get("first_name", ""),
        "middle_name": values.get("middle_name", ""),
        "family_name": values.get("last_name", ""),
        "honorific_suffix": values.get("honorific_suffix", ""),
    }
    return {
        "kind": kind if kind in _KIND_VALUES else "",
        "form_of_address": _FORM_OF_ADDRESS_VALUES.get(
            (values.get("form_of_address") or "").strip().lower(), ""
        ),
        "honorific_prefix": values.get("honorific_prefix", ""),
        **names,
        "full_name": values.get("full_name")
        or compose_name(*(names[part] for part in NAME_PARTS)),
        "nickname": values.get("nickname", ""),
        **_typed_lists(entries),
        "company": values.get("organization", ""),
        "department": values.get("department", ""),
        "job_title": values.get("job_title", ""),
        "notes": values.get("notes", ""),
        "label_names": _label_names(values.get("labels", ""), label_separator),
    }


def _safe_cell(value):
    """Neutralize a cell a spreadsheet would evaluate as a formula."""
    value = str(value or "")
    if value.startswith(_FORMULA_PREFIXES) and not _PHONE_LIKE.match(value):
        return f"'{value}"
    return value


def _unescape_cell(value):
    """Undo ``_safe_cell`` so an exported file imports back unchanged."""
    if value.startswith("'") and value[1:].startswith(_FORMULA_PREFIXES):
        return value[1:]
    return value


def _typed_entries(contact):
    """Each typed kind's ``(value, type)`` pairs for *contact* (merged)."""
    return {
        kind: [
            (entry.get("value"), entry.get("type") or "")
            for entry in contact.merged_value(field) or []
            if isinstance(entry, dict) and entry.get("value")
        ]
        for kind, field in TYPED_KINDS.items()
    }


def serialize_contacts_csv(contacts):
    """Serialize Contact rows to the reference CSV format.

    Every email, phone, address and website is written: the header has as
    many numbered columns as the contact with the most of each needs.
    """
    rows = [(contact, _typed_entries(contact)) for contact in contacts]
    counts = {
        kind: max([1, *(len(typed[kind]) for _contact, typed in rows)])
        for kind in TYPED_KINDS
    }
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(csv_columns(counts))
    for contact, typed in rows:
        # Read through merged_value so an overlay exports what the user
        # sees, not just the handful of fields it overrides.
        merged = contact.merged_value
        row = [
            merged("kind"),
            merged("form_of_address"),
            merged("honorific_prefix"),
            merged("given_name"),
            merged("middle_name"),
            merged("family_name"),
            merged("honorific_suffix"),
            merged("full_name"),
            merged("nickname"),
            merged("company"),
            merged("department"),
            merged("job_title"),
        ]
        for kind in TYPED_KINDS:
            pairs = typed[kind] + [("", "")] * (counts[kind] - len(typed[kind]))
            for value, type_value in pairs:
                row += [value, type_value]
        row += [
            merged("notes"),
            ";".join(label.name for label in contact.labels.all()),
        ]
        writer.writerow([_safe_cell(cell) for cell in row])
    return output.getvalue()
