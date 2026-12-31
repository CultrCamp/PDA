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
      return "신뢰된 기기";
    case "untrusted":
      return "임시 세션 (미등록)";
    case "unsupported":
      return "기기 키 미지원";
    case "revoked":
      return "기기 신뢰 해제됨";
    case "missing":
      return "기기 키 없음";
  }
}

export function assuranceLevelLabel(level: number | undefined): string {
  return (level ?? 0) >= 1 ? "보안 수준: 높음" : "보안 수준: 기본";
}

export function stepUpLabel(required: boolean): string {
  return required ? "본인 확인: 필요" : "본인 확인: 완료";
}

export function deviceTrustStateLabel(state: string | null | undefined): string {
  switch (state) {
    case "trusted":
      return "신뢰됨";
    case "expired":
      return "만료됨";
    case "revoked":
      return "폐기됨";
    case "pending":
      return "대기";
    default:
      return "상태 확인 불가";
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
      return "키 상태: 활성";
    case "retired":
    case "grace":
      return "키 상태: 교체됨";
    case "revoked":
      return "키 상태: 폐기됨";
    case "missing":
    case "none":
      return "키 상태: 없음";
    default:
      return "키 상태: 확인 불가";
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
      return "동기화 패스키";
    case "device_bound":
    case "device-bound":
    case "device":
    case "bound":
    case "be0":
    case "be_0":
    case "non_synced":
      return "기기 귀속 패스키";
    default:
      return "종류 확인 불가";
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
  fallback = "기록 없음",
): string {
  const iso = timestampIso(value);
  if (!iso) return fallback;
  try {
    return new Intl.DateTimeFormat("ko-KR", {
      dateStyle: "medium",
      timeStyle: "short",
    }).format(new Date(iso));
  } catch {
    return fallback;
  }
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
        <h2>이 기기</h2>
        <p className="auth-note">{deviceTrustLabel(trustState)}</p>
        <p className="auth-note">{assuranceLevelLabel(deviceStatus?.assuranceLevel)}</p>
        {deviceStatus?.stepUpRequired !== undefined && (
          <p className="auth-note">{stepUpLabel(deviceStatus.stepUpRequired)}</p>
        )}
        {trustState === "unsupported" && (
          <p className="auth-note">
            이 브라우저에서는 기기 신뢰 등록을 사용할 수 없습니다. 임시 세션으로 계속 사용할 수 있습니다.
          </p>
        )}
        {trustState === "revoked" && (
          <p className="auth-note">다시 로그인해 주세요.</p>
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
          이 기기 신뢰 등록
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
        <h2>Passkey 추가</h2>
        <label className="settings-field-row" htmlFor="passkey-name">
          <span>Passkey 이름</span>
          <input
            id="passkey-name"
            value={passkeyName}
            onChange={(event) => setPasskeyName(event.target.value)}
            required
            maxLength={80}
            placeholder="예: iPhone, 노트북"
          />
        </label>
        <Button type="submit" variant="primary" size="sm" disabled={busy}>
          Passkey 추가
        </Button>
      </form>
      <div className="ui-card settings-card">
        <div className="settings-card-head">
          <h2>등록된 기기</h2>
        </div>
        <ul className="auth-list">
          {devices.map((device) => (
            <li key={device.id}>
              <div>
                <span>{device.name}</span>
                <span className="auth-note">
                  {device.client_type} · {deviceTrustStateLabel(device.trust_state)} ·{" "}
                  {assuranceLevelLabel(device.assurance_level)} · 마지막 사용{" "}
                  {formatSecurityTimestamp(device.last_seen_at)} ·{" "}
                  {deviceKeyStateLabel(device.key_state)}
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
                    aria-label="기기 이름"
                    value={renameValue}
                    onChange={(event) => setRenameValue(event.target.value)}
                    maxLength={120}
                    required
                  />
                  <Button type="submit" size="sm" disabled={busy}>
                    저장
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={busy}
                    onClick={() => setRenamingDeviceId(null)}
                  >
                    취소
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
                    이름 변경
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={busy || device.trust_state === "revoked"}
                    onClick={() => void runWithStepUp(() => revokeDevice(device.id))}
                  >
                    기기 폐기
                  </Button>
                </div>
              )}
            </li>
          ))}
        </ul>
      </div>
      <div className="ui-card settings-card">
        <div className="settings-card-head">
          <h2>등록된 Passkey</h2>
          <Button size="sm" variant="ghost" disabled={busy} onClick={() => void inspect()}>
            Passkey·기기·세션 새로고침
          </Button>
        </div>
        <ul className="auth-list">
          {passkeys.map((item) => (
            <li key={item.id}>
              <div>
                <span>{item.label || "Passkey"}</span>
                <span className="auth-note">
                  {passkeySyncKindLabel(item.sync_kind)} · 등록{" "}
                  {formatSecurityTimestamp(item.created_at)} · 최근 사용{" "}
                  {item.last_used_at
                    ? formatSecurityTimestamp(item.last_used_at)
                    : "없음"}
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
                Passkey 삭제
              </Button>
            </li>
          ))}
        </ul>
      </div>
      <div className="ui-card settings-card">
        <h2>세션</h2>
        <ul className="auth-list">
          {sessions.map((item) => (
            <li key={item.id}>
              <span>{item.current ? "현재 세션" : "다른 세션"}</span>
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
                세션 삭제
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
          모든 기기에서 로그아웃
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
          복구 코드 새로 발행
        </Button>
        <Button size="sm" variant="ghost" disabled={busy} onClick={() => void runMapped(() => command("logout"))}>
          로그아웃
        </Button>
      </div>
      {codes.length > 0 && (
        <div className="ui-card settings-card">
          <p>이번에만 표시됩니다. 안전한 별도 장소에 보관하세요. 이전 코드는 무효화되었습니다.</p>
          <ul>
            {codes.map((value) => (
              <li key={value}>
                <code>{value}</code>
              </li>
            ))}
          </ul>
          <Button size="sm" variant="ghost" onClick={() => setCodes([])}>
            코드 숨기기
          </Button>
        </div>
      )}
      {error && <p role="alert">{error}</p>}
      {busy && <p role="status">인증 요청 처리 중</p>}
    </div>
  );
}
