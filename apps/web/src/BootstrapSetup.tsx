import { useState } from "react";
import type { FormEvent } from "react";
import { LOCALE_OPTIONS } from "./i18n/locales.ts";
import { setLocale, useI18n } from "./i18n/store.ts";
import { isSupportedLocale } from "./i18n/types.ts";
import type { SupportedLocale } from "./i18n/types.ts";
import {
  draftToInput,
  emptyConnectionDraft,
  FileStorageFields,
  fileStorageDraftFromStatus,
  fileStorageDraftToInput,
  ServerConnectionFields,
} from "./ServerConnectionFields";
import type {
  FileStorageDraft,
  ServerConnectionDraft,
} from "./ServerConnectionFields";
import {
  completeBootstrapConnection,
  SetupRequestError,
  validateBootstrapConnection,
} from "./setupApi";
import type { BootstrapStatus, SetupFieldError } from "./setupApi";
import { resolveInitialTimezone } from "./timezoneOptions";
import { Button } from "./ui/primitives";

type Props = {
  status: BootstrapStatus;
  onRestart: () => Promise<void>;
};

export function changeBootstrapLocale(value: string): SupportedLocale | null {
  if (!isSupportedLocale(value)) return null;
  return setLocale(value, { persistCache: false });
}

export function BootstrapSetup({ status, onRestart }: Props) {
  const { t, locale } = useI18n();
  const [token, setToken] = useState("");
  const [draft, setDraft] = useState<ServerConnectionDraft>(() =>
    emptyConnectionDraft(
      status.defaults.origin,
      resolveInitialTimezone(status.defaults.timezone),
    ),
  );
  const [fileStorage, setFileStorage] = useState<FileStorageDraft>(() =>
    fileStorageDraftFromStatus(status.defaults),
  );
  const [fieldErrors, setFieldErrors] = useState<Record<string, SetupFieldError>>({});
  const [serverValid, setServerValid] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [restarting, setRestarting] = useState(false);

  function resetValidation() {
    setServerValid(false);
    setMessage("");
    setError("");
    setFieldErrors({});
  }

  function handleDraftChange(next: ServerConnectionDraft) {
    setDraft(next);
    resetValidation();
  }

  function handleFileStorageChange(next: FileStorageDraft) {
    setFileStorage(next);
    resetValidation();
  }

  function bootstrapInput() {
    return {
      ...draftToInput(draft),
      file_storage: fileStorageDraftToInput(fileStorage),
    };
  }

  async function handleValidate(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    setMessage("");
    setFieldErrors({});
    try {
      const result = await validateBootstrapConnection(token, bootstrapInput());
      if (result.valid) {
        setServerValid(true);
        setMessage(t("setup.bootstrap.validated"));
      } else {
        setServerValid(false);
        const mapped: Record<string, SetupFieldError> = {};
        for (const item of result.errors) mapped[item.field] = item;
        setFieldErrors(mapped);
        setError(t("setup.bootstrap.invalid"));
      }
    } catch (failure) {
      setServerValid(false);
      setError(
        failure instanceof Error
          ? failure.message
          : t("setup.bootstrap.validateError"),
      );
    } finally {
      setBusy(false);
    }
  }

  async function handleComplete() {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      await completeBootstrapConnection(token, bootstrapInput(), locale);
      setRestarting(true);
      setMessage(t("setup.bootstrap.saved"));
      const deadline = Date.now() + 30000;
      let restarted = false;
      while (Date.now() < deadline) {
        await new Promise((resolve) => window.setTimeout(resolve, 1000));
        try {
          const response = await fetch("/", { cache: "no-store" });
          if (
            response.ok &&
            !(await response.text()).includes('name="pda-bootstrap"')
          ) {
            restarted = true;
            break;
          }
        } catch {
          // Server is still restarting.
        }
      }
      if (!restarted) {
        setError(t("setup.bootstrap.restartTimeout"));
        return;
      }
      await onRestart();
    } catch (failure) {
      setRestarting(false);
      if (failure instanceof SetupRequestError) {
        const mapped: Record<string, SetupFieldError> = {};
        for (const item of failure.fields) mapped[item.field] = item;
        setFieldErrors(mapped);
        setError(failure.message);
      } else {
        setError(
          failure instanceof Error
            ? failure.message
            : t("setup.bootstrap.saveError"),
        );
      }
    } finally {
      setBusy(false);
    }
  }

  if (restarting) {
    return (
      <div className="setup-wizard">
        <p role="status">
          {message || t("setup.bootstrap.saved")}
        </p>
        {error && (
          <p className="notice" role="alert">
            {error}
          </p>
        )}
        <Button type="button" size="sm" hug disabled={busy} onClick={() => void onRestart()}>
          {t("common.retry")}
        </Button>
      </div>
    );
  }

  return (
    <div className="setup-wizard">
      <section aria-label={t("setup.locale.title")}>
        <div className="provider-form-row">
          <label htmlFor="bootstrap-locale">{t("setup.locale.selectLabel")}</label>
          <select
            id="bootstrap-locale"
            value={locale}
            onChange={(event) => {
              changeBootstrapLocale(event.target.value);
            }}
          >
            {LOCALE_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        </div>
      </section>

      <p role="note">
        {t("setup.bootstrap.note")}
      </p>

      <form className="setup-form" onSubmit={(event) => void handleValidate(event)}>
        <h2>{t("setup.server.title")}</h2>
        <div className="provider-form-row">
          <label htmlFor="bootstrap-token">{t("setup.setupToken.label")}</label>
          <input
            id="bootstrap-token"
            type="password"
            autoComplete="off"
            value={token}
            onChange={(event) => {
              setToken(event.target.value);
              resetValidation();
            }}
            required
            maxLength={128}
          />
        </div>
        <ServerConnectionFields
          draft={draft}
          errors={fieldErrors}
          onChange={handleDraftChange}
        />
        <FileStorageFields
          draft={fileStorage}
          errors={fieldErrors}
          onChange={handleFileStorageChange}
        />
        <Button type="submit" variant="primary" size="sm" hug disabled={busy}>
          {t("setup.bootstrap.validate")}
        </Button>
        {message && <p role="status">{message}</p>}
        {error && (
          <p className="notice" role="alert">
            {error}
          </p>
        )}
      </form>

      <section aria-label={t("setup.bootstrap.saveSection")}>
        <p role="note">
          {t("setup.bootstrap.saveNote")}
        </p>
        <Button
          type="button"
          variant="primary"
          size="sm"
          hug
          disabled={busy || !serverValid}
          onClick={() => void handleComplete()}
        >
          {t("setup.bootstrap.save")}
        </Button>
      </section>
    </div>
  );
}
