import { useState } from "react";
import type { ChangeEvent, FormEvent } from "react";
import { ServerLocaleRequestError, updateServerLocale } from "./serverLocaleApi";
import type { ServerLocaleUpdateView } from "./serverLocaleApi";
import { useServerLocale } from "./ServerLocaleContext";
import type { ServerLocaleState } from "./ServerLocaleContext";
import { LOCALE_OPTIONS, localeNativeName } from "./i18n/locales.ts";
import { useI18n } from "./i18n/store.ts";
import type { MessageKey } from "./i18n/catalogs/ko.ts";
import { isSupportedLocale } from "./i18n/types.ts";
import type { SupportedLocale } from "./i18n/types.ts";
import { Button } from "./ui/primitives";

type Translate = (key: MessageKey, params?: Record<string, string | number>) => string;

export type LocaleSaveErrorKind = "field" | "conflict" | "auth" | "network" | "form";

export type LocaleSaveError = {
  kind: LocaleSaveErrorKind;
  message: string;
};

export function localeSaveError(
  failure: unknown,
  translate: Translate,
): LocaleSaveError {
  if (failure instanceof ServerLocaleRequestError) {
    const fieldMessage = failure.fieldMessage("locale");
    if (
      failure.status === 422 ||
      failure.code === "invalid_locale" ||
      fieldMessage !== undefined
    ) {
      return {
        kind: "field",
        message:
          fieldMessage ??
          (failure.hasServerMessage
            ? failure.message
            : translate("server.locale.invalid")),
      };
    }
    if (failure.status === 409 || failure.code === "server_locale_conflict") {
      return {
        kind: "conflict",
        message: failure.hasServerMessage
          ? failure.message
          : translate("server.locale.conflict"),
      };
    }
    if (failure.status === 401 || failure.status === 403) {
      return {
        kind: "auth",
        message: failure.hasServerMessage
          ? failure.message
          : translate("server.locale.authError"),
      };
    }
    if (failure.status === 0) {
      return { kind: "network", message: translate("server.locale.networkError") };
    }
    return {
      kind: "form",
      message: failure.hasServerMessage
        ? failure.message
        : translate("server.locale.saveFallback"),
    };
  }
  return { kind: "form", message: translate("server.locale.saveFallback") };
}

export function ServerLocaleSection() {
  const { state, refresh, applySaved } = useServerLocale();
  return (
    <ServerLocaleSectionView
      state={state}
      onSaved={applySaved}
      onRefresh={refresh}
    />
  );
}

type ViewProps = {
  state: ServerLocaleState;
  onSaved: (view: ServerLocaleUpdateView) => void;
  onRefresh: () => Promise<unknown>;
};

export function ServerLocaleSectionView({
  state,
  onSaved,
  onRefresh,
}: ViewProps) {
  const { t } = useI18n();
  const [saving, setSaving] = useState(false);
  const [reloading, setReloading] = useState(false);
  const [draft, setDraft] = useState<SupportedLocale | null>(null);
  const [feedback, setFeedback] = useState("");
  const [fieldError, setFieldError] = useState("");
  const [formError, setFormError] = useState("");
  const [conflict, setConflict] = useState(false);
  const [conflictMessage, setConflictMessage] = useState("");
  const selectedLocale = draft ?? state.locale;

  async function apply(nextValue: string) {
    if (saving || reloading) return;
    if (!isSupportedLocale(nextValue)) {
      setFieldError(t("server.locale.invalid"));
      return;
    }
    if (state.locale === nextValue) return;
    setDraft(nextValue);
    setSaving(true);
    setFeedback("");
    setFieldError("");
    setFormError("");
    setConflict(false);
    setConflictMessage("");
    try {
      const view = await updateServerLocale({
        locale: nextValue,
        expected_version: state.version ?? 0,
      });
      onSaved(view);
      setDraft(null);
      setFeedback(t("common.saved"));
    } catch (failure) {
      setDraft(null);
      const error = localeSaveError(failure, t);
      if (error.kind === "field") {
        setFieldError(error.message);
      } else if (error.kind === "conflict") {
        setConflict(true);
        setConflictMessage(error.message);
      } else {
        setFormError(error.message);
      }
    } finally {
      setSaving(false);
    }
  }

  async function reload() {
    if (reloading || saving) return;
    setReloading(true);
    setDraft(null);
    setFieldError("");
    setFormError("");
    setConflict(false);
    setConflictMessage("");
    setFeedback("");
    try {
      await onRefresh();
    } finally {
      setReloading(false);
    }
  }

  return (
    <section aria-label={t("server.locale.title")}>
      <h2>{t("server.locale.title")}</h2>
      {state.locale === null ? (
        state.status === "error" ? (
          <>
            <p className="notice" role="alert">
              {state.error ?? t("server.locale.loadFallback")}
            </p>
            <Button
              type="button"
              size="sm"
              hug
              disabled={reloading}
              onClick={() => void reload()}
            >
              {reloading ? t("common.checking") : t("common.retry")}
            </Button>
          </>
        ) : state.status === "unavailable" ? (
          <p className="notice" role="alert">
            {t("server.locale.loadFallback")}
          </p>
        ) : (
          <p role="status">{t("server.locale.loading")}</p>
        )
      ) : (
        <>
          <p>
            {t("server.locale.current", {
              language: localeNativeName(state.locale),
            })}
          </p>
          {state.status === "error" && (
            <>
              <p className="notice" role="alert">
                {state.error ?? t("server.locale.loadFallback")}
              </p>
              <Button
                type="button"
                size="sm"
                hug
                disabled={reloading}
                onClick={() => void reload()}
              >
                {reloading ? t("common.checking") : t("common.retry")}
              </Button>
            </>
          )}
          <form
            className="setup-form"
            noValidate
            aria-busy={saving}
            onSubmit={(event: FormEvent<HTMLFormElement>) => {
              event.preventDefault();
            }}
          >
            <div className="provider-form-row">
              <label htmlFor="server-locale">{t("server.locale.selectLabel")}</label>
              <select
                id="server-locale"
                value={selectedLocale ?? state.locale}
                disabled={saving || reloading}
                aria-invalid={fieldError !== ""}
                aria-describedby={fieldError ? "server-locale-error" : undefined}
                onChange={(event: ChangeEvent<HTMLSelectElement>) =>
                  void apply(event.target.value)
                }
              >
                {LOCALE_OPTIONS.map((option) => (
                  <option key={option.value} value={option.value}>
                    {option.label}
                  </option>
                ))}
              </select>
              {fieldError && (
                <p id="server-locale-error" className="notice" role="alert">
                  {fieldError}
                </p>
              )}
            </div>
            {feedback && (
              <p className="provider-notice" role="status">
                {feedback}
              </p>
            )}
            {conflict && (
              <>
                <p className="notice" role="alert">
                  {conflictMessage || t("server.locale.conflict")}
                </p>
                <Button
                  type="button"
                  size="sm"
                  hug
                  disabled={saving || reloading}
                  onClick={() => void reload()}
                >
                  {reloading
                    ? t("common.reloading")
                    : t("server.locale.reloadLatest")}
                </Button>
              </>
            )}
            {formError && (
              <p className="notice" role="alert">
                {formError}
              </p>
            )}
          </form>
        </>
      )}
    </section>
  );
}
