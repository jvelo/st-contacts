/**
 * Other contacts: addresses the user interacted with in other apps, not in
 * their contacts. A row can become a contact (the create form opens with
 * its name and address, and the contact takes its score) or be deleted.
 */

import { useTranslation } from "react-i18next";
import { Button, Spinner } from "@gouvfr-lasuite/ui-components";
import { Trash, UserAdd } from "@gouvfr-lasuite/ui-components/icons";
import { ContactAvatar } from "../components/avatar/ContactAvatar";
import { useDeleteOtherContact, useOtherContacts } from "../hooks/useContactsQueries";
import { useContactsModals } from "../modals";

export const OtherContactsPage = () => {
  const { t } = useTranslation();
  const { openModal } = useContactsModals();
  const { otherContacts, count, isLoading } = useOtherContacts();
  const deleteOtherContact = useDeleteOtherContact();

  return (
    <div className="contact-list other-contacts" data-testid="other-contacts">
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
            const name = other.name || other.email;
            return (
              <div key={other.id} role="listitem" className="contact-row">
                <span className="contact-row__link">
                  <ContactAvatar name={name} />
                  <span className="contact-row__name">{name}</span>
                  {other.name && <span className="contact-row__email">{other.email}</span>}
                </span>
                <span className="contact-row__actions">
                  <Button
                    size="small"
                    color="neutral"
                    variant="tertiary"
                    aria-label={t("contacts.otherContacts.addNamed", { name })}
                    title={t("contacts.otherContacts.add")}
                    icon={<UserAdd />}
                    data-testid={`add-other-${other.id}`}
                    onClick={() =>
                      openModal({
                        kind: "contact-form",
                        contact: null,
                        promote: { id: other.id, email: other.email },
                        prefill: {
                          full_name: other.name,
                          emails: [{ type: "work", value: other.email }],
                        },
                      })
                    }
                  />
                  <Button
                    size="small"
                    color="error"
                    variant="tertiary"
                    aria-label={t("contacts.otherContacts.deleteNamed", { name })}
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
