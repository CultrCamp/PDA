import type {
  BootstrapStatus,
  FileStorageInput,
  ServerConnectionInput,
  SetupFieldError,
  SetupStatus,
} from "./setupApi";
import { TimezoneSelect } from "./TimezoneSelect";

export type ServerConnectionDraft = {
  origin: string;
  timezone: string;
  postgresHost: string;
  postgresPort: string;
  postgresDatabase: string;
  postgresUsername: string;
  postgresPassword: string;
  postgresSslmode: string;
  redisEnabled: boolean;
  redisHost: string;
  redisPort: string;
  redisDatabase: string;
  redisUsername: string;
  redisPassword: string;
  redisTls: boolean;
};

const SSL_MODES = ["disable", "allow", "prefer", "require", "verify-ca", "verify-full"];

export function emptyConnectionDraft(
  origin: string,
  timezone: string,
): ServerConnectionDraft {
  return {
    origin,
    timezone,
    postgresHost: "",
    postgresPort: "5432",
    postgresDatabase: "",
    postgresUsername: "",
    postgresPassword: "",
    postgresSslmode: "",
    redisEnabled: false,
    redisHost: "",
    redisPort: "6379",
    redisDatabase: "0",
    redisUsername: "",
    redisPassword: "",
    redisTls: false,
  };
}

export function draftFromServer(
  server: SetupStatus["server"],
): ServerConnectionDraft {
  return {
    origin: server.origin,
    timezone: server.timezone,
    postgresHost: server.postgres.host,
    postgresPort: String(server.postgres.port),
    postgresDatabase: server.postgres.database,
    postgresUsername: server.postgres.username,
    postgresPassword: "",
    postgresSslmode: server.postgres.sslmode ?? "",
    redisEnabled: server.redis !== null,
    redisHost: server.redis?.host ?? "",
    redisPort: String(server.redis?.port ?? 6379),
    redisDatabase: String(server.redis?.database ?? 0),
    redisUsername: server.redis?.username ?? "",
    redisPassword: "",
    redisTls: server.redis?.tls ?? false,
  };
}

export function draftToInput(draft: ServerConnectionDraft): ServerConnectionInput {
  return {
    origin: draft.origin,
    timezone: draft.timezone,
    postgres: {
      host: draft.postgresHost,
      port: Number(draft.postgresPort),
      database: draft.postgresDatabase,
      username: draft.postgresUsername,
      password: draft.postgresPassword === "" ? null : draft.postgresPassword,
      sslmode: draft.postgresSslmode === "" ? null : draft.postgresSslmode,
    },
    redis: draft.redisEnabled
      ? {
          host: draft.redisHost,
          port: Number(draft.redisPort),
          database: Number(draft.redisDatabase),
          username: draft.redisUsername.trim() === "" ? null : draft.redisUsername,
          password: draft.redisPassword === "" ? null : draft.redisPassword,
          tls: draft.redisTls,
        }
      : null,
  };
}

export type FileStorageDraft = {
  adapterType: "system_file_io";
  rootDir: string;
};

export function fileStorageDraftFromStatus(
  defaults: BootstrapStatus["defaults"],
): FileStorageDraft {
  return {
    adapterType: defaults.file_storage.adapter_type,
    rootDir: defaults.file_storage.root_dir,
  };
}

export function fileStorageDraftToInput(draft: FileStorageDraft): FileStorageInput {
  return {
    adapter_type: draft.adapterType,
    root_dir: draft.rootDir,
  };
}

type FileStorageFieldsProps = {
  draft: FileStorageDraft;
  errors: Record<string, SetupFieldError>;
  onChange: (next: FileStorageDraft) => void;
};

export function FileStorageFields({
  draft,
  errors,
  onChange,
}: FileStorageFieldsProps) {
  const rootError = errors["file_storage.root_dir"];
  return (
    <fieldset>
      <legend>파일 저장소</legend>
      {errors["file_storage"] && (
        <p className="notice" role="alert">
          {errors["file_storage"].message}
        </p>
      )}
      {errors["file_storage.adapter_type"] && (
        <p className="notice" role="alert">
          {errors["file_storage.adapter_type"].message}
        </p>
      )}
      <div className="provider-form-row">
        <label htmlFor="connection-file-storage-root">저장 경로</label>
        <input
          id="connection-file-storage-root"
          type="text"
          value={draft.rootDir}
          onChange={(event) =>
            onChange({ ...draft, rootDir: event.target.value })
          }
          aria-invalid={rootError ? true : undefined}
          aria-describedby={
            rootError ? "connection-file-storage-root-error" : undefined
          }
        />
        {rootError && (
          <p
            id="connection-file-storage-root-error"
            className="notice"
            role="alert"
          >
            {rootError.message}
          </p>
        )}
      </div>
    </fieldset>
  );
}

type Props = {
  draft: ServerConnectionDraft;
  errors: Record<string, SetupFieldError>;
  onChange: (next: ServerConnectionDraft) => void;
  showServerBasics?: boolean;
};

export function ServerConnectionFields({
  draft,
  errors,
  onChange,
  showServerBasics = true,
}: Props) {
  function update<K extends keyof ServerConnectionDraft>(
    key: K,
    value: ServerConnectionDraft[K],
  ) {
    onChange({ ...draft, [key]: value });
  }

  function fieldError(field: string) {
    const error = errors[field];
    return error ? (
      <p className="notice" role="alert">
        {error.message}
      </p>
    ) : null;
  }

  return (
    <>
      {showServerBasics && (
        <div className="setup-grid setup-grid-2">
          <div className="provider-form-row">
            <label htmlFor="connection-origin">서버 주소 (HTTPS Origin)</label>
            <input
              id="connection-origin"
              value={draft.origin}
              onChange={(event) => update("origin", event.target.value)}
              required
            />
            {fieldError("origin")}
          </div>
          <div className="provider-form-row">
            <label htmlFor="connection-timezone">시간대</label>
            <TimezoneSelect
              id="connection-timezone"
              value={draft.timezone}
              onChange={(value) => update("timezone", value)}
            />
            {fieldError("timezone")}
          </div>
        </div>
      )}

      <fieldset>
        <legend>PostgreSQL</legend>
        {fieldError("postgres")}
        <div className="setup-grid setup-grid-2">
        <div className="provider-form-row">
          <label htmlFor="connection-postgres-host">PostgreSQL 호스트</label>
          <input
            id="connection-postgres-host"
            value={draft.postgresHost}
            onChange={(event) => update("postgresHost", event.target.value)}
            required
          />
          {fieldError("postgres.host")}
        </div>
        <div className="provider-form-row">
          <label htmlFor="connection-postgres-port">PostgreSQL 포트</label>
          <input
            id="connection-postgres-port"
            type="number"
            min={1}
            max={65535}
            value={draft.postgresPort}
            onChange={(event) => update("postgresPort", event.target.value)}
            required
          />
          {fieldError("postgres.port")}
        </div>
        </div>
        <div className="setup-grid setup-grid-3">
        <div className="provider-form-row">
          <label htmlFor="connection-postgres-database">PostgreSQL 데이터베이스</label>
          <input
            id="connection-postgres-database"
            value={draft.postgresDatabase}
            onChange={(event) => update("postgresDatabase", event.target.value)}
            required
          />
          {fieldError("postgres.database")}
        </div>
        <div className="provider-form-row">
          <label htmlFor="connection-postgres-username">PostgreSQL 사용자</label>
          <input
            id="connection-postgres-username"
            value={draft.postgresUsername}
            onChange={(event) => update("postgresUsername", event.target.value)}
            required
          />
          {fieldError("postgres.username")}
        </div>
        <div className="provider-form-row">
          <label htmlFor="connection-postgres-password">PostgreSQL 비밀번호</label>
          <input
            id="connection-postgres-password"
            type="password"
            autoComplete="off"
            value={draft.postgresPassword}
            placeholder="비밀번호 (없거나 유지하려면 비워 두세요)"
            onChange={(event) => update("postgresPassword", event.target.value)}
          />
          {fieldError("postgres.password")}
        </div>
        </div>
        <div className="provider-form-row">
          <label htmlFor="connection-postgres-sslmode">PostgreSQL SSL 모드</label>
          <select
            id="connection-postgres-sslmode"
            value={draft.postgresSslmode}
            onChange={(event) => update("postgresSslmode", event.target.value)}
          >
            <option value="">기본값</option>
            {SSL_MODES.map((mode) => (
              <option key={mode} value={mode}>
                {mode}
              </option>
            ))}
          </select>
          {fieldError("postgres.sslmode")}
        </div>
      </fieldset>

      <fieldset>
        <legend>Redis</legend>
        {fieldError("redis")}
        <label className="settings-check-row">
          <input
            type="checkbox"
            checked={draft.redisEnabled}
            onChange={(event) => update("redisEnabled", event.target.checked)}
          />
          <span>Redis 사용</span>
        </label>
        {draft.redisEnabled && (
          <>
            <div className="setup-grid setup-grid-3">
            <div className="provider-form-row">
              <label htmlFor="connection-redis-host">Redis 호스트</label>
              <input
                id="connection-redis-host"
                value={draft.redisHost}
                onChange={(event) => update("redisHost", event.target.value)}
                required
              />
              {fieldError("redis.host")}
            </div>
            <div className="provider-form-row">
              <label htmlFor="connection-redis-port">Redis 포트</label>
              <input
                id="connection-redis-port"
                type="number"
                min={1}
                max={65535}
                value={draft.redisPort}
                onChange={(event) => update("redisPort", event.target.value)}
                required
              />
              {fieldError("redis.port")}
            </div>
            <div className="provider-form-row">
              <label htmlFor="connection-redis-database">Redis DB 번호</label>
              <input
                id="connection-redis-database"
                type="number"
                min={0}
                value={draft.redisDatabase}
                onChange={(event) => update("redisDatabase", event.target.value)}
                required
              />
              {fieldError("redis.database")}
            </div>
            </div>
            <div className="setup-grid setup-grid-2">
            <div className="provider-form-row">
              <label htmlFor="connection-redis-username">Redis 사용자</label>
              <input
                id="connection-redis-username"
                value={draft.redisUsername}
                onChange={(event) => update("redisUsername", event.target.value)}
              />
              {fieldError("redis.username")}
            </div>
            <div className="provider-form-row">
              <label htmlFor="connection-redis-password">Redis 비밀번호</label>
              <input
                id="connection-redis-password"
                type="password"
                autoComplete="off"
                value={draft.redisPassword}
                placeholder="비밀번호 (없거나 유지하려면 비워 두세요)"
                onChange={(event) => update("redisPassword", event.target.value)}
              />
              {fieldError("redis.password")}
            </div>
            </div>
            <label className="settings-check-row">
              <input
                type="checkbox"
                checked={draft.redisTls}
                onChange={(event) => update("redisTls", event.target.checked)}
              />
              <span>Redis TLS 사용</span>
            </label>
            {fieldError("redis.tls")}
          </>
        )}
      </fieldset>
    </>
  );
}
