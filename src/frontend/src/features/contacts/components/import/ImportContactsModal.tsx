/**
 * Upload a vCard (.vcf) or CSV file; the backend imports it asynchronously
 * and a summary shows when the task finishes.
 *
 * The window has three steps: choose a file, import, read the result.
 */

import { useState } from "react";
import type { TFunction } from "i18next";
import { useTranslation } from "react-i18next";
import {
  Alert,
  Button,
  Loader,
  Modal,
  ModalSize,
  Radio,
  RadioGroup,
  VariantType,
} from "@gouvfr-lasuite/ui-components";
import { APIError, errorToString } from "@/features/api/APIError";
import type { ScopeEnum } from "@/features/api/gen/models";
import { useAuth } from "@/features/auth/Auth";
import { useConfig } from "@/features/config/ConfigProvider";
import { useImportContacts } from "../../hooks/useContactsQueries";
import { CsvHelp } from "./CsvHelp";
import { FileDropZone } from "./FileDropZone";
import { ImportResult } from "./ImportResult";

const UPLOAD_ERROR_CODES = ["empty_file", "not_text", "no_vcard", "file_too_large"];

/** The message for a refused upload, in the language of the user when the code is known. */
const uploadErrorMessage = (error: Error, t: TFunction, maxSize: string): string => {
  const code: unknown = error instanceof APIError ? error.data?.errors?.[0]?.code : undefined;
  if (typeof code === "string" && UPLOAD_ERROR_CODES.includes(code)) {
    return t(`contacts.import.uploadErrors.${code}`, { size: maxSize });
  }
  return errorToString(error);
};

interface ImportContactsModalProps {
  isOpen: boolean;
  onClose: () => void;
}

export const ImportContactsModal = ({ isOpen, onClose }: ImportContactsModalProps) => {
  const { t, i18n } = useTranslation();
  const { config } = useConfig();
  const maxSize = new Intl.NumberFormat(i18n.language, {
    style: "unit",
    unit: "megabyte",
    maximumFractionDigits: 1,
  }).format(config.IMPORT_MAX_FILE_SIZE / 2 ** 20);
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [scope, setScope] = useState<ScopeEnum>("personal");
  const { user } = useAuth();
  const importContacts = useImportContacts();

  const result = importContacts.data;

  const chooseFile = (file: File | null) => {
    setSelectedFile(file);
    importContacts.reset();
  };

  const handleImport = () => {
    if (!selectedFile) return;
    importContacts.mutate({ file: selectedFile, scope });
  };

  const handleClose = () => {
    chooseFile(null);
    setScope("personal");
    onClose();
  };

  // A failed import has a result too, but its counts mean nothing.
  const summary = result?.status === "SUCCESS" ? result.result : undefined;
  const failureReason = result?.result?.error_details?.[0]?.reason;
  // The same file fails again for this reason: the user must fix it first.
  const mustChooseAnotherFile = failureReason === "no_known_column";

  const rightActions = summary ? (
    <>
      <Button color="neutral" variant="secondary" onClick={() => chooseFile(null)}>
        {t("contacts.import.importAnother")}
      </Button>
      <Button color="brand" onClick={handleClose}>
        {t("contacts.import.close")}
      </Button>
    </>
  ) : (
    <>
      <Button color="neutral" variant="secondary" onClick={handleClose}>
        {t("common.cancel")}
      </Button>
      <Button
        color="brand"
        onClick={handleImport}
        disabled={!selectedFile || importContacts.isPending || mustChooseAnotherFile}
        data-testid="import-confirm"
      >
        {t("contacts.import.import")}
      </Button>
    </>
  );

  return (
    <Modal
      isOpen={isOpen}
      onClose={handleClose}
      size={ModalSize.MEDIUM}
      title={t("contacts.import.title")}
      rightActions={rightActions}
    >
      <div className="import-modal">
        {importContacts.isPending && selectedFile ? (
          <div className="import-modal__progress" data-testid="import-progress">
            <Loader />
            <p>{t("contacts.import.inProgress", { file: selectedFile.name })}</p>
          </div>
        ) : summary ? (
          <ImportResult summary={summary} scope={scope} />
        ) : (
          <>
            <p>{t("contacts.import.description")}</p>
            <FileDropZone file={selectedFile} maxSize={maxSize} onChoose={chooseFile} />

            {importContacts.error && (
              <Alert type={VariantType.ERROR}>
                {uploadErrorMessage(importContacts.error, t, maxSize)}
              </Alert>
            )}
            {result?.status === "FAILURE" && (
              <Alert type={VariantType.ERROR} data-testid="import-failure">
                {failureReason === "no_known_column"
                  ? t("contacts.import.noKnownColumn")
                  : t("contacts.import.error")}
              </Alert>
            )}

            {user?.is_admin && (
              <RadioGroup className="import-modal__scope">
                <span className="import-modal__label">{t("contacts.import.where")}</span>
                <Radio
                  name="import-scope"
                  label={t("contacts.import.intoPersonal")}
                  checked={scope === "personal"}
                  onChange={() => setScope("personal")}
                />
                <Radio
                  name="import-scope"
                  label={t("contacts.import.intoOrganization")}
                  text={t("contacts.import.intoOrganizationHint")}
                  checked={scope === "organization"}
                  data-testid="import-into-organization"
                  onChange={() => setScope("organization")}
                />
              </RadioGroup>
            )}

            <CsvHelp />
          </>
        )}
      </div>
    </Modal>
  );
};
