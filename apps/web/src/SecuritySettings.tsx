import { useCallback, useEffect, useState } from "react";
import {
  RequestError,
  authErrorCode,
  command,
  deviceTrustErrorMessage,
  listDevices,
  passkey,
  registerTrustedDevice,
  renameDevice,
  revokeDevice,
} from "./authApi";
import type { AuthDevice } from "./authApi";
import { getDeviceKeyState, isDeviceKeySupported } from "./deviceKey.ts";
import { formatDateTime } from "./i18n/format.ts";
import { t as translate, useI18n } from "./i18n/store.ts";
import { useCommandAction } from "./useCommandAction";
import { Button } from "./ui/primitives";

type SessionSummary = { id: string; current?: boolean };

export type PasskeySummary = {
  id: string;
  label?: string | null;
  sync_kind?: string | null;
  created_at?: string | number | null;
  last_used_at?: string | number | null;
};

export type DeviceKeyState = "none" | "active" | "retired" | "revoked" | "missing";

export interface DeviceTrustStatus {
  readonly deviceTrusted?: boolean;
  readonly assuranceLevel?: number;
  readonly stepUpRequired?: boolean;
  readonly deviceKeyState?: DeviceKeyState;
  readonly deviceId?: string | null;
  readonly sessionId?: string | null;
}

export type DeviceTrustState =
  | "trusted"
  | "untrusted"
  | "unsupported"
  | "revoked"
  | "missing";

export function deviceTrustState(
  status: DeviceTrustStatus | undefined,
  keySupported: boolean,
  keyMissing = false,
): DeviceTrustState {
  if (!keySupported) return "unsupported";
  if (status?.deviceKeyState === "revoked") return "revoked";
  if (status?.deviceKeyState === "missing") return "missing";
  if (keyMissing && (status?.assuranceLevel ?? 0) >= 1) return "missing";
  if (status?.deviceTrusted === true) return "trusted";
  if (status?.deviceTrusted === undefined && (status?.assuranceLevel ?? 0) >= 1) {
    return "trusted";
  }
  return "untrusted";
}

export function deviceTrustLabel(state: DeviceTrustState): string {
  switch (state) {
    case "trusted":
      return translate("security.device.trusted");
    case "untrusted":
      return translate("security.device.untrusted");
    case "unsupported":
      return translate("security.device.unsupported");
    case "revoked":
      return translate("security.device.revoked");
    case "missing":
      return translate("security.device.missing");
  }
}

export function assuranceLevelLabel(level: number | undefined): string {
  return (level ?? 0) >= 1
    ? translate("security.device.assuranceHigh")
    : translate("security.device.assuranceBasic");
}

export function stepUpLabel(required: boolean): string {
  return required
    ? translate("security.device.stepUpRequired")
    : translate("security.device.stepUpDone");
}

export function deviceTrustStateLabel(state: string | null | undefined): string {
  switch (state) {
    case "trusted":
      return translate("security.device.state.trusted");
    case "expired":
      return translate("security.device.state.expired");
    case "revoked":
      return translate("security.device.state.revoked");
    case "pending":
      return translate("security.device.state.pending");
    default:
      return translate("security.device.state.unknown");
  }
}

function keyStateValue(state: unknown): string | null {
  if (typeof state === "string" && state !== "") return state;
  if (state !== null && typeof state === "object") {
    const record = state as { state?: unknown; status?: unknown };
    if (typeof record.state === "string" && record.state !== "") {
      return record.state;
    }
    if (typeof record.status === "string" && record.status !== "") {
      return record.status;
    }
  }
  return null;
}

export function deviceKeyStateLabel(state: unknown): string {
  switch (keyStateValue(state)) {
    case "active":
    case "ready":
      return translate("security.device.key.active");
    case "retired":
    case "grace":
      return translate("security.device.key.retired");
    case "revoked":
      return translate("security.device.key.revoked");
    case "missing":
    case "none":
      return translate("security.device.key.missing");
    default:
      return translate("security.device.key.unknown");
  }
}

export function passkeySyncKindLabel(kind: string | null | undefined): string {
  switch (kind) {
    case "synced":
    case "sync":
    case "be":
    case "be1":
    case "be_1":
    case "backup":
    case "backup_eligible":
      return translate("security.passkey.sync.synced");
    case "device_bound":
    case "device-bound":
    case "device":
    case "bound":
    case "be0":
    case "be_0":
    case "non_synced":
      return translate("security.passkey.sync.deviceBound");
    default:
      return translate("security.passkey.sync.unknown");
  }
}

function timestampIso(value: string | number | null | undefined): string | null {
  if (typeof value === "number") {
    if (!Number.isFinite(value)) return null;
    const ms = Math.abs(value) < 1e12 ? value * 1000 : value;
    const date = new Date(ms);
    return Number.isNaN(date.getTime()) ? null : date.toISOString();
  }
  if (typeof value === "string" && value.trim() !== "") {
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? null : date.toISOString();
  }
  return null;
}

export function formatSecurityTimestamp(
  value: string | number | null | undefined,
  fallback = translate("security.timestamp.none"),
): string {
  const iso = timestampIso(value);
  if (!iso) return fallback;
  const formatted = formatDateTime(iso);
  return formatted === "-" ? fallback : formatted;
}

export interface SecuritySettingsProps {
  /** Called after any change so the auth gate can refresh the session status. */
  readonly onChanged: () => Promise<void>;
  readonly deviceStatus?: DeviceTrustStatus;
  readonly deviceKeySupported?: boolean;
  readonly initialDevices?: readonly AuthDevice[];
  readonly initialPasskeys?: readonly PasskeySummary[];
}

/** Passkey, device, session and recovery-code management (`/settings/security`). */
export function SecuritySettings({
  onChanged,
  deviceStatus,
  deviceKeySupported = isDeviceKeySupported(),
  initialDevices,
  initialPasskeys,
}: SecuritySettingsProps) {
  const { t } = useI18n();
  const [passkeyName, setPasskeyName] = useState("");
  const [codes, setCodes] = useState<string[]>([]);
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [passkeys, setPasskeys] = useState<PasskeySummary[]>(() => [
    ...(initialPasskeys ?? []),
  ]);
  const [devices, setDevices] = useState<AuthDevice[]>(() => [
    ...(initialDevices ?? []),
  ]);
  const [renamingDeviceId, setRenamingDeviceId] = useState<string | null>(null);
  const [renameValue, setRenameValue] = useState("");
  const [localKeyMissing, setLocalKeyMissing] = useState(false);
  const trustState = deviceTrustState(deviceStatus, deviceKeySupported, localKeyMissing);
  const registrationDisabled =
    trustState === "trusted" ||
    trustState === "unsupported" ||
    trustState === "revoked" ||
    trustState === "missing";

  useEffect(() => {
    let active = true;
    void getDeviceKeyState()
      .then((state) => {
        if (active) setLocalKeyMissing(state.status === "missing");
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, []);

  const inspect = useCallback(async () => {
    const [sessionList, passkeyList, deviceList] = await Promise.all([
      command<{ items: SessionSummary[] }>("sessions"),
      command<{ items: PasskeySummary[] }>("credentials"),
      listDevices().catch((failure: unknown) => {
        // Older servers and legacy test fixtures have no device list endpoint.
        if (failure instanceof RequestError && failure.status === 404) {
          return [] as AuthDevice[];
        }
        throw failure;
      }),
    ]);
    setSessions(sessionList.items ?? []);
    setPasskeys(passkeyList.items ?? []);
    setDevices(deviceList);
  }, []);

  useEffect(() => {
    void inspect().catch(() => {});
  }, [inspect]);

  const { busy, error, run } = useCommandAction(async () => {
    await inspect().catch(() => {});
    await onChanged();
  });

  function mapFailure(failure: unknown): unknown {
    const message = deviceTrustErrorMessage(authErrorCode(failure));
    return message ? new Error(message) : failure;
  }

  async function runMapped(work: () => Promise<unknown>) {
    await run(async () => {
      try {
        await work();
      } catch (failure) {
        throw mapFailure(failure);
      }
    });
  }

  async function runAuthorized(work: () => Promise<unknown>) {
    await runMapped(async () => {
      await passkey("reauth-options");
      await work();
    });
  }

  async function runWithStepUp(work: () => Promise<unknown>) {
    await runMapped(async () => {
      try {
        await work();
      } catch (failure) {
        const code = authErrorCode(failure);
        if (code !== "step_up_required" && code !== "reauth_required") {
          throw failure;
        }
        await passkey("reauth-options");
        await work();
      }
    });
  }

  function passkeyLabel(): string | undefined {
    const value = passkeyName.trim();
    return value === "" ? undefined : value;
  }

  function beginRename(device: AuthDevice) {
    setRenamingDeviceId(device.id);
    setRenameValue(device.name);
  }

  async function submitRename(deviceId: string) {
    const nextName = renameValue.trim();
    if (nextName === "") return;
    await runWithStepUp(() => renameDevice(deviceId, nextName));
    setRenamingDeviceId(null);
  }

  return (
    <div className="settings-grid">
      <div className="ui-card settings-card">
        <h2>{t("security.device.title")}</h2>
        <p className="auth-note">{deviceTrustLabel(trustState)}</p>
        <p className="auth-note">{assuranceLevelLabel(deviceStatus?.assuranceLevel)}</p>
        {deviceStatus?.stepUpRequired !== undefined && (
          <p className="auth-note">{stepUpLabel(deviceStatus.stepUpRequired)}</p>
        )}
        {trustState === "unsupported" && (
          <p className="auth-note">{deviceTrustErrorMessage("unsupported")}</p>
        )}
        {trustState === "revoked" && (
          <p className="auth-note">{t("security.device.reloginNote")}</p>
        )}
        {trustState === "missing" && (
          <p className="auth-note">{deviceTrustErrorMessage("missing")}</p>
        )}
        <Button
          size="sm"
          variant="primary"
          disabled={busy || registrationDisabled}
          onClick={() => void runMapped(() => registerTrustedDevice({ clientType: "web" }))}
        >
          {t("security.device.register")}
        </Button>
      </div>
      <form
        className="ui-card settings-card"
        onSubmit={(event) => {
          event.preventDefault();
          void runAuthorized(async () => {
            await passkey("register-options", {}, passkeyLabel());
            setPasskeyName("");
          });
        }}
      >
        <h2>{t("security.passkey.addTitle")}</h2>
        <label className="settings-field-row" htmlFor="passkey-name">
          <span>{t("security.passkey.nameLabel")}</span>
          <input
            id="passkey-name"
            value={passkeyName}
            onChange={(event) => setPasskeyName(event.target.value)}
            required
            maxLength={80}
            placeholder={t("security.passkey.namePlaceholder")}
          />
        </label>
        <Button type="submit" variant="primary" size="sm" disabled={busy}>
          {t("security.passkey.addButton")}
        </Button>
      </form>
      <div className="ui-card settings-card">
        <div className="settings-card-head">
          <h2>{t("security.devices.title")}</h2>
        </div>
        <ul className="auth-list">
          {devices.map((device) => (
            <li key={device.id}>
              <div>
                <span>{device.name}</span>
                <span className="auth-note">
                  {device.client_type} · {deviceTrustStateLabel(device.trust_state)} ·{" "}
                  {assuranceLevelLabel(device.assurance_level)} ·{" "}
                  {t("security.device.lastUsed", {
                    time: formatSecurityTimestamp(device.last_seen_at),
                  })}{" "}
                  · {deviceKeyStateLabel(device.key_state)}
                </span>
              </div>
              {renamingDeviceId === device.id ? (
                <form
                  onSubmit={(event) => {
                    event.preventDefault();
                    void submitRename(device.id);
                  }}
                >
                  <input
                    aria-label={t("security.device.nameAria")}
                    value={renameValue}
                    onChange={(event) => setRenameValue(event.target.value)}
                    maxLength={120}
                    required
                  />
                  <Button type="submit" size="sm" disabled={busy}>
                    {t("security.device.save")}
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={busy}
                    onClick={() => setRenamingDeviceId(null)}
                  >
                    {t("security.device.cancel")}
                  </Button>
                </form>
              ) : (
                <div className="settings-actions-row">
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={busy}
                    onClick={() => beginRename(device)}
                  >
                    {t("security.device.rename")}
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={busy || device.trust_state === "revoked"}
                    onClick={() => void runWithStepUp(() => revokeDevice(device.id))}
                  >
                    {t("security.device.revoke")}
                  </Button>
                </div>
              )}
            </li>
          ))}
        </ul>
      </div>
      <div className="ui-card settings-card">
        <div className="settings-card-head">
          <h2>{t("security.passkey.listTitle")}</h2>
          <Button size="sm" variant="ghost" disabled={busy} onClick={() => void inspect()}>
            {t("security.passkey.refresh")}
          </Button>
        </div>
        <ul className="auth-list">
          {passkeys.map((item) => (
            <li key={item.id}>
              <div>
                <span>{item.label || "Passkey"}</span>
                <span className="auth-note">
                  {passkeySyncKindLabel(item.sync_kind)} ·{" "}
                  {t("security.passkey.registered", {
                    time: formatSecurityTimestamp(item.created_at),
                  })}{" "}
                  ·{" "}
                  {t("security.passkey.lastUsed", {
                    time: item.last_used_at
                      ? formatSecurityTimestamp(item.last_used_at)
                      : t("security.passkey.lastUsedNone"),
                  })}
                </span>
              </div>
              <Button
                size="sm"
                variant="ghost"
                disabled={busy || passkeys.length < 2}
                onClick={() =>
                  void runAuthorized(() => command("revoke-credential", { id: item.id }))
                }
              >
                {t("security.passkey.delete")}
              </Button>
            </li>
          ))}
        </ul>
      </div>
      <div className="ui-card settings-card">
        <h2>{t("security.sessions.title")}</h2>
        <ul className="auth-list">
          {sessions.map((item) => (
            <li key={item.id}>
              <span>
                {item.current
                  ? t("security.sessions.current")
                  : t("security.sessions.other")}
              </span>
              <Button
                size="sm"
                variant="ghost"
                disabled={busy}
                onClick={() =>
                  void runAuthorized(async () => {
                    if (item.current) {
                      await command("logout");
                      return;
                    }
                    await command("revoke-session", { id: item.id });
                  })
                }
              >
                {t("security.sessions.delete")}
              </Button>
            </li>
          ))}
        </ul>
      </div>
      <div className="ui-card settings-card settings-actions-row">
        <Button
          size="sm"
          disabled={busy}
          onClick={() => void runAuthorized(() => command("revoke-all"))}
        >
          {t("security.actions.logoutAll")}
        </Button>
        <Button
          size="sm"
          disabled={busy}
          onClick={() =>
            void runAuthorized(async () => {
              setCodes((await command<{ codes: string[] }>("recovery-codes")).codes);
            })
          }
        >
          {t("security.actions.newRecoveryCodes")}
        </Button>
        <Button size="sm" variant="ghost" disabled={busy} onClick={() => void runMapped(() => command("logout"))}>
          {t("security.actions.logout")}
        </Button>
      </div>
      {codes.length > 0 && (
        <div className="ui-card settings-card">
          <p>{t("security.recovery.note")}</p>
          <ul>
            {codes.map((value) => (
              <li key={value}>
                <code>{value}</code>
              </li>
            ))}
          </ul>
          <Button size="sm" variant="ghost" onClick={() => setCodes([])}>
            {t("security.recovery.hide")}
          </Button>
        </div>
      )}
      {error && <p role="alert">{error}</p>}
      {busy && <p role="status">{t("security.processing")}</p>}
    </div>
  );
}
