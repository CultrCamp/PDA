import { useCallback, useEffect, useState } from "react";
import { command, passkey } from "./authApi";
import { Button } from "./ui/primitives";

type Item = { id: string; label?: string; current?: boolean };

export interface SecuritySettingsProps {
  /** Called after any change so the auth gate can refresh the session status. */
  readonly onChanged: () => Promise<void>;
}

/** Passkey, session and recovery-code management (`/settings/security`). */
export function SecuritySettings({ onChanged }: SecuritySettingsProps) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [passkeyName, setPasskeyName] = useState("");
  const [codes, setCodes] = useState<string[]>([]);
  const [sessions, setSessions] = useState<Item[]>([]);
  const [devices, setDevices] = useState<Item[]>([]);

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

  async function run(work: () => Promise<unknown>) {
    setBusy(true);
    setError("");
    try {
      await work();
      await inspect().catch(() => {});
      await onChanged();
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "요청을 처리할 수 없습니다.");
    } finally {
      setBusy(false);
    }
  }

  async function runAuthorized(work: () => Promise<unknown>) {
    await run(async () => {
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
        <label htmlFor="passkey-name">Passkey 이름</label>
        <input
          id="passkey-name"
          value={passkeyName}
          onChange={(event) => setPasskeyName(event.target.value)}
          required
          maxLength={80}
          placeholder="예: iPhone, 노트북"
        />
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
        <Button size="sm" variant="ghost" disabled={busy} onClick={() => void run(() => command("logout"))}>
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
