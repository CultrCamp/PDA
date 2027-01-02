import assert from "node:assert/strict";
import path from "node:path";
import test, { after } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

type SystemFileIOInput = {
  adapter_type: "system_file_io";
  root_dir: string;
};

type S3CompatibleInput = {
  adapter_type: "s3_compatible";
  endpoint: string;
  region: string;
  bucket: string;
  prefix: string;
  access_key_id: string;
  secret_access_key: string;
  path_style: boolean;
};

type FileStorageInput = SystemFileIOInput | S3CompatibleInput;

type BootstrapStatus = {
  required: boolean;
  schema_version: number;
  config_file: string;
  defaults: {
    origin: string;
    timezone: string;
    auth_mode: "enforce" | "disabled";
    file_storage: FileStorageInput;
  };
};

type SetupFieldError = { field: string; code: string; message: string };

type FileStorageDraft = {
  adapterType: "system_file_io" | "s3_compatible";
  rootDir: string;
  endpoint: string;
  region: string;
  bucket: string;
  prefix: string;
  accessKeyId: string;
  secretAccessKey: string;
  pathStyle: boolean;
};

type BootstrapSetupComponent = (props: {
  status: BootstrapStatus;
  onRestart: () => Promise<void>;
}) => React.ReactNode;

type FileStorageFieldsComponent = (props: {
  draft: FileStorageDraft;
  errors: Record<string, SetupFieldError>;
  onChange: (next: FileStorageDraft) => void;
}) => React.ReactNode;

const vite = await createServer({
  configFile: false,
  root: path.resolve(import.meta.dirname, ".."),
  logLevel: "error",
  server: { middlewareMode: true, watch: null, ws: false, hmr: false },
  optimizeDeps: { disabled: true, noDiscovery: true, include: [] },
});

after(async () => {
  await vite.close();
});

const { BootstrapSetup } = (await vite.ssrLoadModule("/src/BootstrapSetup.tsx")) as {
  BootstrapSetup: BootstrapSetupComponent;
};

const { FileStorageFields, fileStorageDraftFromStatus, fileStorageDraftToInput } =
  (await vite.ssrLoadModule("/src/ServerConnectionFields.tsx")) as {
    FileStorageFields: FileStorageFieldsComponent;
    fileStorageDraftFromStatus: (
      defaults: BootstrapStatus["defaults"],
    ) => FileStorageDraft;
    fileStorageDraftToInput: (draft: FileStorageDraft) => FileStorageInput;
  };

const STORAGE_ROOT = "/var/lib/pda/files";

const S3_INPUT: S3CompatibleInput = {
  adapter_type: "s3_compatible",
  endpoint: "https://s3.example.test",
  region: "ap-northeast-2",
  bucket: "pda-files",
  prefix: "pda",
  access_key_id: "access-key",
  secret_access_key: "secret-key",
  path_style: true,
};

function bootstrapStatus(rootDir: string): BootstrapStatus {
  return {
    required: true,
    schema_version: 1,
    config_file: "config.yaml",
    defaults: {
      origin: "https://localhost:9444",
      timezone: "Asia/Seoul",
      auth_mode: "enforce",
      file_storage: {
        adapter_type: "system_file_io",
        root_dir: rootDir,
      },
    },
  };
}

function systemDraft(rootDir: string): FileStorageDraft {
  return {
    adapterType: "system_file_io",
    rootDir,
    endpoint: "",
    region: "us-east-1",
    bucket: "",
    prefix: "pda",
    accessKeyId: "",
    secretAccessKey: "",
    pathStyle: false,
  };
}

function s3Draft(overrides: Partial<FileStorageDraft> = {}): FileStorageDraft {
  return {
    adapterType: "s3_compatible",
    rootDir: "",
    endpoint: S3_INPUT.endpoint,
    region: S3_INPUT.region,
    bucket: S3_INPUT.bucket,
    prefix: S3_INPUT.prefix,
    accessKeyId: S3_INPUT.access_key_id,
    secretAccessKey: S3_INPUT.secret_access_key,
    pathStyle: S3_INPUT.path_style,
    ...overrides,
  };
}

function inputTag(html: string, id: string): string | null {
  const tag = new RegExp(`<(?:input|select)[^>]*id="${id}"[^>]*>`).exec(html);
  return tag ? tag[0] : null;
}

function fileStorageRootInput(html: string): string | null {
  const input = /<input[^>]*id="connection-file-storage-root"[^>]*>/.exec(html);
  if (!input) return null;
  const value = /value="([^"]*)"/.exec(input[0]);
  return value ? value[1] : null;
}

function assertNoInternalTerms(markup: string, label: string) {
  for (const term of [
    "adapter_type",
    "root_dir",
    "allow_private_network",
    "SystemFileIOProvider",
    "S3CompatibleProvider",
    "FileStorageProvider",
  ]) {
    assert.ok(
      !markup.includes(term),
      `${label} must not render internal term "${term}": ${markup.slice(0, 400)}`,
    );
  }
}

function assertFieldErrorWiring(html: string, inputId: string) {
  const tag = inputTag(html, inputId);
  assert.ok(tag, `expected element with id "${inputId}": ${html.slice(0, 400)}`);
  assert.match(tag, /aria-invalid="true"/, `${inputId} must set aria-invalid`);
  assert.match(
    tag,
    new RegExp(`aria-describedby="${inputId}-error"`),
    `${inputId} must reference its error element`,
  );
  assert.ok(
    html.includes(`id="${inputId}-error"`),
    `${inputId} error element must be rendered`,
  );
}

test("BootstrapSetup defaults to system file I/O with the root prefilled and S3 inputs hidden", () => {
  const html = renderToStaticMarkup(
    React.createElement(BootstrapSetup, {
      status: bootstrapStatus(STORAGE_ROOT),
      onRestart: async () => {},
    }),
  );
  assert.match(html, /<fieldset><legend>파일 저장소<\/legend>/);
  assert.match(html, /<label for="connection-file-storage-adapter">저장소 종류<\/label>/);
  assert.match(html, /<option value="system_file_io" selected="">시스템 파일 I\/O<\/option>/);
  assert.doesNotMatch(html, /<option value="s3_compatible" selected=""/);
  assert.match(html, /<label for="connection-file-storage-root">저장 경로<\/label>/);
  assert.equal(fileStorageRootInput(html), STORAGE_ROOT);
  for (const id of [
    "connection-file-storage-endpoint",
    "connection-file-storage-region",
    "connection-file-storage-bucket",
    "connection-file-storage-prefix",
    "connection-file-storage-access-key-id",
    "connection-file-storage-secret-access-key",
    "connection-file-storage-path-style",
  ]) {
    assert.equal(inputTag(html, id), null, `${id} must be hidden for system_file_io`);
  }
  assertNoInternalTerms(html, "BootstrapSetup");
});

test("FileStorageFields links root errors to the input and alerts file storage errors", () => {
  const html = renderToStaticMarkup(
    React.createElement(FileStorageFields, {
      draft: systemDraft(STORAGE_ROOT),
      errors: {
        "file_storage.root_dir": {
          field: "file_storage.root_dir",
          code: "invalid_root_dir",
          message: "저장 경로를 확인해 주세요.",
        },
        "file_storage": {
          field: "file_storage",
          code: "invalid_file_storage",
          message: "파일 저장소 설정을 확인해 주세요.",
        },
        "file_storage.adapter_type": {
          field: "file_storage.adapter_type",
          code: "unsupported_file_storage",
          message: "지원하지 않는 파일 저장소입니다.",
        },
      },
      onChange: () => {},
    }),
  );
  assertFieldErrorWiring(html, "connection-file-storage-root");
  assertFieldErrorWiring(html, "connection-file-storage-adapter");
  assert.match(html, /id="connection-file-storage-root-error"/);
  assert.match(html, /저장 경로를 확인해 주세요\./);
  assert.match(html, /파일 저장소 설정을 확인해 주세요\./);
  assert.match(html, /지원하지 않는 파일 저장소입니다\./);
  assertNoInternalTerms(html, "FileStorageFields");
});

test("FileStorageFields omits error wiring when no errors are present", () => {
  for (const draft of [systemDraft(STORAGE_ROOT), s3Draft()]) {
    const html = renderToStaticMarkup(
      React.createElement(FileStorageFields, {
        draft,
        errors: {},
        onChange: () => {},
      }),
    );
    assert.doesNotMatch(html, /aria-invalid/);
    assert.doesNotMatch(html, /aria-describedby/);
    assert.doesNotMatch(html, /role="alert"/);
  }
});

test("FileStorageFields renders S3 inputs, hides root, and keeps the secret empty and masked", () => {
  const html = renderToStaticMarkup(
    React.createElement(FileStorageFields, {
      draft: s3Draft({ secretAccessKey: "" }),
      errors: {},
      onChange: () => {},
    }),
  );
  assert.equal(fileStorageRootInput(html), null);
  assert.match(html, /<label for="connection-file-storage-adapter">저장소 종류<\/label>/);
  assert.match(html, /<option value="s3_compatible" selected="">S3 호환<\/option>/);
  assert.match(html, /<label for="connection-file-storage-endpoint">엔드포인트<\/label>/);
  assert.match(html, /<label for="connection-file-storage-region">리전<\/label>/);
  assert.match(html, /<label for="connection-file-storage-bucket">버킷<\/label>/);
  assert.match(html, /<label for="connection-file-storage-prefix">접두사<\/label>/);
  assert.match(html, /<label for="connection-file-storage-access-key-id">액세스 키 ID<\/label>/);
  assert.match(
    html,
    /<label for="connection-file-storage-secret-access-key">시크릿 액세스 키<\/label>/,
  );
  assert.match(html, /<span>경로 방식 주소 사용<\/span>/);
  assert.match(html, /id="connection-file-storage-path-style"[^>]*type="checkbox"/);

  const secretTag = inputTag(html, "connection-file-storage-secret-access-key");
  assert.ok(secretTag);
  assert.match(secretTag, /type="password"/);
  assert.match(secretTag, /autoComplete="off"/i);
  assert.match(secretTag, /value=""/);
  assert.ok(!secretTag.includes(S3_INPUT.secret_access_key));

  assert.match(
    inputTag(html, "connection-file-storage-access-key-id") ?? "",
    /autoComplete="off"/i,
  );
  assert.doesNotMatch(
    html,
    /allow_private_network|allowlist|private[-_ ]network|skip_tls|verify_ssl|tls_verify/i,
  );
  assertNoInternalTerms(html, "FileStorageFields");
});

test("FileStorageFields wires S3 and adapter field errors to their inputs", () => {
  const errors: Record<string, SetupFieldError> = {
    "file_storage": {
      field: "file_storage",
      code: "file_storage_unreachable",
      message: "파일 저장소에 연결할 수 없습니다.",
    },
    "file_storage.adapter_type": {
      field: "file_storage.adapter_type",
      code: "invalid_file_storage_config",
      message: "파일 저장소 설정을 확인해 주세요.",
    },
    "file_storage.endpoint": {
      field: "file_storage.endpoint",
      code: "invalid_file_storage_config",
      message: "엔드포인트를 확인해 주세요.",
    },
    "file_storage.bucket": {
      field: "file_storage.bucket",
      code: "invalid_file_storage_config",
      message: "버킷을 확인해 주세요.",
    },
    "file_storage.access_key_id": {
      field: "file_storage.access_key_id",
      code: "invalid_file_storage_config",
      message: "액세스 키 ID를 확인해 주세요.",
    },
    "file_storage.secret_access_key": {
      field: "file_storage.secret_access_key",
      code: "invalid_file_storage_config",
      message: "시크릿 액세스 키를 확인해 주세요.",
    },
  };
  const html = renderToStaticMarkup(
    React.createElement(FileStorageFields, {
      draft: s3Draft(),
      errors,
      onChange: () => {},
    }),
  );
  assertFieldErrorWiring(html, "connection-file-storage-adapter");
  assertFieldErrorWiring(html, "connection-file-storage-endpoint");
  assertFieldErrorWiring(html, "connection-file-storage-bucket");
  assertFieldErrorWiring(html, "connection-file-storage-access-key-id");
  assertFieldErrorWiring(html, "connection-file-storage-secret-access-key");
  assert.match(html, /role="alert">파일 저장소에 연결할 수 없습니다\./);
  assert.match(html, /엔드포인트를 확인해 주세요\./);
  assert.match(html, /버킷을 확인해 주세요\./);
  assert.match(html, /액세스 키 ID를 확인해 주세요\./);
  assert.match(html, /시크릿 액세스 키를 확인해 주세요\./);
  assertNoInternalTerms(html, "FileStorageFields");
});

test("fileStorageDraftToInput maps both adapters to the API input", () => {
  assert.deepEqual(
    fileStorageDraftToInput(systemDraft(STORAGE_ROOT)),
    { adapter_type: "system_file_io", root_dir: STORAGE_ROOT },
  );
  assert.deepEqual(fileStorageDraftToInput(s3Draft()), S3_INPUT);
});

test("fileStorageDraftFromStatus initializes both adapters without copying secrets", () => {
  const systemStatus = bootstrapStatus(STORAGE_ROOT);
  assert.deepEqual(fileStorageDraftFromStatus(systemStatus.defaults), systemDraft(STORAGE_ROOT));

  const s3StorageWithSecret = {
    ...S3_INPUT,
    secret_access_key: "must-not-be-copied",
  };
  const s3Status: BootstrapStatus = {
    ...systemStatus,
    defaults: {
      ...systemStatus.defaults,
      file_storage: s3StorageWithSecret,
    },
  };
  const draft = fileStorageDraftFromStatus(s3Status.defaults);
  assert.deepEqual(draft, {
    adapterType: "s3_compatible",
    rootDir: "",
    endpoint: "",
    region: "us-east-1",
    bucket: "",
    prefix: "pda",
    accessKeyId: "",
    secretAccessKey: "",
    pathStyle: false,
  });
  assert.equal(draft.secretAccessKey, "");
});
