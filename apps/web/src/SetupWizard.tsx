import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import { navigateTo } from "./navigation";
import { ProviderSettings } from "./ProviderSettings";
import type { ProviderList } from "./providersApi";
import {
  completeSetup,
  SetupRequestError,
  validateServerConnection,
} from "./setupApi";
import type {
  ServerConnectionInput,
  SetupFieldError,
  SetupStatus,
} from "./setupApi";

type Props = {
  status: SetupStatus | null | undefined;
  onRefresh: () => Promise<void>;
};

export function SetupWizard({ status, onRefresh }: Props) {
  const [origin, setOrigin] = useState("");
  const [timezone, setTimezone] = useState("");
  const [postgresDsn, setPostgresDsn] = useState("");
  const [redisUrl, setRedisUrl] = useState("");
  const [fieldErrors, setFieldErrors] = useState<Record<string, SetupFieldError>>({});
  const [serverValid, setServerValid] = useState(false);
  const [serverMessage, setServerMessage] = useState("");
  const [serverError, setServerError] = useState("");
  const [providerReady, setProviderReady] = useState(false);
  const [busy, setBusy] = useState(false);
  const [completeError, setCompleteError] = useState("");

  useEffect(() => {
    if (!status || status.completed) return;
    setOrigin(status.server.origin);
    setTimezone(status.server.timezone);
    setProviderReady(status.provider_ready);
  }, [status]);

  if (status === undefined) {
    return <p role="status">초기 설정 상태 확인 중</p>;
  }
  if (status === null) {
    return (
      <div className="setup-wizard">
        <p className="notice" role="alert">
          초기 설정 상태를 확인할 수 없습니다.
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
        <p role="status">
          초기 설정이 완료되었습니다. 설치용 설정 파일({status.config_file})을 서버 배포
          볼륨에 저장했습니다. 파일 내용과 비밀값은 표시하지 않습니다.
        </p>
        <button type="button" onClick={() => navigateTo("/app")}>
          대화로 이동
        </button>
      </div>
    );
  }

  function connectionInput(): ServerConnectionInput {
    return {
      origin,
      timezone,
      postgres_dsn: postgresDsn,
      redis_url: redisUrl.trim() ? redisUrl.trim() : null,
    };
  }

  function updateField(
    setter: (value: string) => void,
    field: string,
  ) {
    return (value: string) => {
      setter(value);
      setServerValid(false);
      setServerMessage("");
      setServerError("");
      setCompleteError("");
      setFieldErrors((current) => {
        if (!(field in current)) return current;
        const next = { ...current };
        delete next[field];
        return next;
      });
    };
  }

  async function handleValidate(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setServerError("");
    setServerMessage("");
    setFieldErrors({});
    try {
      const result = await validateServerConnection(connectionInput());
      if (result.valid) {
        setServerValid(true);
        setServerMessage("서버 연결 정보를 확인했습니다.");
      } else {
        setServerValid(false);
        const mapped: Record<string, SetupFieldError> = {};
        for (const item of result.errors) mapped[item.field] = item;
        setFieldErrors(mapped);
        setServerError("서버 연결 정보를 확인해 주세요.");
      }
    } catch (failure) {
      setServerValid(false);
      setServerError(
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
    setCompleteError("");
    try {
      await completeSetup(connectionInput());
      await onRefresh();
    } catch (failure) {
      if (failure instanceof SetupRequestError) {
        const mapped: Record<string, SetupFieldError> = {};
        for (const item of failure.fields) mapped[item.field] = item;
        setFieldErrors(mapped);
        setCompleteError(failure.message);
        if (failure.status === 409) await onRefresh();
      } else {
        setCompleteError(
          failure instanceof Error
            ? failure.message
            : "초기 설정을 완료할 수 없습니다.",
        );
      }
    } finally {
      setBusy(false);
    }
  }

  function handleProviderList(list: ProviderList) {
    setProviderReady(
      list.items.some(
        (item) => item.enabled && item.capability.last_test_status === "ok",
      ),
    );
  }

  return (
    <div className="setup-wizard">
      <p role="note">
        일회용 토큰으로 등록한 소유자 세션에서 서버 연결 정보와 Provider를 설정한 뒤 설치용
        YAML을 생성합니다. 이 마법사는 .env를 읽거나 쓰지 않습니다.
      </p>

      <form className="setup-form" onSubmit={(event) => void handleValidate(event)}>
        <h2>서버 연결 정보</h2>
        <div className="provider-form-row">
          <label htmlFor="setup-origin">서버 주소 (HTTPS Origin)</label>
          <input
            id="setup-origin"
            value={origin}
            onChange={(event) => updateField(setOrigin, "origin")(event.target.value)}
            required
          />
          {fieldErrors.origin && (
            <p className="notice" role="alert">
              {fieldErrors.origin.message}
            </p>
          )}
        </div>
        <div className="provider-form-row">
          <label htmlFor="setup-timezone">시간대</label>
          <input
            id="setup-timezone"
            value={timezone}
            onChange={(event) => updateField(setTimezone, "timezone")(event.target.value)}
            required
          />
          {fieldErrors.timezone && (
            <p className="notice" role="alert">
              {fieldErrors.timezone.message}
            </p>
          )}
        </div>
        <div className="provider-form-row">
          <label htmlFor="setup-postgres">PostgreSQL 연결 문자열</label>
          <input
            id="setup-postgres"
            type="password"
            autoComplete="off"
            value={postgresDsn}
            placeholder="postgresql://user:password@host:5432/database"
            onChange={(event) =>
              updateField(setPostgresDsn, "postgres_dsn")(event.target.value)
            }
            required
          />
          {fieldErrors.postgres_dsn && (
            <p className="notice" role="alert">
              {fieldErrors.postgres_dsn.message}
            </p>
          )}
        </div>
        <div className="provider-form-row">
          <label htmlFor="setup-redis">Redis 연결 문자열 (선택)</label>
          <input
            id="setup-redis"
            type="password"
            autoComplete="off"
            value={redisUrl}
            placeholder="redis://host:6379/0"
            onChange={(event) => updateField(setRedisUrl, "redis_url")(event.target.value)}
          />
          {fieldErrors.redis_url && (
            <p className="notice" role="alert">
              {fieldErrors.redis_url.message}
            </p>
          )}
        </div>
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

      <section aria-label="Provider 설정">
        <h2>Provider 설정</h2>
        <ProviderSettings onListChange={handleProviderList} />
      </section>

      <section aria-label="설치용 YAML 생성">
        <h2>설치용 YAML 생성</h2>
        <p role="note">
          서버 연결 정보가 확인되고 활성 Provider 중 하나 이상이 마지막 연결·모델 검사를
          통과해야 완료할 수 있습니다.
        </p>
        {!providerReady && (
          <p role="status">
            활성 Provider 중 하나 이상이 마지막 연결·모델 검사를 통과해야 합니다.
          </p>
        )}
        {completeError && (
          <p className="notice" role="alert">
            {completeError}
          </p>
        )}
        <button
          type="button"
          disabled={busy || !serverValid || !providerReady}
          onClick={() => void handleComplete()}
        >
          설치용 YAML 생성
        </button>
        <button type="button" onClick={() => navigateTo("/app")}>
          대화로 이동
        </button>
      </section>
    </div>
  );
}
