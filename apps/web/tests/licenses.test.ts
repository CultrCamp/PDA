import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { APACHE_2_0_LICENSE_TEXT } from "../src/themeLicenses.ts";
import {
  LICENSE_CATEGORY_LABELS,
  LICENSE_CATEGORY_ORDER,
  LICENSE_MANIFEST,
  validateLicenseManifest,
} from "../src/licenses/manifest.ts";
import { LICENSE_SOURCE_URL_ALLOWLIST } from "../src/licenses/validation.ts";
import type {
  LicenseCategory,
  LicenseManifest,
  LicenseValidationResult,
} from "../src/licenses/manifest.ts";

const webRoot = path.resolve(import.meta.dirname, "..");
const repoRoot = path.resolve(webRoot, "..", "..");
const adapterRoot = path.join(repoRoot, "packages", "live2d-adapter");
const licenseDir = path.join(webRoot, "src", "licenses");
const textsDir = path.join(licenseDir, "texts");

interface PackageJson {
  version?: string;
  dependencies?: Record<string, string>;
  devDependencies?: Record<string, string>;
  repository?: string | { url?: string };
}

interface LockPackage {
  version?: string;
  license?: string;
  dev?: boolean;
  dependencies?: Record<string, string>;
  optionalDependencies?: Record<string, string>;
}

interface LockFile {
  packages: Record<string, LockPackage>;
}

interface MutableEntry {
  [key: string]: unknown;
}

interface MutableManifest {
  schemaVersion: unknown;
  updatedAt: unknown;
  entries: MutableEntry[];
  excluded: MutableEntry[];
}

function readJson<T>(filePath: string): T {
  return JSON.parse(fs.readFileSync(filePath, "utf8")) as T;
}

function readLicenseTexts(): Record<string, string> {
  const result: Record<string, string> = {};
  for (const file of fs.readdirSync(textsDir)) {
    if (file.endsWith(".txt")) {
      result[file.slice(0, -".txt".length)] = fs.readFileSync(
        path.join(textsDir, file),
        "utf8",
      );
    }
  }
  return result;
}

function productionClosure(
  lock: LockFile,
  rootDependencies: Record<string, string> | undefined,
  skip: readonly string[],
): Map<string, LockPackage> {
  const closure = new Map<string, LockPackage>();
  const skipped = new Set(skip);
  const visit = (name: string) => {
    if (skipped.has(name) || closure.has(name)) {
      return;
    }
    const pkg = lock.packages[`node_modules/${name}`];
    assert.ok(pkg, `lockfile is missing production dependency ${name}`);
    assert.notEqual(pkg.dev, true, `${name} must not be a dev dependency`);
    assert.ok(pkg.version, `${name} must have a locked version`);
    closure.set(name, pkg);
    for (const dependency of Object.keys(pkg.dependencies ?? {})) {
      visit(dependency);
    }
    for (const dependency of Object.keys(pkg.optionalDependencies ?? {})) {
      visit(dependency);
    }
  };
  for (const dependency of Object.keys(rootDependencies ?? {})) {
    visit(dependency);
  }
  return closure;
}

function normalizeRepositoryUrl(
  repository: PackageJson["repository"],
): string | undefined {
  const raw =
    typeof repository === "string" ? repository : repository?.url;
  if (!raw) {
    return undefined;
  }
  return raw.replace(/^git\+/, "").replace(/\.git$/, "");
}

const texts = readLicenseTexts();

const webPackageJson = readJson<PackageJson>(
  path.join(webRoot, "package.json"),
);
const adapterPackageJson = readJson<PackageJson>(
  path.join(adapterRoot, "package.json"),
);
const webLock = readJson<LockFile>(path.join(webRoot, "package-lock.json"));
const adapterLock = readJson<LockFile>(
  path.join(adapterRoot, "package-lock.json"),
);

const webClosure = productionClosure(
  webLock,
  webPackageJson.dependencies,
  ["@pda/live2d-adapter"],
);
const adapterClosure = productionClosure(
  adapterLock,
  adapterPackageJson.dependencies,
  [],
);
const combinedClosure = new Map([...webClosure, ...adapterClosure]);

const packageDirs: Readonly<Record<string, string>> = {
  react: path.join(webRoot, "node_modules", "react"),
  "react-dom": path.join(webRoot, "node_modules", "react-dom"),
  scheduler: path.join(webRoot, "node_modules", "scheduler"),
  katex: path.join(webRoot, "node_modules", "katex"),
  commander: path.join(webRoot, "node_modules", "commander"),
  "banana-live2d-player": path.join(
    adapterRoot,
    "node_modules",
    "banana-live2d-player",
  ),
  "@mediapipe/tasks-vision": path.join(
    adapterRoot,
    "node_modules",
    "@mediapipe",
    "tasks-vision",
  ),
  "pinyin-pro": path.join(adapterRoot, "node_modules", "pinyin-pro"),
};

const EXPECTED_SOURCE_URLS: Readonly<Record<string, string>> = {
  react: "https://github.com/react/react",
  "react-dom": "https://github.com/react/react",
  scheduler: "https://github.com/react/react",
  katex: "https://github.com/KaTeX/KaTeX",
  commander: "https://github.com/tj/commander.js",
  "banana-live2d-player":
    "https://github.com/banana-live2d/banana-live2d-player",
  "@mediapipe/tasks-vision": "https://github.com/google-ai-edge/mediapipe",
  "pinyin-pro": "https://github.com/zh-lx/pinyin-pro",
};

function mutableManifest(): MutableManifest {
  return JSON.parse(JSON.stringify(LICENSE_MANIFEST)) as MutableManifest;
}

function validateMutated(
  mutate: (manifest: MutableManifest) => void,
  textMap: Readonly<Record<string, string>> = texts,
): LicenseValidationResult {
  const manifest = mutableManifest();
  mutate(manifest);
  return validateLicenseManifest(
    manifest as unknown as LicenseManifest,
    textMap,
  );
}

function assertInvalid(
  mutate: (manifest: MutableManifest) => void,
  messagePattern?: RegExp,
  textMap: Readonly<Record<string, string>> = texts,
): void {
  const result = validateMutated(mutate, textMap);
  assert.equal(result.ok, false, "expected manifest validation to fail");
  assert.ok(result.errors.length > 0, "expected validation errors");
  if (messagePattern) {
    assert.ok(
      result.errors.some((error) => messagePattern.test(error)),
      `expected an error matching ${messagePattern}; got ${result.errors.join(" | ")}`,
    );
  }
}

function assertValid(mutate: (manifest: MutableManifest) => void): void {
  const result = validateMutated(mutate);
  assert.equal(result.ok, true, result.errors.join(" | "));
  assert.deepEqual(result.errors, []);
}

test("LICENSE_MANIFEST is valid and exposes the shared category contract", () => {
  assert.deepEqual(LICENSE_CATEGORY_ORDER, [
    "project",
    "web-runtime",
    "server-runtime",
    "color-scheme",
    "bundled-character",
    "upstream",
  ]);
  assert.deepEqual(LICENSE_CATEGORY_LABELS, {
    project: "프로젝트",
    "web-runtime": "웹 런타임 라이브러리",
    "server-runtime": "서버 런타임 라이브러리",
    "color-scheme": "내장 컬러 스킴",
    "bundled-character": "번들 캐릭터 자산",
    upstream: "업스트림 · 벤더 구성요소",
  });
  for (const category of LICENSE_CATEGORY_ORDER) {
    assert.equal(typeof LICENSE_CATEGORY_LABELS[category as LicenseCategory], "string");
    assert.ok(LICENSE_CATEGORY_LABELS[category as LicenseCategory].length > 0);
  }

  assert.equal(LICENSE_MANIFEST.schemaVersion, 1);
  assert.equal(LICENSE_MANIFEST.updatedAt, "2027-01-02");
  assert.ok(LICENSE_MANIFEST.entries.length > 0);
  assert.ok(LICENSE_MANIFEST.excluded.length > 0);

  const result = validateLicenseManifest(LICENSE_MANIFEST, texts);
  assert.equal(result.ok, true, result.errors.join(" | "));
  assert.deepEqual(result.errors, []);
});

test("project entry matches the root LICENSE and pyproject version", () => {
  const project = LICENSE_MANIFEST.entries.find(
    (entry) => entry.id === "project-pda",
  );
  assert.ok(project, "project-pda entry must exist");
  assert.equal(project.category, "project");
  assert.equal(project.name, "PDA");
  assert.equal(project.license, "AGPL-3.0");
  assert.equal(project.copyright, "PDA 프로젝트 기여자");
  assert.equal(project.licenseTextId, "agpl-3.0");
  assert.equal(
    project.notes,
    "대응 소스(Corresponding Source)는 배포 시 확정된 경로로 제공됩니다. @pda/live2d-adapter를 포함합니다.",
  );
  assert.equal(Object.hasOwn(project, "sourceUrl"), false);
  assert.equal(project.sourceUrl, undefined);

  const pyproject = fs.readFileSync(
    path.join(repoRoot, "pyproject.toml"),
    "utf8",
  );
  const version = /^version = "([^"]+)"$/m.exec(pyproject)?.[1];
  assert.ok(version, "pyproject.toml must define a version");
  assert.equal(project.version, version);
  assert.equal(project.version, "1.0.28");

  const rootLicense = fs.readFileSync(path.join(repoRoot, "LICENSE"));
  const textAsset = fs.readFileSync(path.join(textsDir, "agpl-3.0.txt"));
  assert.ok(
    textAsset.equals(rootLicense),
    "agpl-3.0.txt must be byte-identical to root LICENSE",
  );
  assert.equal(texts["agpl-3.0"], rootLicense.toString("utf8"));
});

test("local license texts are registered, non-empty, and unmodified", () => {
  const expectedTextIds = [
    "agpl-3.0",
    "apache-2.0",
    "mit-commander",
    "mit-katex",
    "mit-pinyin-pro",
    "mit-react",
    "mit-react-dom",
    "mit-scheduler",
  ];
  assert.deepEqual(Object.keys(texts).sort(), [...expectedTextIds].sort());

  const textsSource = fs.readFileSync(
    path.join(licenseDir, "texts.ts"),
    "utf8",
  );
  for (const id of expectedTextIds) {
    assert.ok(texts[id].trim().length > 0, `${id} must not be empty`);
    assert.ok(
      textsSource.includes(`./texts/${id}.txt?raw`),
      `texts.ts must register ${id}`,
    );
    assert.ok(!/<script|<\/script|<!doctype html|<html/i.test(texts[id]));
  }

  assert.equal(texts["apache-2.0"], APACHE_2_0_LICENSE_TEXT);

  const verbatimSources: Readonly<Record<string, string>> = {
    "agpl-3.0": path.join(repoRoot, "LICENSE"),
    "mit-commander": path.join(packageDirs.commander, "LICENSE"),
    "mit-katex": path.join(packageDirs.katex, "LICENSE"),
    "mit-pinyin-pro": path.join(packageDirs["pinyin-pro"], "LICENSE"),
    "mit-react": path.join(packageDirs.react, "LICENSE"),
    "mit-react-dom": path.join(packageDirs["react-dom"], "LICENSE"),
    "mit-scheduler": path.join(packageDirs.scheduler, "LICENSE"),
  };
  for (const [id, sourcePath] of Object.entries(verbatimSources)) {
    assert.ok(fs.existsSync(sourcePath), `missing source license ${sourcePath}`);
    assert.ok(
      fs.readFileSync(path.join(textsDir, `${id}.txt`)).equals(
        fs.readFileSync(sourcePath),
      ),
      `${id}.txt must be a verbatim copy of ${sourcePath}`,
    );
  }

  const bananaLicense = path.join(
    packageDirs["banana-live2d-player"],
    "LICENSE.md",
  );
  assert.ok(fs.existsSync(bananaLicense), "banana-live2d-player LICENSE.md must exist");
  assert.ok(
    fs.readFileSync(bananaLicense).equals(
      fs.readFileSync(path.join(textsDir, "agpl-3.0.txt")),
    ),
    "banana-live2d-player LICENSE.md must match agpl-3.0.txt",
  );

  const mediapipeTypes = fs.readFileSync(
    path.join(packageDirs["@mediapipe/tasks-vision"], "vision.d.ts"),
    "utf8",
  );
  assert.ok(mediapipeTypes.includes("Copyright 2022 The MediaPipe Authors"));
  assert.ok(mediapipeTypes.includes("Copyright 2023 The MediaPipe Authors"));
});

test("manifest covers the full production dependency closure", () => {
  assert.deepEqual(
    [...webClosure.keys()].sort(),
    ["commander", "katex", "react", "react-dom", "scheduler"],
  );
  assert.deepEqual(
    [...adapterClosure.keys()].sort(),
    ["@mediapipe/tasks-vision", "banana-live2d-player", "pinyin-pro"],
  );
  assert.equal(combinedClosure.size, 8);
  assert.equal(combinedClosure.has("@pda/live2d-adapter"), false);

  const runtimeEntries = LICENSE_MANIFEST.entries.filter(
    (entry) => entry.category === "web-runtime",
  );
  const runtimeByName = new Map(
    runtimeEntries.map((entry) => [entry.name, entry]),
  );
  assert.deepEqual(
    [...runtimeByName.keys()].sort(),
    [...combinedClosure.keys()].sort(),
  );

  for (const [name, locked] of combinedClosure) {
    const entry = runtimeByName.get(name);
    assert.ok(entry, `missing manifest entry for ${name}`);
    assert.equal(entry.version, locked.version, `${name} version must match lockfile`);
    assert.equal(entry.license, locked.license, `${name} license must match lockfile`);
    assert.ok(entry.sourceUrl, `${name} must have a sourceUrl`);
    assert.equal(entry.sourceUrl, EXPECTED_SOURCE_URLS[name]);

    const sourceUrl = new URL(entry.sourceUrl);
    assert.equal(sourceUrl.protocol, "https:");
    assert.ok(
      LICENSE_SOURCE_URL_ALLOWLIST.includes(sourceUrl.hostname),
      `${name} sourceUrl host must be allowlisted`,
    );

    const installedPath = packageDirs[name];
    assert.ok(
      fs.existsSync(path.join(installedPath, "package.json")),
      `${name} must be installed to verify metadata`,
    );
    const installed = readJson<PackageJson>(
      path.join(installedPath, "package.json"),
    );
    assert.equal(installed.version, entry.version, `${name} installed version`);
    const repositoryUrl = normalizeRepositoryUrl(installed.repository);
    if (repositoryUrl) {
      assert.equal(entry.sourceUrl, repositoryUrl, `${name} repository URL`);
    }
  }

  assert.equal(
    LICENSE_MANIFEST.entries.some((entry) => entry.name === "@pda/live2d-adapter"),
    false,
    "@pda/live2d-adapter is project-owned and must not be a web-runtime entry",
  );
});

test("direct devDependencies are excluded with the shared reason", () => {
  const devNames = new Set([
    ...Object.keys(webPackageJson.devDependencies ?? {}),
    ...Object.keys(adapterPackageJson.devDependencies ?? {}),
  ]);
  const devExclusions = LICENSE_MANIFEST.excluded.filter(
    (exclusion) =>
      exclusion.reason === "개발 전용 의존성 (배포 산출물 미포함)",
  );
  assert.deepEqual(
    new Set(devExclusions.map((exclusion) => exclusion.name)),
    devNames,
  );
  assert.equal(
    new Set(devExclusions.map((exclusion) => exclusion.id)).size,
    devExclusions.length,
  );

  const excludedNames = new Set(
    LICENSE_MANIFEST.excluded.map((exclusion) => exclusion.name),
  );
  for (const productionName of combinedClosure.keys()) {
    assert.equal(
      excludedNames.has(productionName),
      false,
      `${productionName} must not be excluded`,
    );
  }

  const otherIds = LICENSE_MANIFEST.excluded
    .map((exclusion) => exclusion.id)
    .filter((id) => !id.startsWith("dev-"));
  assert.deepEqual(otherIds.sort(), [
    "excluded-custom-color-schemes",
    "excluded-test-assets",
    "excluded-user-character-packs",
  ]);
  for (const exclusion of LICENSE_MANIFEST.excluded) {
    assert.ok(exclusion.reason.trim().length > 0);
    assert.ok(exclusion.name.trim().length > 0);
  }
});

test("validation rejects schema, date, entry, and id errors", () => {
  assertInvalid((manifest) => {
    manifest.schemaVersion = 2;
  }, /schemaVersion/);
  assertInvalid((manifest) => {
    manifest.schemaVersion = "1";
  }, /schemaVersion/);
  assertInvalid((manifest) => {
    manifest.updatedAt = "2027-02-30";
  }, /updatedAt/);
  assertInvalid((manifest) => {
    manifest.updatedAt = "2027-1-2";
  }, /updatedAt/);
  assertInvalid((manifest) => {
    manifest.updatedAt = "not-a-date";
  }, /updatedAt/);
  assertInvalid((manifest) => {
    manifest.entries = [];
  }, /entries/);
  assertInvalid((manifest) => {
    (manifest as unknown as Record<string, unknown>).entries = "not an array";
  }, /entries/);
  assertInvalid((manifest) => {
    (manifest as unknown as Record<string, unknown>).excluded = "not an array";
  }, /excluded/);
  assertInvalid((manifest) => {
    manifest.entries[1].id = manifest.entries[0].id;
  }, /duplicate id/);
  assertInvalid((manifest) => {
    manifest.entries[0].id = "Project_PDA";
  }, /kebab-case/);
  assertInvalid((manifest) => {
    manifest.entries[0].id = "project pda";
  }, /kebab-case/);
  assertInvalid((manifest) => {
    manifest.entries[0].category = "unknown";
  }, /category/);

  for (const field of [
    "name",
    "version",
    "license",
    "copyright",
    "licenseTextId",
  ]) {
    assertInvalid((manifest) => {
      delete manifest.entries[0][field];
    }, new RegExp(field));
    assertInvalid((manifest) => {
      manifest.entries[0][field] = "   ";
    }, new RegExp(field));
    assertInvalid((manifest) => {
      manifest.entries[0][field] = ` ${String(manifest.entries[0][field])} `;
    }, /whitespace/);
  }

  assertInvalid((manifest) => {
    manifest.entries[0].license = "MIT License";
  }, /license/);
  assertInvalid((manifest) => {
    manifest.entries[0].license = "MIT; DROP TABLE";
  }, /license/);
  assertInvalid((manifest) => {
    manifest.entries[0].notes = "";
  }, /notes/);
});

test("validation rejects HTML, script, and javascript: in metadata", () => {
  assertInvalid((manifest) => {
    manifest.entries[1].name = "<script>alert(1)</script>";
  }, /\.name/);
  assertInvalid((manifest) => {
    manifest.entries[1].copyright = "<img src=x onerror=alert(1)>";
  }, /\.copyright/);
  assertInvalid((manifest) => {
    manifest.entries[1].version = "1.0<svg/onload=alert(1)>";
  }, /\.version/);
  assertInvalid((manifest) => {
    manifest.entries[1].notes = "javascript:alert(1)";
  }, /\.notes/);
  assertInvalid((manifest) => {
    manifest.entries[1].license = "MIT<script>";
  }, /\.license/);
  assertInvalid((manifest) => {
    manifest.entries[1].licenseTextId = "<html>";
  }, /\.licenseTextId/);
  assertInvalid((manifest) => {
    manifest.entries[1].name = "<!-- comment -->";
  }, /\.name/);
  assertInvalid((manifest) => {
    manifest.entries[1].name = "<!DOCTYPE html>";
  }, /\.name/);
  assertInvalid((manifest) => {
    manifest.entries[1].name = "prefix <script";
  }, /\.name/);
  assertInvalid((manifest) => {
    manifest.excluded[0].name = "<b>dev</b>";
  }, /\.name/);
  assertInvalid((manifest) => {
    manifest.excluded[0].reason = "</script>";
  }, /\.reason/);
  assertInvalid((manifest) => {
    manifest.excluded[0].reason = "javascript:alert(1)";
  }, /\.reason/);
});

test("validation allows email addresses in copyright and SPDX expressions", () => {
  const commander = LICENSE_MANIFEST.entries.find(
    (entry) => entry.name === "commander",
  );
  assert.ok(commander);
  assert.equal(
    commander.copyright,
    "Copyright (c) 2011 TJ Holowaychuk <tj@vision-media.ca>",
  );

  assertValid((manifest) => {
    const entry = manifest.entries.find(
      (candidate) => candidate.name === "commander",
    );
    assert.ok(entry);
    entry.copyright = "Copyright (c) 2011 TJ Holowaychuk <tj@vision-media.ca>";
    entry.license = "MIT OR Apache-2.0";
  });
});

test("validation enforces the sourceUrl policy", () => {
  assertInvalid((manifest) => {
    manifest.entries[0].sourceUrl = "https://github.com/example/pda";
  }, /omit sourceUrl/);
  assertInvalid((manifest) => {
    manifest.entries[1].sourceUrl = "http://github.com/react/react";
  }, /https/);
  assertInvalid((manifest) => {
    manifest.entries[1].sourceUrl = "javascript:alert(1)";
  }, /javascript/);
  assertInvalid((manifest) => {
    manifest.entries[1].sourceUrl = "https://example.com/react";
  }, /allowlist/);
  assertInvalid((manifest) => {
    manifest.entries[1].sourceUrl =
      "https://user:pass@github.com/react/react";
  }, /credentials/);
  assertInvalid((manifest) => {
    manifest.entries[1].sourceUrl = "https://user@github.com/react/react";
  }, /credentials/);
  assertInvalid((manifest) => {
    manifest.entries[1].sourceUrl = "https://github.com.evil.example/react";
  }, /allowlist/);
  assertInvalid((manifest) => {
    manifest.entries[1].sourceUrl = "https://github.com:8443/react/react";
  }, /port/);
  assertInvalid((manifest) => {
    manifest.entries[1].sourceUrl = "not-a-url";
  }, /URL/);
  assertInvalid((manifest) => {
    manifest.entries[1].sourceUrl = " https://github.com/react/react";
  }, /whitespace/);
  assertInvalid((manifest) => {
    manifest.entries[1].sourceUrl = "https://github.com/react/<script>";
  }, /HTML/);

  assertValid((manifest) => {
    delete manifest.entries[1].sourceUrl;
  });
  assertValid((manifest) => {
    manifest.entries[1].sourceUrl = "https://github.com/example/repo";
  });
});

test("validation requires local license texts and rejects HTML in them", () => {
  assertInvalid((manifest) => {
    manifest.entries[0].licenseTextId = "missing-text";
  }, /missing/);
  assertInvalid((manifest) => {
    manifest.entries[0].licenseTextId = "constructor";
  }, /missing/);
  assertInvalid(() => {}, /missing/, {});
  assertInvalid(
    () => {},
    /empty/,
    { ...texts, "agpl-3.0": "   " },
  );
  for (const snippet of [
    "<script>alert(1)</script>",
    "</script>",
    "<!doctype html>",
    "<html>",
  ]) {
    assertInvalid(
      () => {},
      /forbidden HTML\/script/,
      { ...texts, "agpl-3.0": `license text ${snippet}` },
    );
  }
});

test("validation rejects invalid excluded entries", () => {
  assertInvalid((manifest) => {
    manifest.excluded[1].id = manifest.excluded[0].id;
  }, /duplicate id/);
  assertInvalid((manifest) => {
    manifest.excluded[0].id = "";
  }, /\.id/);
  assertInvalid((manifest) => {
    manifest.excluded[0].name = "";
  }, /\.name/);
  assertInvalid((manifest) => {
    manifest.excluded[0].reason = "   ";
  }, /\.reason/);
  assertInvalid((manifest) => {
    manifest.excluded[0].name = "<script>x</script>";
  }, /\.name/);
  assertInvalid((manifest) => {
    manifest.excluded[0].reason = "javascript:alert(1)";
  }, /\.reason/);
});

test("validateLicenseManifest never throws on malformed input", () => {
  for (const value of [null, undefined, 1, "x", [], {}]) {
    const result = validateLicenseManifest(
      value as unknown as LicenseManifest,
      texts,
    );
    assert.equal(result.ok, false);
    assert.ok(result.errors.length > 0);
  }
  const missingTexts = validateLicenseManifest(
    LICENSE_MANIFEST,
    null as unknown as Readonly<Record<string, string>>,
  );
  assert.equal(missingTexts.ok, false);
  assert.ok(missingTexts.errors.length > 0);
});
