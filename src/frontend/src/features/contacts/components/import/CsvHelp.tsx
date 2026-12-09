/**
 * Collapsed help on CSV import: a template to download and the column
 * names that the import reads.
 */

import { useTranslation } from "react-i18next";
import { Button } from "@gouvfr-lasuite/ui-components";
import { Download } from "@gouvfr-lasuite/ui-components/icons";
import { Disclosure } from "./Disclosure";
import { buildCsv, downloadCsv, type CsvSeparator } from "./csvTemplate";

const TEMPLATE_COLUMNS = [
  "formOfAddress",
  "firstName",
  "lastName",
  "organization",
  "department",
  "jobTitle",
  "email",
  "email2",
  "phone",
  "address",
  "website",
  "notes",
  "labels",
];
const TEMPLATE_ROWS = ["first", "second"];
const KNOWN_RULES = ["numbered", "labels", "others"];

export const CsvHelp = () => {
  const { t } = useTranslation();
  const key = (name: string) => `contacts.import.csvHelp.${name}`;

  const downloadTemplate = () => {
    const separator = t(key("template.separator")) as CsvSeparator;
    const rows = [
      TEMPLATE_COLUMNS.map((column) => t(key(`template.columns.${column}`))),
      ...TEMPLATE_ROWS.map((row) =>
        TEMPLATE_COLUMNS.map((column) => t(key(`template.rows.${row}.${column}`))),
      ),
    ];
    downloadCsv(buildCsv(rows, separator), t(key("template.filename")));
  };

  return (
    <Disclosure title={t(key("title"))}>
      <div className="import-modal__help-body">
        <section>
          <h3>{t(key("exportTitle"))}</h3>
          <p>{t(key("exportText"))}</p>
        </section>

        <section>
          <h3>{t(key("sheetTitle"))}</h3>
          <p>{t(key("sheetText"))}</p>
          <div>
            <Button
              color="neutral"
              variant="secondary"
              size="small"
              icon={<Download />}
              onClick={downloadTemplate}
            >
              {t(key("downloadTemplate"))}
            </Button>
          </div>
          <ul>
            <li>{t(key("removeExamples"))}</li>
            <li>{t(key("nameRequired"))}</li>
          </ul>
        </section>

        <section>
          <Disclosure title={t(key("knownTitle"))}>
            <div className="import-modal__known-body">
              <p>{t(key("knownText"))}</p>
              <p className="import-modal__known">
                {t(key("known"))
                  .split(", ")
                  .map((column) => (
                    <code key={column}>{column}</code>
                  ))}
              </p>
              <ul>
                {KNOWN_RULES.map((rule) => (
                  <li key={rule}>{t(key(`rules.${rule}`))}</li>
                ))}
              </ul>
            </div>
          </Disclosure>
        </section>
      </div>
    </Disclosure>
  );
};
