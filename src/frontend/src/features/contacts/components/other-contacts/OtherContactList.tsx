/**
 * The user's other contacts: addresses they wrote to in the other apps,
 * outside the address book. A row can move into the address book through
 * the contact form, or go away.
 */

import { useTranslation } from "react-i18next";
import { Button, Spinner } from "@gouvfr-lasuite/ui-components";
import { Trash, UserAdd } from "@gouvfr-lasuite/ui-components/icons";
import { useDeleteOtherContact, useOtherContacts } from "../../hooks/useContactsQueries";
import { useContactsModals } from "../../modals";
import { ContactAvatar } from "../avatar/ContactAvatar";

export const OtherContactList = () => {
  const { t } = useTranslation();
  const { openModal } = useContactsModals();
  const { otherContacts, count, isLoading } = useOtherContacts();
  const deleteOtherContact = useDeleteOtherContact();

  return (
    <div className="contact-list" data-testid="other-contact-list">
      <header className="pane-header">
        <div className="pane-header__titles">
          <h1 className="pane-header__title">{t("contacts.nav.otherContacts")}</h1>
          <span className="pane-header__subtitle">
            {isLoading ? " " : t("contacts.list.count", { count })}
          </span>
        </div>
      </header>

      <p className="contact-list__notice">{t("contacts.otherContacts.notice")}</p>

      {isLoading ? (
        <div className="pane-empty">
          <Spinner />
        </div>
      ) : otherContacts.length === 0 ? (
        <div className="pane-empty">
          <p>{t("contacts.otherContacts.empty")}</p>
        </div>
      ) : (
        <div className="contact-list__sections" role="list">
          {otherContacts.map((other) => {
            const email = other.emails[0]?.value ?? "";
            return (
              <div key={other.id} role="listitem" className="contact-row">
                <span className="contact-row__link">
                  <ContactAvatar name={other.display_name} />
                  <span className="contact-row__name">
                    {other.full_name ? `${other.full_name} <${email}>` : email}
                  </span>
                </span>
                <span className="contact-row__actions">
                  <Button
                    size="small"
                    color="neutral"
                    variant="tertiary"
                    aria-label={t("contacts.otherContacts.addNamed", {
                      name: other.display_name,
                    })}
                    title={t("contacts.otherContacts.add")}
                    icon={<UserAdd />}
                    data-testid={`promote-${other.id}`}
                    onClick={() =>
                      openModal({
                        kind: "contact-form",
                        contact: null,
                        promoteId: other.id,
                        prefill: { full_name: other.full_name, emails: [...other.emails] },
                      })
                    }
                  />
                  <Button
                    size="small"
                    color="error"
                    variant="tertiary"
                    aria-label={t("contacts.otherContacts.deleteNamed", {
                      name: other.display_name,
                    })}
                    title={t("contacts.otherContacts.delete")}
                    icon={<Trash />}
                    data-testid={`delete-other-${other.id}`}
                    onClick={() => deleteOtherContact.mutate({ id: other.id })}
                  />
                </span>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
};
