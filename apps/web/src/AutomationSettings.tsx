import { useCallback, useEffect, useRef, useState } from "react";
import { useI18n } from "./i18n/store.ts";
import type { MessageKey } from "./i18n/catalogs/ko.ts";
import { ChatRequestError } from "./chat.ts";
import {
  describeError,
  readNotificationPolicy,
  saveNotificationPolicy,
} from "./notifications.ts";
import type { NotificationPolicyView, QuietHours } from "./notifications.ts";
import {
  BRIEFING_SOURCES,
  PROACTIVE_SETTING_CATEGORIES,
  buildProactivePolicyInput,
  readProactivePolicy,
  saveProactivePolicy,
  stopProactive,
  timeInputValue,
  timePayloadValue,
} from "./proactive.ts";
import type {
  BriefingPolicy,
  BriefingSource,
  ProactiveCategoryPolicy,
  ProactiveChannel,
  ProactivePolicyView,
  ProactiveSettingCategory,
} from "./proactive.ts";
import { Button } from "./ui/primitives";

const CATEGORY_KEYS: Record<ProactiveSettingCategory, MessageKey> = {
  schedule: "automation.category.schedule",
  interest: "automation.category.interest",
  greeting: "automation.category.greeting",
  suggestion: "automation.category.suggestion",
};

const SOURCE_KEYS: Record<BriefingSource, MessageKey> = {
  calendar: "automation.source.calendar",
  weather: "automation.source.weather",
  mail: "automation.source.mail",
  server: "automation.source.server",
};

const CHANNEL_KEYS: Record<ProactiveChannel, MessageKey> = {
  inbox: "automation.channel.inbox",
  push: "automation.channel.push",
};

function parseCount(value: string): number {
  const parsed = Number.parseInt(value, 10);
  return Number.isFinite(parsed) ? Math.max(0, parsed) : 0;
}

/** Proactive message settings (`/settings/automation`). */
export function AutomationSettings() {
  const { t } = useI18n();
  const [policy, setPolicy] = useState<ProactivePolicyView | null>(null);
  const [notificationPolicy, setNotificationPolicy] =
    useState<NotificationPolicyView | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState("");
  const [conflict, setConflict] = useState(false);
  const controllerRef = useRef<AbortController | null>(null);

  const load = useCallback(async () => {
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    setLoading(true);
    setLoadError("");
    try {
      const [nextPolicy, nextNotificationPolicy] = await Promise.all([
        readProactivePolicy(controller.signal),
        readNotificationPolicy(controller.signal),
      ]);
      if (controller.signal.aborted) return;
      setPolicy(nextPolicy);
      setNotificationPolicy(nextNotificationPolicy);
      setConflict(false);
      setFeedback("");
    } catch (reason) {
      if (controller.signal.aborted) return;
      setLoadError(describeError(reason));
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
    return () => controllerRef.current?.abort();
  }, [load]);

  function handleActionFailure(reason: unknown) {
    if (reason instanceof ChatRequestError && reason.status === 409) {
      setConflict(true);
      setFeedback(t("automation.conflict"));
      return;
    }
    setFeedback(describeError(reason));
  }

  function updatePolicy(patch: Partial<ProactivePolicyView>) {
    setPolicy((previous) => (previous ? { ...previous, ...patch } : previous));
  }

  function updateBriefing(patch: Partial<BriefingPolicy>) {
    setPolicy((previous) =>
      previous
        ? { ...previous, briefings: { ...previous.briefings, ...patch } }
        : previous,
    );
  }

  function toggleSource(source: BriefingSource) {
    setPolicy((previous) => {
      if (!previous) return previous;
      const selected = previous.briefings.sources;
      const sources = selected.includes(source)
        ? selected.filter((item) => item !== source)
        : [...selected, source];
      return { ...previous, briefings: { ...previous.briefings, sources } };
    });
  }

  function updateCategory(
    category: ProactiveSettingCategory,
    patch: Partial<ProactiveCategoryPolicy>,
  ) {
    setPolicy((previous) => {
      if (!previous) return previous;
      const categories: Record<ProactiveSettingCategory, ProactiveCategoryPolicy> = {
        ...previous.categories,
        [category]: { ...previous.categories[category], ...patch },
      };
      return { ...previous, categories };
    });
  }

  function updateQuietHours(patch: Partial<QuietHours>) {
    setNotificationPolicy((previous) =>
      previous
        ? {
            ...previous,
            quiet_hours: { ...previous.quiet_hours, ...patch },
          }
        : previous,
    );
  }

  async function onSave() {
    if (!policy || busy) return;
    setBusy(true);
    setConflict(false);
    setFeedback("");
    try {
      const saved = await saveProactivePolicy(buildProactivePolicyInput(policy));
      setPolicy(saved);
      setFeedback(t("automation.saved"));
    } catch (reason) {
      handleActionFailure(reason);
    } finally {
      setBusy(false);
    }
  }

  async function onStop() {
    if (!policy || busy) return;
    setBusy(true);
    setConflict(false);
    setFeedback("");
    try {
      const saved = await stopProactive(policy.version);
      setPolicy(saved);
      setFeedback(t("automation.stopped"));
    } catch (reason) {
      handleActionFailure(reason);
    } finally {
      setBusy(false);
    }
  }

  async function onSaveQuiet() {
    if (!notificationPolicy || busy) return;
    setBusy(true);
    setConflict(false);
    setFeedback("");
    try {
      const saved = await saveNotificationPolicy({
        expected_version: notificationPolicy.version,
        quiet_hours: {
          enabled: notificationPolicy.quiet_hours.enabled,
          start: timePayloadValue(notificationPolicy.quiet_hours.start),
          end: timePayloadValue(notificationPolicy.quiet_hours.end),
        },
        quiet_exempt: notificationPolicy.quiet_exempt,
        renotify_seconds: notificationPolicy.renotify_seconds,
        renotify_limit: notificationPolicy.renotify_limit,
        push_opt_in: notificationPolicy.push_opt_in,
      });
      setNotificationPolicy(saved);
      setFeedback(t("automation.quietSaved"));
    } catch (reason) {
      handleActionFailure(reason);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="settings-grid">
      {loadError && (
        <p className="notice settings-grid-span" role="alert">
          {loadError}
        </p>
      )}
      {loading && (
        <p className="settings-grid-span" role="status">
          {t("automation.loading")}
        </p>
      )}
      {feedback && (
        <div className="settings-actions-row settings-grid-span">
          <p className={conflict ? "notice" : undefined} role={conflict ? "alert" : "status"}>
            {feedback}
          </p>
          {conflict && (
            <Button
              size="sm"
              variant="ghost"
              disabled={busy || loading}
              onClick={() => void load()}
            >
              {t("automation.reload")}
            </Button>
          )}
        </div>
      )}

      {policy && (
        <>
          <section className="ui-card settings-card" aria-label={t("automation.global.title")}>
            <h2>{t("automation.global.title")}</h2>
            <label className="settings-check-row">
              <input
                type="checkbox"
                checked={policy.enabled}
                disabled={busy}
                onChange={(event) => updatePolicy({ enabled: event.target.checked })}
              />
              <span>{t("automation.global.enabled")}</span>
            </label>
            <label className="settings-field-row">
              <span>{t("automation.global.dailyCap")}</span>
              <input
                type="number"
                min="0"
                max="50"
                value={policy.daily_cap}
                disabled={busy}
                onChange={(event) => updatePolicy({ daily_cap: parseCount(event.target.value) })}
              />
            </label>
            <label className="settings-field-row">
              <span>{t("automation.global.recentActivity")}</span>
              <input
                type="number"
                min="0"
                max="1440"
                value={policy.recent_activity_minutes}
                disabled={busy}
                onChange={(event) =>
                  updatePolicy({ recent_activity_minutes: parseCount(event.target.value) })
                }
              />
            </label>
            <div className="settings-actions-row">
              <Button size="sm" variant="primary" disabled={busy} onClick={() => void onSave()}>
                {t("automation.save")}
              </Button>
              <Button size="sm" disabled={busy} onClick={() => void onStop()}>
                {t("automation.stopNow")}
              </Button>
            </div>
          </section>

          <section className="ui-card settings-card" aria-label={t("automation.briefing.title")}>
            <h2>{t("automation.briefing.title")}</h2>
            <div className="settings-field-row">
              <label className="settings-check-row">
                <input
                  type="checkbox"
                  checked={policy.briefings.morning_enabled}
                  disabled={busy}
                  onChange={(event) =>
                    updateBriefing({ morning_enabled: event.target.checked })
                  }
                />
                <span>{t("automation.briefing.morning")}</span>
              </label>
              <input
                type="time"
                aria-label={t("automation.briefing.morningAria")}
                value={timeInputValue(policy.briefings.morning_time)}
                disabled={busy}
                onChange={(event) => updateBriefing({ morning_time: event.target.value })}
              />
            </div>
            <div className="settings-field-row">
              <label className="settings-check-row">
                <input
                  type="checkbox"
                  checked={policy.briefings.evening_enabled}
                  disabled={busy}
                  onChange={(event) =>
                    updateBriefing({ evening_enabled: event.target.checked })
                  }
                />
                <span>{t("automation.briefing.evening")}</span>
              </label>
              <input
                type="time"
                aria-label={t("automation.briefing.eveningAria")}
                value={timeInputValue(policy.briefings.evening_time)}
                disabled={busy}
                onChange={(event) => updateBriefing({ evening_time: event.target.value })}
              />
            </div>
            <fieldset className="provider-cap-fieldset">
              <legend>{t("automation.briefing.sources")}</legend>
              <div className="provider-checkboxes">
                {BRIEFING_SOURCES.map((source) => (
                  <label key={source}>
                    <input
                      type="checkbox"
                      checked={policy.briefings.sources.includes(source)}
                      disabled={busy}
                      onChange={() => toggleSource(source)}
                    />
                    {t(SOURCE_KEYS[source])}
                  </label>
                ))}
              </div>
            </fieldset>
            <div className="provider-checkboxes">
              <label>
                <input
                  type="checkbox"
                  checked={policy.briefings.consent}
                  disabled={busy}
                  onChange={(event) => updateBriefing({ consent: event.target.checked })}
                />
                {t("automation.briefing.consent")}
              </label>
              <label>
                <input
                  type="checkbox"
                  checked={policy.briefings.opt_out}
                  disabled={busy}
                  onChange={(event) => updateBriefing({ opt_out: event.target.checked })}
                />
                {t("automation.briefing.optOut")}
              </label>
            </div>
          </section>

          {PROACTIVE_SETTING_CATEGORIES.map((category) => {
            const entry = policy.categories[category];
            const label = t(CATEGORY_KEYS[category]);
            return (
              <section
                key={category}
                className="ui-card settings-card"
                aria-label={label}
              >
                <h2>{label}</h2>
                <label className="settings-check-row">
                  <input
                    type="checkbox"
                    checked={entry.enabled}
                    disabled={busy}
                    onChange={(event) =>
                      updateCategory(category, { enabled: event.target.checked })
                    }
                  />
                  <span>{t("automation.category.enabled")}</span>
                </label>
                <label className="settings-field-row">
                  <span>{t("automation.category.channel")}</span>
                  <select
                    value={entry.channel}
                    disabled={busy}
                    onChange={(event) =>
                      updateCategory(category, {
                        channel: event.target.value as ProactiveChannel,
                      })
                    }
                  >
                    <option value="inbox">{t(CHANNEL_KEYS.inbox)}</option>
                    <option value="push">{t(CHANNEL_KEYS.push)}</option>
                  </select>
                </label>
                <label className="settings-field-row">
                  <span>{t("automation.category.dailyCap")}</span>
                  <input
                    type="number"
                    min="0"
                    max="20"
                    value={entry.daily_cap}
                    disabled={busy}
                    onChange={(event) =>
                      updateCategory(category, { daily_cap: parseCount(event.target.value) })
                    }
                  />
                </label>
                <label className="settings-field-row">
                  <span>{t("automation.category.cooldown")}</span>
                  <input
                    type="number"
                    min="0"
                    max="1440"
                    value={entry.cooldown_minutes}
                    disabled={busy}
                    onChange={(event) =>
                      updateCategory(category, {
                        cooldown_minutes: parseCount(event.target.value),
                      })
                    }
                  />
                </label>
                <div className="provider-checkboxes">
                  <label>
                    <input
                      type="checkbox"
                      checked={entry.consent}
                      disabled={busy}
                      onChange={(event) =>
                        updateCategory(category, { consent: event.target.checked })
                      }
                    />
                    {t("automation.category.consent")}
                  </label>
                  <label>
                    <input
                      type="checkbox"
                      checked={entry.opt_out}
                      disabled={busy}
                      onChange={(event) =>
                        updateCategory(category, { opt_out: event.target.checked })
                      }
                    />
                    {t("automation.category.optOut")}
                  </label>
                </div>
              </section>
            );
          })}
        </>
      )}

      {notificationPolicy && (
        <section className="ui-card settings-card" aria-label={t("automation.quiet.title")}>
          <label className="settings-check-row">
            <input
              type="checkbox"
              checked={notificationPolicy.quiet_hours.enabled}
              disabled={busy}
              onChange={(event) => updateQuietHours({ enabled: event.target.checked })}
            />
            <span>{t("automation.quiet.title")}</span>
          </label>
          <label className="settings-field-row">
            <span>{t("automation.quiet.start")}</span>
            <input
              type="time"
              value={timeInputValue(notificationPolicy.quiet_hours.start)}
              disabled={busy}
              onChange={(event) => updateQuietHours({ start: event.target.value })}
            />
          </label>
          <label className="settings-field-row">
            <span>{t("automation.quiet.end")}</span>
            <input
              type="time"
              value={timeInputValue(notificationPolicy.quiet_hours.end)}
              disabled={busy}
              onChange={(event) => updateQuietHours({ end: event.target.value })}
            />
          </label>
          <div className="settings-actions-row">
            <Button size="sm" disabled={busy} onClick={() => void onSaveQuiet()}>
              {t("automation.quiet.save")}
            </Button>
          </div>
        </section>
      )}
    </div>
  );
}
