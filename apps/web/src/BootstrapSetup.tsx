import { useState } from "react";
import type { FormEvent } from "react";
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

export function BootstrapSetup({ status, onRestart }: Props) {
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
        setMessage("서버 연결 정보를 확인했습니다.");
      } else {
        setServerValid(false);
        const mapped: Record<string, SetupFieldError> = {};
        for (const item of result.errors) mapped[item.field] = item;
        setFieldErrors(mapped);
        setError("서버 연결 정보를 확인해 주세요.");
      }
    } catch (failure) {
      setServerValid(false);
      setError(
        failure instanceof Error
          ? failure.message
          : "서버 연결 정보를 확인할 수 없습니다.",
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
      await completeBootstrapConnection(token, bootstrapInput());
      setRestarting(true);
      setMessage("서버 설정을 저장했습니다. 서버를 다시 시작하는 중입니다.");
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
        setError("서버가 다시 시작되기를 기다리는 중입니다. 잠시 후 다시 확인해 주세요.");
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
            : "서버 설정을 저장할 수 없습니다.",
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
          {message || "서버 설정을 저장했습니다. 서버를 다시 시작하는 중입니다."}
        </p>
        {error && (
          <p className="notice" role="alert">
            {error}
          </p>
        )}
        <Button type="button" size="sm" hug disabled={busy} onClick={() => void onRestart()}>
          다시 확인
        </Button>
      </div>
    );
  }

  return (
    <div className="setup-wizard">
      <p role="note">
        아직 설치용 설정 파일이 없습니다. 서버 표준 출력에 표시된 Setup Token과 서버 연결
        정보(PostgreSQL·Redis 개별 필드)를 입력하면 서버가 설치용 YAML을 저장하고 다시
        시작합니다. 이어서 같은 초기 설정 화면에서 소유자 Passkey와 Provider를 설정할 수
        있습니다.
      </p>

      <form className="setup-form" onSubmit={(event) => void handleValidate(event)}>
        <h2>서버 연결 정보</h2>
        <div className="provider-form-row">
          <label htmlFor="bootstrap-token">Setup Token</label>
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
          서버 연결 확인
        </Button>
        {message && <p role="status">{message}</p>}
        {error && (
          <p className="notice" role="alert">
            {error}
          </p>
        )}
      </form>

      <section aria-label="서버 설정 저장">
        <p role="note">
          서버 연결 정보를 확인한 뒤 저장하면 서버가 다시 시작되고 소유자 등록 단계로
          이어집니다.
        </p>
        <Button
          type="button"
          variant="primary"
          size="sm"
          hug
          disabled={busy || !serverValid}
          onClick={() => void handleComplete()}
        >
          설정 저장 및 계속
        </Button>
      </section>
    </div>
  );
}
