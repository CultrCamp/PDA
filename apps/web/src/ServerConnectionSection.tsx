import { useEffect, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import {
  draftFromServer,
  draftToInput,
  emptyConnectionDraft,
  ServerConnectionFields,
} from "./ServerConnectionFields";
import type { ServerConnectionDraft } from "./ServerConnectionFields";
import { validateServerConnection } from "./setupApi";
import type { SetupFieldError, SetupStatus } from "./setupApi";
import { Button } from "./ui/primitives";

export type ServerConnectionForm = {
  editing: boolean;
  draft: ServerConnectionDraft;
  fieldErrors: Record<string, SetupFieldError>;
  valid: boolean;
  message: string;
  error: string;
  busy: boolean;
  toggle: () => void;
  update: (next: ServerConnectionDraft) => void;
  validate: (event: FormEvent) => Promise<void>;
  setFieldErrors: (errors: Record<string, SetupFieldError>) => void;
};

export function useServerConnectionForm(
  server: SetupStatus["server"],
  onDraftChange?: () => void,
): ServerConnectionForm {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState<ServerConnectionDraft>(() =>
    emptyConnectionDraft(server.origin, server.timezone),
  );
  const [fieldErrors, setFieldErrors] = useState<Record<string, SetupFieldError>>({});
  const [valid, setValid] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    setDraft(draftFromServer(server));
  }, [server]);

  function update(next: ServerConnectionDraft) {
    setDraft(next);
    setValid(false);
    setMessage("");
    setError("");
    setFieldErrors({});
    onDraftChange?.();
  }

  function toggle() {
    setEditing((current) => {
      const next = !current;
      if (next) {
        setDraft(draftFromServer(server));
        setValid(false);
        setMessage("");
        setError("");
        setFieldErrors({});
      }
      return next;
    });
  }

  async function validate(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    setMessage("");
    setFieldErrors({});
    try {
      const result = await validateServerConnection(draftToInput(draft));
      if (result.valid) {
        setValid(true);
        setMessage("서버 연결 정보를 확인했습니다.");
      } else {
        setValid(false);
        const mapped: Record<string, SetupFieldError> = {};
        for (const item of result.errors) mapped[item.field] = item;
        setFieldErrors(mapped);
        setError("서버 연결 정보를 확인해 주세요.");
      }
    } catch (failure) {
      setValid(false);
      setError(
        failure instanceof Error
          ? failure.message
          : "서버 연결 정보를 확인할 수 없습니다.",
      );
    } finally {
      setBusy(false);
    }
  }

  return {
    editing,
    draft,
    fieldErrors,
    valid,
    message,
    error,
    busy,
    toggle,
    update,
    validate,
    setFieldErrors,
  };
}

type SectionProps = {
  server: SetupStatus["server"];
  title: string;
  form: ServerConnectionForm;
  showServerBasics?: boolean;
  summaryExtra?: ReactNode;
  disabled?: boolean;
};

export function ServerConnectionSection({
  server,
  title,
  form,
  showServerBasics = true,
  summaryExtra,
  disabled = false,
}: SectionProps) {
  const redis = server.redis;
  return (
    <section aria-label={title}>
      <h2>{title}</h2>
      {summaryExtra}
      <p>
        PostgreSQL: {server.postgres.username}@{server.postgres.host}:
        {server.postgres.port}/{server.postgres.database}
      </p>
      <p>Redis: {redis ? `${redis.host}:${redis.port}/${redis.database}` : "미설정"}</p>
      <Button type="button" size="sm" onClick={form.toggle}>
        {form.editing ? "서버 연결 변경 취소" : "서버 연결 변경"}
      </Button>

      {form.editing && (
        <form className="setup-form" onSubmit={(event) => void form.validate(event)}>
          <ServerConnectionFields
            draft={form.draft}
            errors={form.fieldErrors}
            onChange={form.update}
            showServerBasics={showServerBasics}
          />
          <Button type="submit" variant="primary" size="sm" hug disabled={form.busy || disabled}>
            서버 연결 확인
          </Button>
          {form.message && <p role="status">{form.message}</p>}
          {form.error && (
            <p className="notice" role="alert">
              {form.error}
            </p>
          )}
        </form>
      )}
    </section>
  );
}
