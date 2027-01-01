import { PROJECT_ENTRIES } from "./entries/project.ts";
import { SERVER_RUNTIME_ENTRIES } from "./entries/serverRuntime.ts";
import { WEB_RUNTIME_ENTRIES } from "./entries/webRuntime.ts";
import type { LicenseExclusion, LicenseManifest } from "./types.ts";

export { LICENSE_CATEGORY_LABELS, LICENSE_CATEGORY_ORDER } from "./types.ts";
export type {
  LicenseCategory,
  LicenseEntry,
  LicenseExclusion,
  LicenseManifest,
  LicenseValidationResult,
} from "./types.ts";
export { validateLicenseManifest } from "./validation.ts";

const DEV_DEPENDENCY_REASON = "개발 전용 의존성 (배포 산출물 미포함)";

// Union of direct devDependencies in apps/web/package.json and
// packages/live2d-adapter/package.json.
const DEV_DEPENDENCY_NAMES: readonly (readonly [string, string])[] =
  Object.freeze([
    ["dev-playwright-test", "@playwright/test"],
    ["dev-types-node", "@types/node"],
    ["dev-types-react", "@types/react"],
    ["dev-types-react-dom", "@types/react-dom"],
    ["dev-vitejs-plugin-react", "@vitejs/plugin-react"],
    ["dev-oxlint", "oxlint"],
    ["dev-typescript", "typescript"],
    ["dev-vite", "vite"],
  ]);

const DEV_DEPENDENCY_EXCLUSIONS: readonly LicenseExclusion[] = Object.freeze(
  DEV_DEPENDENCY_NAMES.map(([id, name]) =>
    Object.freeze({ id, name, reason: DEV_DEPENDENCY_REASON }),
  ),
);

export const PYTHON_DEV_DEPENDENCY_REASON =
  "개발 전용 Python 의존성 (서버 배포 산출물 미포함)";

// Runtime packages that are present in uv.lock only for the Python dev
// dependency group (direct or transitive through pytest/fakeredis/ruff/ty).
const PYTHON_DEV_DEPENDENCY_NAMES: readonly (readonly [string, string])[] =
  Object.freeze([
    ["dev-python-colorama", "colorama"],
    ["dev-python-fakeredis", "fakeredis"],
    ["dev-python-iniconfig", "iniconfig"],
    ["dev-python-pluggy", "pluggy"],
    ["dev-python-pytest", "pytest"],
    ["dev-python-ruff", "ruff"],
    ["dev-python-sortedcontainers", "sortedcontainers"],
    ["dev-python-ty", "ty"],
  ]);

const PYTHON_DEV_DEPENDENCY_EXCLUSIONS: readonly LicenseExclusion[] =
  Object.freeze(
    PYTHON_DEV_DEPENDENCY_NAMES.map(([id, name]) =>
      Object.freeze({ id, name, reason: PYTHON_DEV_DEPENDENCY_REASON }),
    ),
  );

// uv.lock entries that are only selected on platforms other than the Linux
// server target and therefore never ship in the server container.
export const PLATFORM_EXCLUSIONS: readonly LicenseExclusion[] = Object.freeze([
  Object.freeze({
    id: "platform-pywin32",
    name: "pywin32",
    reason:
      "Windows 전용 플랫폼 조건부 의존성 (서버 배포 대상 Linux에서는 설치·포함되지 않음)",
  }),
  Object.freeze({
    id: "platform-httpx2-jsfetch",
    name: "httpx2-jsfetch",
    reason:
      "Emscripten 전용 플랫폼 조건부 의존성 (서버 배포 대상 Linux에서는 설치·포함되지 않음)",
  }),
]);

const OTHER_EXCLUSIONS: readonly LicenseExclusion[] = Object.freeze([
  Object.freeze({
    id: "excluded-user-character-packs",
    name: "사용자 제공 캐릭터팩",
    reason:
      "사용자가 등록한 자산은 등록·편집 화면에서 출처와 라이선스를 표시합니다.",
  }),
  Object.freeze({
    id: "excluded-custom-color-schemes",
    name: "사용자 정의 컬러 스킴",
    reason:
      "사용자가 등록한 컬러 스킴은 설정 화면에서 출처와 라이선스를 표시합니다.",
  }),
  Object.freeze({
    id: "excluded-test-assets",
    name: "테스트 전용 합성 자산",
    reason: "테스트에서만 사용하며 배포 산출물에 포함되지 않습니다.",
  }),
]);

const EXCLUSIONS: readonly LicenseExclusion[] = Object.freeze([
  ...DEV_DEPENDENCY_EXCLUSIONS,
  ...PYTHON_DEV_DEPENDENCY_EXCLUSIONS,
  ...PLATFORM_EXCLUSIONS,
  ...OTHER_EXCLUSIONS,
]);

export const LICENSE_MANIFEST: LicenseManifest = Object.freeze({
  schemaVersion: 1,
  updatedAt: "2027-01-02",
  entries: Object.freeze([
    ...PROJECT_ENTRIES,
    ...WEB_RUNTIME_ENTRIES,
    ...SERVER_RUNTIME_ENTRIES,
  ]),
  excluded: EXCLUSIONS,
});
