import { useI18n } from "./i18n/store.ts";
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

export type FileStorageAdapterType = "system_file_io" | "s3_compatible";

export type FileStorageDraft = {
  adapterType: FileStorageAdapterType;
  rootDir: string;
  endpoint: string;
  region: string;
  bucket: string;
  prefix: string;
  accessKeyId: string;
  secretAccessKey: string;
  pathStyle: boolean;
};

export function fileStorageDraftFromStatus(
  defaults: BootstrapStatus["defaults"],
): FileStorageDraft {
  const storage = (defaults as { file_storage?: FileStorageInput }).file_storage;
  return {
    adapterType: storage?.adapter_type ?? "system_file_io",
    rootDir: storage?.adapter_type === "system_file_io" ? storage.root_dir : "",
    endpoint: "",
    region: "us-east-1",
    bucket: "",
    prefix: "pda",
    accessKeyId: "",
    secretAccessKey: "",
    pathStyle: false,
  };
}

export function fileStorageDraftToInput(draft: FileStorageDraft): FileStorageInput {
  if (draft.adapterType === "s3_compatible") {
    return {
      adapter_type: "s3_compatible",
      endpoint: draft.endpoint,
      region: draft.region,
      bucket: draft.bucket,
      prefix: draft.prefix,
      access_key_id: draft.accessKeyId,
      secret_access_key: draft.secretAccessKey,
      path_style: draft.pathStyle,
    };
  }
  return {
    adapter_type: "system_file_io",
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
  const { t } = useI18n();

  function update<K extends keyof FileStorageDraft>(
    key: K,
    value: FileStorageDraft[K],
  ) {
    onChange({ ...draft, [key]: value });
  }

  function fieldError(field: string, inputId: string) {
    const error = errors[field];
    return error ? (
      <p id={`${inputId}-error`} className="notice" role="alert">
        {error.message}
      </p>
    ) : null;
  }

  function invalidProps(field: string, inputId: string) {
    return errors[field]
      ? { "aria-invalid": true, "aria-describedby": `${inputId}-error` }
      : {};
  }

  const adapterError = errors["file_storage.adapter_type"];
  return (
    <fieldset>
      <legend>{t("setup.fileStorage.legend")}</legend>
      {errors["file_storage"] && (
        <p className="notice" role="alert">
          {errors["file_storage"].message}
        </p>
      )}
      <div className="provider-form-row">
        <label htmlFor="connection-file-storage-adapter">{t("setup.fileStorage.adapter")}</label>
        <select
          id="connection-file-storage-adapter"
          value={draft.adapterType}
          onChange={(event) =>
            update("adapterType", event.target.value as FileStorageAdapterType)
          }
          aria-invalid={adapterError ? true : undefined}
          aria-describedby={
            adapterError ? "connection-file-storage-adapter-error" : undefined
          }
        >
          <option value="system_file_io">{t("setup.fileStorage.adapterSystem")}</option>
          <option value="s3_compatible">{t("setup.fileStorage.adapterS3")}</option>
        </select>
        {fieldError("file_storage.adapter_type", "connection-file-storage-adapter")}
      </div>
      {draft.adapterType === "system_file_io" ? (
        <div className="provider-form-row">
          <label htmlFor="connection-file-storage-root">{t("setup.fileStorage.rootDir")}</label>
          <input
            id="connection-file-storage-root"
            type="text"
            value={draft.rootDir}
            onChange={(event) => update("rootDir", event.target.value)}
            {...invalidProps("file_storage.root_dir", "connection-file-storage-root")}
          />
          {fieldError("file_storage.root_dir", "connection-file-storage-root")}
        </div>
      ) : (
        <>
          <div className="provider-form-row">
            <label htmlFor="connection-file-storage-endpoint">{t("setup.fileStorage.endpoint")}</label>
            <input
              id="connection-file-storage-endpoint"
              type="text"
              value={draft.endpoint}
              onChange={(event) => update("endpoint", event.target.value)}
              {...invalidProps("file_storage.endpoint", "connection-file-storage-endpoint")}
            />
            {fieldError("file_storage.endpoint", "connection-file-storage-endpoint")}
          </div>
          <div className="provider-form-row">
            <label htmlFor="connection-file-storage-region">{t("setup.fileStorage.region")}</label>
            <input
              id="connection-file-storage-region"
              type="text"
              value={draft.region}
              onChange={(event) => update("region", event.target.value)}
              {...invalidProps("file_storage.region", "connection-file-storage-region")}
            />
            {fieldError("file_storage.region", "connection-file-storage-region")}
          </div>
          <div className="provider-form-row">
            <label htmlFor="connection-file-storage-bucket">{t("setup.fileStorage.bucket")}</label>
            <input
              id="connection-file-storage-bucket"
              type="text"
              value={draft.bucket}
              onChange={(event) => update("bucket", event.target.value)}
              {...invalidProps("file_storage.bucket", "connection-file-storage-bucket")}
            />
            {fieldError("file_storage.bucket", "connection-file-storage-bucket")}
          </div>
          <div className="provider-form-row">
            <label htmlFor="connection-file-storage-prefix">{t("setup.fileStorage.prefix")}</label>
            <input
              id="connection-file-storage-prefix"
              type="text"
              value={draft.prefix}
              onChange={(event) => update("prefix", event.target.value)}
              {...invalidProps("file_storage.prefix", "connection-file-storage-prefix")}
            />
            {fieldError("file_storage.prefix", "connection-file-storage-prefix")}
          </div>
          <div className="provider-form-row">
            <label htmlFor="connection-file-storage-access-key-id">{t("setup.fileStorage.accessKeyId")}</label>
            <input
              id="connection-file-storage-access-key-id"
              type="text"
              autoComplete="off"
              value={draft.accessKeyId}
              onChange={(event) => update("accessKeyId", event.target.value)}
              {...invalidProps(
                "file_storage.access_key_id",
                "connection-file-storage-access-key-id",
              )}
            />
            {fieldError(
              "file_storage.access_key_id",
              "connection-file-storage-access-key-id",
            )}
          </div>
          <div className="provider-form-row">
            <label htmlFor="connection-file-storage-secret-access-key">
              {t("setup.fileStorage.secretAccessKey")}
            </label>
            <input
              id="connection-file-storage-secret-access-key"
              type="password"
              autoComplete="off"
              value={draft.secretAccessKey}
              onChange={(event) => update("secretAccessKey", event.target.value)}
              {...invalidProps(
                "file_storage.secret_access_key",
                "connection-file-storage-secret-access-key",
              )}
            />
            {fieldError(
              "file_storage.secret_access_key",
              "connection-file-storage-secret-access-key",
            )}
          </div>
          <div className="provider-form-row">
            <label className="settings-check-row">
              <input
                id="connection-file-storage-path-style"
                type="checkbox"
                checked={draft.pathStyle}
                onChange={(event) => update("pathStyle", event.target.checked)}
                {...invalidProps(
                  "file_storage.path_style",
                  "connection-file-storage-path-style",
                )}
              />
              <span>{t("setup.fileStorage.pathStyle")}</span>
            </label>
            {fieldError(
              "file_storage.path_style",
              "connection-file-storage-path-style",
            )}
          </div>
        </>
      )}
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
  const { t } = useI18n();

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
            <label htmlFor="connection-origin">{t("setup.connection.origin")}</label>
            <input
              id="connection-origin"
              value={draft.origin}
              onChange={(event) => update("origin", event.target.value)}
              required
            />
            {fieldError("origin")}
          </div>
          <div className="provider-form-row">
            <label htmlFor="connection-timezone">{t("setup.connection.timezone")}</label>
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
          <label htmlFor="connection-postgres-host">{t("setup.connection.postgresHost")}</label>
          <input
            id="connection-postgres-host"
            value={draft.postgresHost}
            onChange={(event) => update("postgresHost", event.target.value)}
            required
          />
          {fieldError("postgres.host")}
        </div>
        <div className="provider-form-row">
          <label htmlFor="connection-postgres-port">{t("setup.connection.postgresPort")}</label>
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
          <label htmlFor="connection-postgres-database">{t("setup.connection.postgresDatabase")}</label>
          <input
            id="connection-postgres-database"
            value={draft.postgresDatabase}
            onChange={(event) => update("postgresDatabase", event.target.value)}
            required
          />
          {fieldError("postgres.database")}
        </div>
        <div className="provider-form-row">
          <label htmlFor="connection-postgres-username">{t("setup.connection.postgresUsername")}</label>
          <input
            id="connection-postgres-username"
            value={draft.postgresUsername}
            onChange={(event) => update("postgresUsername", event.target.value)}
            required
          />
          {fieldError("postgres.username")}
        </div>
        <div className="provider-form-row">
          <label htmlFor="connection-postgres-password">{t("setup.connection.postgresPassword")}</label>
          <input
            id="connection-postgres-password"
            type="password"
            autoComplete="off"
            value={draft.postgresPassword}
            placeholder={t("setup.connection.passwordPlaceholder")}
            onChange={(event) => update("postgresPassword", event.target.value)}
          />
          {fieldError("postgres.password")}
        </div>
        </div>
        <div className="provider-form-row">
          <label htmlFor="connection-postgres-sslmode">{t("setup.connection.postgresSslmode")}</label>
          <select
            id="connection-postgres-sslmode"
            value={draft.postgresSslmode}
            onChange={(event) => update("postgresSslmode", event.target.value)}
          >
            <option value="">{t("setup.connection.defaultOption")}</option>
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
          <span>{t("setup.connection.redisEnabled")}</span>
        </label>
        {draft.redisEnabled && (
          <>
            <div className="setup-grid setup-grid-3">
            <div className="provider-form-row">
              <label htmlFor="connection-redis-host">{t("setup.connection.redisHost")}</label>
              <input
                id="connection-redis-host"
                value={draft.redisHost}
                onChange={(event) => update("redisHost", event.target.value)}
                required
              />
              {fieldError("redis.host")}
            </div>
            <div className="provider-form-row">
              <label htmlFor="connection-redis-port">{t("setup.connection.redisPort")}</label>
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
              <label htmlFor="connection-redis-database">{t("setup.connection.redisDatabase")}</label>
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
              <label htmlFor="connection-redis-username">{t("setup.connection.redisUsername")}</label>
              <input
                id="connection-redis-username"
                value={draft.redisUsername}
                onChange={(event) => update("redisUsername", event.target.value)}
              />
              {fieldError("redis.username")}
            </div>
            <div className="provider-form-row">
              <label htmlFor="connection-redis-password">{t("setup.connection.redisPassword")}</label>
              <input
                id="connection-redis-password"
                type="password"
                autoComplete="off"
                value={draft.redisPassword}
                placeholder={t("setup.connection.passwordPlaceholder")}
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
              <span>{t("setup.connection.redisTls")}</span>
            </label>
            {fieldError("redis.tls")}
          </>
        )}
      </fieldset>
    </>
  );
}
