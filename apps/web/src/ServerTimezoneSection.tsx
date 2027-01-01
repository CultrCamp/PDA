import { useState } from "react";
import type { FormEvent } from "react";
import { ServerTimezoneRequestError, updateServerTimezone } from "./serverTimezoneApi";
import type { ServerTimezoneView } from "./serverTimezoneApi";
import { useServerTimezone } from "./ServerTimezoneContext";
import type { ServerTimezoneState } from "./ServerTimezoneContext";
import { utcOffsetLabel } from "./serverTimezoneFormat";
import { TimezoneSelect } from "./TimezoneSelect";
import { Button } from "./ui/primitives";
import { useI18n } from "./i18n/store.ts";

export const INVALID_TIMEZONE_MESSAGE = "유효한 IANA 시간대를 입력해 주세요.";
export const CONFLICT_MESSAGE =
  "서버 시간대가 변경되었습니다. 최신 값을 확인해 주세요.";
export const LOAD_FALLBACK_MESSAGE = "서버 시간대를 불러올 수 없습니다.";
export const SAVE_FALLBACK_MESSAGE = "서버 시간대를 저장할 수 없습니다.";
export const NETWORK_MESSAGE = "서버에 연결할 수 없습니다.";
export const AUTH_MESSAGE = "인증을 다시 확인해 주세요.";

export function ServerTimezoneSection() {
  const { state, refresh, applySaved } = useServerTimezone();
  return (
    <ServerTimezoneSectionView
      state={state}
      onSaved={applySaved}
      onRefresh={refresh}
    />
  );
}

type ViewProps = {
  state: ServerTimezoneState;
  onSaved: (view: ServerTimezoneView) => void;
  onRefresh: () => Promise<ServerTimezoneView | null>;
};

export function ServerTimezoneSectionView({
  state,
  onSaved,
  onRefresh,
}: ViewProps) {
  const { t } = useI18n();
  const [draft, setDraft] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [reloading, setReloading] = useState(false);
  const [feedback, setFeedback] = useState("");
  const [fieldError, setFieldError] = useState("");
  const [formError, setFormError] = useState("");
  const [conflict, setConflict] = useState(false);

  const value = draft ?? state.timezone ?? "";
  const offset = state.timezone ? utcOffsetLabel(state.timezone) : null;

  function handleChange(next: string) {
    setDraft(next);
    setFeedback("");
    setFieldError("");
    setFormError("");
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (saving || reloading) return;
    setSaving(true);
    setFeedback("");
    setFieldError("");
    setFormError("");
    try {
      const view = await updateServerTimezone({
        timezone: value,
        expected_version: state.version ?? 0,
      });
      onSaved(view);
      setDraft(null);
      setFeedback(t("common.saved"));
      setConflict(false);
    } catch (failure) {
      if (failure instanceof ServerTimezoneRequestError) {
        const timezoneMessage = failure.fieldMessage("timezone");
        if (
          failure.status === 422 ||
          failure.code === "invalid_timezone" ||
          timezoneMessage !== undefined
        ) {
          setFieldError(timezoneMessage ?? t("server.timezone.invalid"));
        } else if (
          failure.status === 409 ||
          failure.code === "server_timezone_conflict"
        ) {
          setConflict(true);
        } else if (failure.status === 401 || failure.status === 403) {
          setFormError(t("server.timezone.authError"));
        } else if (failure.status === 0) {
          setFormError(t("server.timezone.networkError"));
        } else {
          setFormError(t("server.timezone.saveFallback"));
        }
      } else {
        setFormError(t("server.timezone.saveFallback"));
      }
    } finally {
      setSaving(false);
    }
  }

  async function reload() {
    if (reloading) return;
    setReloading(true);
    setFieldError("");
    setFormError("");
    setFeedback("");
    try {
      const latest = await onRefresh();
      if (latest) {
        setDraft(null);
        setConflict(false);
      }
    } finally {
      setReloading(false);
    }
  }

  return (
    <section aria-label={t("server.timezone.title")}>
      <h2>{t("server.timezone.title")}</h2>
      {state.timezone === null ? (
        state.status === "error" ? (
          <>
            <p className="notice" role="alert">
              {state.error ?? t("server.timezone.loadFallback")}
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
            {t("server.timezone.loadFallback")}
          </p>
        ) : (
          <p role="status">{t("server.timezone.loading")}</p>
        )
      ) : (
        <>
          <p>
            {t("server.timezone.currentLabel")} <strong>{state.timezone}</strong>
            {offset ? ` (${offset})` : ""}
          </p>
          {state.status === "error" && (
            <>
              <p className="notice" role="alert">
                {state.error ?? t("server.timezone.loadFallback")}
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
            onSubmit={(event) => void save(event)}
          >
            <div className="provider-form-row">
              <label htmlFor="server-timezone">{t("server.timezone.label")}</label>
              <TimezoneSelect
                id="server-timezone"
                value={value}
                onChange={handleChange}
                required={false}
                disabled={saving || reloading}
                invalid={fieldError !== ""}
                describedBy={fieldError ? "server-timezone-error" : undefined}
              />
              {fieldError && (
                <p id="server-timezone-error" className="notice" role="alert">
                  {fieldError}
                </p>
              )}
            </div>
            <Button
              type="submit"
              variant="primary"
              size="sm"
              hug
              disabled={saving || reloading}
            >
              {saving ? t("common.saving") : t("server.timezone.save")}
            </Button>
            {feedback && (
              <p className="provider-notice" role="status">
                {feedback}
              </p>
            )}
            {conflict && (
              <>
                <p className="notice" role="alert">
                  {t("server.timezone.conflict")}
                </p>
                <Button
                  type="button"
                  size="sm"
                  hug
                  disabled={saving || reloading}
                  onClick={() => void reload()}
                >
                  {reloading ? t("common.reloading") : t("server.timezone.reloadLatest")}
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
