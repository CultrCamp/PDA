import { t } from "../i18n/store.ts";
import { BUNDLED_CHARACTER_ENTRIES } from "./entries/bundledCharacters.ts";
import { COLOR_SCHEME_ENTRIES } from "./entries/colorSchemes.ts";
import { PROJECT_ENTRIES } from "./entries/project.ts";
import { SERVER_RUNTIME_ENTRIES } from "./entries/serverRuntime.ts";
import { UPSTREAM_ENTRIES } from "./entries/upstream.ts";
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
    Object.freeze({
      id,
      name,
      get reason() {
        return t("licenses.exclusion.devDependencyReason");
      },
    }),
  ),
);

// Runtime packages that are present in uv.lock only for the Python dev
// dependency group (direct or transitive through pytest/fakeredis/ruff/ty).
const PYTHON_DEV_DEPENDENCY_NAMES: readonly (readonly [string, string])[] =
  Object.freeze([
    ["dev-python-colorama", "colorama"],
    ["dev-python-execnet", "execnet"],
    ["dev-python-fakeredis", "fakeredis"],
    ["dev-python-iniconfig", "iniconfig"],
    ["dev-python-pluggy", "pluggy"],
    ["dev-python-pytest", "pytest"],
    ["dev-python-pytest-xdist", "pytest-xdist"],
    ["dev-python-ruff", "ruff"],
    ["dev-python-sortedcontainers", "sortedcontainers"],
    ["dev-python-ty", "ty"],
  ]);

const PYTHON_DEV_DEPENDENCY_EXCLUSIONS: readonly LicenseExclusion[] =
  Object.freeze(
    PYTHON_DEV_DEPENDENCY_NAMES.map(([id, name]) =>
      Object.freeze({
        id,
        name,
        get reason() {
          return t("licenses.exclusion.pythonDevDependencyReason");
        },
      }),
    ),
  );

// uv.lock entries that are only selected on platforms other than the Linux
// server target and therefore never ship in the server container.
export const PLATFORM_EXCLUSIONS: readonly LicenseExclusion[] = Object.freeze([
  Object.freeze({
    id: "platform-pywin32",
    name: "pywin32",
    get reason() {
      return t("licenses.exclusion.platformWindows");
    },
  }),
  Object.freeze({
    id: "platform-httpx2-jsfetch",
    name: "httpx2-jsfetch",
    get reason() {
      return t("licenses.exclusion.platformEmscripten");
    },
  }),
]);

// Assets bundled inside the vendored LangCore studio that are excluded from
// this application per vendor/ASSET_MANIFEST.md §2.
export const VENDOR_EXCLUSIONS: readonly LicenseExclusion[] = Object.freeze([
  Object.freeze({
    id: "excluded-vendor-langcore-models",
    name: "vendor/langcore-live2d-studio/public/model/**",
    get reason() {
      return t("licenses.exclusion.vendorModels");
    },
  }),
  Object.freeze({
    id: "excluded-vendor-langcore-characters",
    name: "vendor/langcore-live2d-studio/public/characters/**",
    get reason() {
      return t("licenses.exclusion.vendorCharacters");
    },
  }),
  Object.freeze({
    id: "excluded-vendor-langcore-mediapipe",
    name: "vendor/langcore-live2d-studio/public/mediapipe/**",
    get reason() {
      return t("licenses.exclusion.vendorMediapipe");
    },
  }),
]);

const OTHER_EXCLUSIONS: readonly LicenseExclusion[] = Object.freeze([
  Object.freeze({
    id: "excluded-user-character-packs",
    get name() {
      return t("licenses.exclusion.userCharacterPacks.name");
    },
    get reason() {
      return t("licenses.exclusion.userCharacterPacks.reason");
    },
  }),
  Object.freeze({
    id: "excluded-custom-color-schemes",
    get name() {
      return t("licenses.exclusion.customColorSchemes.name");
    },
    get reason() {
      return t("licenses.exclusion.customColorSchemes.reason");
    },
  }),
  Object.freeze({
    id: "excluded-test-assets",
    get name() {
      return t("licenses.exclusion.testAssets.name");
    },
    get reason() {
      return t("licenses.exclusion.testAssets.reason");
    },
  }),
]);

const EXCLUSIONS: readonly LicenseExclusion[] = Object.freeze([
  ...DEV_DEPENDENCY_EXCLUSIONS,
  ...PYTHON_DEV_DEPENDENCY_EXCLUSIONS,
  ...PLATFORM_EXCLUSIONS,
  ...OTHER_EXCLUSIONS,
  ...VENDOR_EXCLUSIONS,
]);

export const LICENSE_MANIFEST: LicenseManifest = Object.freeze({
  schemaVersion: 1,
  updatedAt: "2027-01-02",
  entries: Object.freeze([
    ...PROJECT_ENTRIES,
    ...WEB_RUNTIME_ENTRIES,
    ...SERVER_RUNTIME_ENTRIES,
    ...COLOR_SCHEME_ENTRIES,
    ...BUNDLED_CHARACTER_ENTRIES,
    ...UPSTREAM_ENTRIES,
  ]),
  excluded: EXCLUSIONS,
});
