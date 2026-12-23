import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync, readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { parseRigManifest } from "banana-live2d-player";
import type { CharacterId } from "banana-live2d-player";
import { assertPermittedModelSource } from "../src/policy.ts";
import type { AvatarModelSource } from "../src/types.ts";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "../../..");
const VENDOR_DIR = path.join(REPO_ROOT, "vendor/langcore-live2d-studio");
const MODELS_DIR = path.join(REPO_ROOT, "apps/web/public/models");
const PINNED_UPSTREAM_SHA = "e49a900f0228a9ec037971507f83081e20839aca";
const ALLOWED_MODEL_IDS = ["hanaka-haru", "iruka", "baek-sundeok"] as const;

test("S3: upstream LangCore submodule is pinned cleanly and manifest/patches docs exist", () => {
  const manifestPath = path.join(REPO_ROOT, "vendor/ASSET_MANIFEST.md");
  const patchesReadmePath = path.join(REPO_ROOT, "vendor/patches/README.md");
  const gitmodulesPath = path.join(REPO_ROOT, ".gitmodules");

  assert.equal(existsSync(manifestPath), true, "vendor/ASSET_MANIFEST.md must exist");
  assert.equal(existsSync(patchesReadmePath), true, "vendor/patches/README.md must exist");

  const manifestText = readFileSync(manifestPath, "utf8");
  assert.match(manifestText, new RegExp(PINNED_UPSTREAM_SHA));
  assert.match(manifestText, /banana-live2d-player/);
  assert.match(manifestText, /hanaka-haru/);
  assert.match(manifestText, /iruka/);
  assert.match(manifestText, /baek-sundeok/);

  const gitmodulesText = readFileSync(gitmodulesPath, "utf8");
  assert.match(gitmodulesText, /vendor\/langcore-live2d-studio/);

  const gitlink = execFileSync("git", ["ls-files", "--stage", "vendor/langcore-live2d-studio"], {
    cwd: REPO_ROOT,
    encoding: "utf8",
  }).trim();
  assert.match(
    gitlink,
    new RegExp(`^160000 ${PINNED_UPSTREAM_SHA} 0\\tvendor/langcore-live2d-studio$`),
    "gitlink must pin vendor/langcore-live2d-studio to the verified upstream commit",
  );

  if (existsSync(path.join(VENDOR_DIR, ".git"))) {
    const head = execFileSync("git", ["-C", VENDOR_DIR, "rev-parse", "HEAD"], {
      encoding: "utf8",
    }).trim();
    assert.equal(head, PINNED_UPSTREAM_SHA);

    const status = execFileSync("git", ["-C", VENDOR_DIR, "status", "--porcelain"], {
      encoding: "utf8",
    }).trim();
    assert.equal(status, "", "vendor/langcore-live2d-studio must remain unmodified (use vendor/patches/)");
  }
});

test("policy: non-bundled user character pack passes permitted-source validation while vendor upstream paths stay blocked", () => {
  const customPack: AvatarModelSource = {
    id: "custom-pack-01",
    name: "Custom Pack 01",
    rigUrl: "/models/custom-pack-01/rig.json",
    origin: "user-provided",
    license: "CC-BY-NC-ND-4.0",
    attribution: "user",
  };
  assert.doesNotThrow(() => assertPermittedModelSource(customPack));

  const bundledStyle = { ...customPack, id: "baek-sundeok", rigUrl: "/models/baek-sundeok/rig.json" };
  assert.doesNotThrow(() => assertPermittedModelSource(bundledStyle));

  for (const rigUrl of [
    "/vendor/langcore-live2d-studio/models/foo/rig.json",
    "/models/../vendor/langcore-live2d-studio/rig.json",
  ]) {
    assert.throws(
      () => assertPermittedModelSource({ ...customPack, rigUrl }),
      (error: unknown) =>
        error instanceof Error &&
        "code" in error &&
        (error as { code?: string }).code === "LICENSE_NOT_PERMITTED",
    );
  }

  assert.throws(
    () => assertPermittedModelSource({ ...customPack, license: "" }),
    (error: unknown) =>
      error instanceof Error &&
      "code" in error &&
      (error as { code?: string }).code === "LICENSE_NOT_PERMITTED",
  );
  assert.throws(
    () => assertPermittedModelSource({ ...customPack, origin: "bundled" as AvatarModelSource["origin"] }),
    (error: unknown) =>
      error instanceof Error &&
      "code" in error &&
      (error as { code?: string }).code === "LICENSE_NOT_PERMITTED",
  );
});

test("S3: apps/web/public/models contains only user-provided permitted models with intact packs and rigs", () => {
  assert.equal(existsSync(MODELS_DIR), true, "apps/web/public/models must exist");

  const entries = readdirSync(MODELS_DIR, { withFileTypes: true })
    .filter((entry) => entry.isDirectory())
    .map((entry) => entry.name)
    .sort();

  assert.deepEqual(entries, [...ALLOWED_MODEL_IDS].sort(), "only user-provided models may be included");

  for (const modelId of ALLOWED_MODEL_IDS) {
    const modelDir = path.join(MODELS_DIR, modelId);
    for (const requiredFile of ["pack.json", "rig.json", "avatar.png", "LICENSE.md"]) {
      assert.equal(
        existsSync(path.join(modelDir, requiredFile)),
        true,
        `${modelId} must include ${requiredFile}`,
      );
    }

    const pack = JSON.parse(readFileSync(path.join(modelDir, "pack.json"), "utf8")) as {
      schema?: number;
      id?: string;
      license?: string;
    };
    assert.equal(pack.schema, 1);
    assert.equal(pack.id, modelId);
    assert.equal(pack.license, "CC-BY-NC-ND-4.0");

    const rawRig = JSON.parse(readFileSync(path.join(modelDir, "rig.json"), "utf8")) as unknown;
    const rig = parseRigManifest(rawRig, modelId as CharacterId);
    assert.ok(rig.parts.length > 0, `${modelId} rig must declare parts`);

    for (const part of rig.parts) {
      const partPath = path.join(modelDir, part.src.replace(/^\.\//, ""));
      assert.equal(existsSync(partPath), true, `${modelId} missing part texture: ${part.src}`);
    }
  }
});
