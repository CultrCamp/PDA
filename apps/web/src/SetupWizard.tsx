import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import {
  draftFromServer,
  draftToInput,
  emptyConnectionDraft,
  ServerConnectionFields,
} from "./ServerConnectionFields";
import type { ServerConnectionDraft } from "./ServerConnectionFields";
import { validateServerConnection } from "./setupApi";
import type { SetupFieldError, SetupStatus } from "./setupApi";

type Props = {
  status: SetupStatus | null | undefined;
  onRefresh: () => Promise<void>;
};

export function SetupWizard({ status, onRefresh }: Props) {
  const [editingServer, setEditingServer] = useState(false);
  const [draft, setDraft] = useState<ServerConnectionDraft>(() =>
    emptyConnectionDraft("", ""),
  );
  const [fieldErrors, setFieldErrors] = useState<Record<string, SetupFieldError>>({});
  const [serverMessage, setServerMessage] = useState("");
  const [serverError, setServerError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!status || status.completed) return;
    setDraft(draftFromServer(status.server));
  }, [status]);

  if (status === undefined) {
    return <p role="status">서버 설정 상태 확인 중</p>;
  }
  if (status === null) {
    return (
      <div className="setup-wizard">
        <p className="notice" role="alert">
          서버 설정 상태를 확인할 수 없습니다.
        </p>
        <button type="button" onClick={() => void onRefresh()}>
          다시 확인
        </button>
      </div>
    );
  }
  if (status.completed) {
    return (
      <div className="setup-wizard">
        <p role="status">서버 설정이 완료되었습니다.</p>
      </div>
    );
  }

  const serverInfo = status.server;
  const redis = serverInfo.redis;

  function updateDraft(next: ServerConnectionDraft) {
    setDraft(next);
    setServerMessage("");
    setServerError("");
    setFieldErrors({});
  }

  function toggleServerEdit() {
    setEditingServer((current) => {
      const next = !current;
      if (next) {
        setDraft(draftFromServer(serverInfo));
        setServerMessage("");
        setServerError("");
        setFieldErrors({});
      }
      return next;
    });
  }

  async function handleValidate(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setServerError("");
    setServerMessage("");
    setFieldErrors({});
    try {
      const result = await validateServerConnection(draftToInput(draft));
      if (result.valid) {
        setServerMessage("서버 연결 정보를 확인했습니다.");
      } else {
        const mapped: Record<string, SetupFieldError> = {};
        for (const item of result.errors) mapped[item.field] = item;
        setFieldErrors(mapped);
        setServerError("서버 연결 정보를 확인해 주세요.");
      }
    } catch (failure) {
      setServerError(
        failure instanceof Error
          ? failure.message
          : "서버 연결 정보를 확인할 수 없습니다.",
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="setup-wizard">
      <section aria-label="DB/Redis 연결 설정">
        <h2>DB/Redis 연결 설정</h2>
        <p>
          PostgreSQL: {serverInfo.postgres.username}@{serverInfo.postgres.host}:
          {serverInfo.postgres.port}/{serverInfo.postgres.database}
        </p>
        <p>
          Redis: {redis ? `${redis.host}:${redis.port}/${redis.database}` : "미설정"}
        </p>
        <button type="button" onClick={toggleServerEdit}>
          {editingServer ? "서버 연결 변경 취소" : "서버 연결 변경"}
        </button>

        {editingServer && (
          <form className="setup-form" onSubmit={(event) => void handleValidate(event)}>
            <ServerConnectionFields
              draft={draft}
              errors={fieldErrors}
              onChange={updateDraft}
              showServerBasics={false}
            />
            <button type="submit" disabled={busy}>
              서버 연결 확인
            </button>
            {serverMessage && <p role="status">{serverMessage}</p>}
            {serverError && (
              <p className="notice" role="alert">
                {serverError}
              </p>
            )}
          </form>
        )}
      </section>
    </div>
  );
}
