/**
 * Small display helpers shared across the contacts components.
 */

import type { TFunction } from "i18next";

/** Whether a contact stands for an organization, not a person. */
export const isOrganization = (contact: { kind?: string | null }) => contact.kind === "org";

/**
 * Localized honorific ("Mr" / "M." / "Dhr.") for the form of address of a
 * person. An organization has none.
 */
export const honorificOf = (
  t: TFunction,
  contact: { kind?: string | null; form_of_address?: string | null },
) => {
  if (isOrganization(contact)) return "";
  return contact.form_of_address === "mr"
    ? t("contacts.form.honorifics.mr")
    : contact.form_of_address === "ms"
      ? t("contacts.form.honorifics.ms")
      : "";
};

/**
 * Whether a contact may join a group: a shared group only takes contacts
 * the whole organization sees (the API refuses the others).
 */
export const canJoinGroup = (
  contact: { is_org_contact?: boolean; overlay_of?: string | null },
  group: { is_org_group?: boolean },
) => !group.is_org_group || !!contact.is_org_contact || !!contact.overlay_of;

type NameParts = {
  honorific_prefix?: string;
  given_name?: string;
  middle_name?: string;
  family_name?: string;
  honorific_suffix?: string;
};

/** Join name parts with single spaces, skipping the empty ones. */
export const composeName = (...parts: (string | undefined)[]) =>
  parts
    .map((part) => (part ?? "").trim())
    .filter(Boolean)
    .join(" ");

/** The name the parts spell out, as the server fills a blank full name. */
export const composedNameOf = (contact: NameParts) =>
  composeName(
    contact.given_name,
    contact.middle_name,
    contact.family_name,
    contact.honorific_suffix,
  );

/** The honorific prefix and the composed name. The form of address is not included. */
export const structuredNameOf = (contact: NameParts) =>
  composeName(contact.honorific_prefix, composedNameOf(contact));

/**
 * What the list files a contact under: its family name, else its name. An
 * organization goes under its name: its name parts are its contact person.
 */
export const sortNameOf = (contact: {
  kind?: string | null;
  family_name?: string;
  display_name: string;
}) => (!isOrganization(contact) && contact.family_name?.trim()) || contact.display_name;

/**
 * Split a displayed name around its family name, to emphasize the part
 * the list is sorted on. Null when the family name is not in it.
 */
export const splitAroundFamilyName = (displayName: string, familyName?: string) => {
  const family = familyName?.trim();
  const index = family ? displayName.lastIndexOf(family) : -1;
  if (!family || index < 0) return null;
  return [displayName.slice(0, index), family, displayName.slice(index + family.length)] as const;
};

const fold = (text: string) =>
  text
    .normalize("NFD")
    .replace(/\p{Diacritic}/gu, "")
    .toLowerCase();

const PHONE_QUERY = /^\+?[\d\s().\-/]*\d[\d\s().\-/]*$/;

/**
 * Local search over loaded contacts: every word in the name or emails, or
 * for a phone-like query, its digits in a phone number. Phone numbers are
 * compared as typed, with the query's trunk "0" optional so "06 45" finds
 * "+33 6 45..."; the server search also reads international forms.
 */
export const contactMatches = (
  contact: { display_name: string; emails?: { value: string }[]; phones?: { value: string }[] },
  query: string,
) => {
  if (PHONE_QUERY.test(query.trim())) {
    const digits = query.replace(/\D/g, "");
    const national = digits.replace(/^0/, "");
    return (contact.phones ?? []).some((phone) => {
      const phoneDigits = phone.value.replace(/\D/g, "");
      return phoneDigits.includes(digits) || (!!national && phoneDigits.includes(national));
    });
  }
  const haystack = fold(
    [contact.display_name, ...(contact.emails ?? []).map((e) => e.value)].join(" "),
  );
  return fold(query)
    .split(/\s+/)
    .every((word) => haystack.includes(word));
};

/** Initial letter a contact is filed under, accents folded ("É" → "E"). */
export const sectionLetterOf = (name: string) => {
  const first = name
    .trim()
    .charAt(0)
    .normalize("NFD")
    .replace(/\p{Diacritic}/gu, "")
    .toUpperCase();
  return /\p{Lu}/u.test(first) ? first : "#";
};

/** href for a website field: scheme-less values ("example.com") would render
 *  as relative links, so they get an https:// prefix. */
export const websiteHref = (value: string) =>
  /^[a-z][a-z0-9+.-]*:/i.test(value) ? value : `https://${value}`;
