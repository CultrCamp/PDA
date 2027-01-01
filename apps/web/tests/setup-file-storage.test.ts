import assert from "node:assert/strict";
import path from "node:path";
import test, { after } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

type FileStorageInput = {
  adapter_type: "system_file_io";
  root_dir: string;
};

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
  adapterType: "system_file_io";
  rootDir: string;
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
    "SystemFileIOProvider",
    "FileStorageProvider",
  ]) {
    assert.ok(
      !markup.includes(term),
      `${label} must not render internal term "${term}": ${markup.slice(0, 400)}`,
    );
  }
}

test("BootstrapSetup renders the file storage fieldset prefilled from status defaults", () => {
  const html = renderToStaticMarkup(
    React.createElement(BootstrapSetup, {
      status: bootstrapStatus(STORAGE_ROOT),
      onRestart: async () => {},
    }),
  );
  assert.match(html, /<fieldset><legend>파일 저장소<\/legend>/);
  assert.match(html, /<label for="connection-file-storage-root">저장 경로<\/label>/);
  assert.equal(fileStorageRootInput(html), STORAGE_ROOT);
  assertNoInternalTerms(html, "BootstrapSetup");
});

test("FileStorageFields links root errors to the input and alerts file storage errors", () => {
  const html = renderToStaticMarkup(
    React.createElement(FileStorageFields, {
      draft: { adapterType: "system_file_io", rootDir: STORAGE_ROOT },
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
  assert.match(html, /aria-invalid="true"/);
  assert.match(html, /aria-describedby="connection-file-storage-root-error"/);
  assert.match(html, /id="connection-file-storage-root-error"/);
  assert.match(html, /저장 경로를 확인해 주세요\./);
  assert.match(html, /파일 저장소 설정을 확인해 주세요\./);
  assert.match(html, /지원하지 않는 파일 저장소입니다\./);
  assertNoInternalTerms(html, "FileStorageFields");
});

test("FileStorageFields omits error wiring when no errors are present", () => {
  const html = renderToStaticMarkup(
    React.createElement(FileStorageFields, {
      draft: { adapterType: "system_file_io", rootDir: STORAGE_ROOT },
      errors: {},
      onChange: () => {},
    }),
  );
  assert.doesNotMatch(html, /aria-invalid/);
  assert.doesNotMatch(html, /aria-describedby/);
  assert.doesNotMatch(html, /role="alert"/);
});

test("fileStorageDraftToInput maps the draft to the API input", () => {
  assert.deepEqual(
    fileStorageDraftToInput({ adapterType: "system_file_io", rootDir: STORAGE_ROOT }),
    { adapter_type: "system_file_io", root_dir: STORAGE_ROOT },
  );
  assert.deepEqual(
    fileStorageDraftFromStatus(bootstrapStatus(STORAGE_ROOT).defaults),
    { adapterType: "system_file_io", rootDir: STORAGE_ROOT },
  );
});
