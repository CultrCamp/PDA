import { useCallback, useEffect, useState } from "react";
import {
  authErrorCode,
  command,
  deviceTrustErrorMessage,
  passkey,
  registerTrustedDevice,
} from "./authApi";
import { getDeviceKeyState, isDeviceKeySupported } from "./deviceKey.ts";
import { useCommandAction } from "./useCommandAction";
import { Button } from "./ui/primitives";

type Item = { id: string; label?: string; current?: boolean };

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

export interface SecuritySettingsProps {
  /** Called after any change so the auth gate can refresh the session status. */
  readonly onChanged: () => Promise<void>;
  readonly deviceStatus?: DeviceTrustStatus;
  readonly deviceKeySupported?: boolean;
}

/** Passkey, session and recovery-code management (`/settings/security`). */
export function SecuritySettings({
  onChanged,
  deviceStatus,
  deviceKeySupported = isDeviceKeySupported(),
}: SecuritySettingsProps) {
  const [passkeyName, setPasskeyName] = useState("");
  const [codes, setCodes] = useState<string[]>([]);
  const [sessions, setSessions] = useState<Item[]>([]);
  const [devices, setDevices] = useState<Item[]>([]);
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
    const [sessionList, deviceList] = await Promise.all([
      command<{ items: Item[] }>("sessions"),
      command<{ items: Item[] }>("credentials"),
    ]);
    setSessions(sessionList.items);
    setDevices(deviceList.items);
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

  function passkeyLabel(): string | undefined {
    const value = passkeyName.trim();
    return value === "" ? undefined : value;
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
          <h2>등록된 Passkey</h2>
          <Button size="sm" variant="ghost" disabled={busy} onClick={() => void inspect()}>
            Passkey·세션 새로고침
          </Button>
        </div>
        <ul className="auth-list">
          {devices.map((item) => (
            <li key={item.id}>
              <span>{item.label}</span>
              <Button
                size="sm"
                variant="ghost"
                disabled={busy || devices.length < 2}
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
