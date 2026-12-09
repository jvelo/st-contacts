/**
 * The result of a finished import: a headline, then the columns not read,
 * the entries not imported and the contacts already present.
 */

import { useTranslation } from "react-i18next";
import { Alert, VariantType } from "@gouvfr-lasuite/ui-components";
import type {
  ImportErrorDetail,
  ImportResult as ImportSummary,
  ScopeEnum,
} from "@/features/api/gen/models";

interface ImportResultProps {
  summary: ImportSummary;
  scope: ScopeEnum;
}

export const ImportResult = ({ summary, scope }: ImportResultProps) => {
  const { t } = useTranslation();
  const ignoredColumns = summary.ignored_columns ?? [];
  const skippedNames = summary.skipped_names ?? [];
  const hasProblems = summary.errors > 0 || ignoredColumns.length > 0;

  let alertType = VariantType.SUCCESS;
  if (hasProblems) alertType = VariantType.WARNING;
  else if (summary.imported === 0) alertType = VariantType.INFO;

  const headline =
    summary.imported > 0
      ? t(
          scope === "organization"
            ? "contacts.import.addedOrganization"
            : "contacts.import.addedPersonal",
          { count: summary.imported },
        )
      : t("contacts.import.noneAdded");

  return (
    <div className="import-modal__result">
      <Alert type={alertType} data-testid="import-result">
        {headline}
        {summary.groups > 0 && ` ${t("contacts.import.groupsAdded", { count: summary.groups })}`}
      </Alert>

      {ignoredColumns.length > 0 && (
        <section className="import-modal__section" data-testid="import-ignored-columns">
          <h3>{t("contacts.import.ignoredColumnsTitle")}</h3>
          <p>{t("contacts.import.ignoredColumns")}</p>
          <p className="import-modal__known">
            {ignoredColumns.map((column, index) => (
              <code key={`${column}-${index}`}>{column}</code>
            ))}
          </p>
          {summary.ignored_column_count > ignoredColumns.length && (
            <p className="import-modal__hint">
              {t("contacts.import.ignoredColumnsNotListed", {
                count: summary.ignored_column_count - ignoredColumns.length,
              })}
            </p>
          )}
        </section>
      )}

      {summary.errors > 0 && (
        <details className="import-modal__section" data-testid="import-error-details" open>
          <summary>{t("contacts.import.notImported", { count: summary.errors })}</summary>
          <ul>
            {summary.error_details.map((detail, index) => (
              <ErrorLine key={`${detail.entry}-${index}`} detail={detail} />
            ))}
          </ul>
          {summary.errors > summary.error_details.length && (
            <p className="import-modal__hint">
              {t("contacts.import.notImportedNotListed", {
                count: summary.errors - summary.error_details.length,
              })}
            </p>
          )}
        </details>
      )}

      {summary.skipped > 0 && (
        <details className="import-modal__section" data-testid="import-skipped">
          <summary>{t("contacts.import.alreadyPresent", { count: summary.skipped })}</summary>
          <ul>
            {skippedNames.map((name, index) => (
              <li key={`${name}-${index}`}>{name}</li>
            ))}
          </ul>
          {summary.skipped > skippedNames.length && (
            <p className="import-modal__hint">
              {t("contacts.import.alreadyPresentNotListed", {
                count: summary.skipped - skippedNames.length,
              })}
            </p>
          )}
        </details>
      )}
    </div>
  );
};

/** One entry that the import refused: where it is, its name, why. */
const ErrorLine = ({ detail }: { detail: ImportErrorDetail }) => {
  const { t } = useTranslation();
  const reason = t(`contacts.import.reasons.${detail.reason}`, {
    value: detail.value ?? "",
  });
  if (detail.entry === null) {
    return <li>{reason}</li>;
  }
  const where =
    detail.line != null
      ? t("contacts.import.line", { line: detail.line })
      : t("contacts.import.card", { entry: detail.entry });
  return (
    <li>
      <strong>{where}</strong>
      {detail.name && detail.reason !== "no_name" && <span>{detail.name}</span>}
      <span className="import-modal__reason">{reason}</span>
    </li>
  );
};
