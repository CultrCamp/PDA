import type { LicenseEntry } from "../types.ts";

// Upstream / vendor components pinned by vendor/ASSET_MANIFEST.md §1.
export const UPSTREAM_ENTRIES: readonly LicenseEntry[] = Object.freeze([
  Object.freeze({
    id: "upstream-langcore-live2d-studio",
    category: "upstream",
    name: "vendor/langcore-live2d-studio",
    version: "e49a900f0228a9ec037971507f83081e20839aca",
    license: "AGPL-3.0-only",
    copyright: "저작권 고지 없음 (LICENSE에 저작권 표시 없음)",
    licenseTextId: "agpl-3.0",
    sourceUrl: "https://github.com/Misakago/langcore-live2d-studio",
    notes:
      "git submodule 고정. 원본 무수정 유지. 수정 필요 시 vendor/patches/로 관리합니다.",
  }),
  Object.freeze({
    id: "upstream-banana-live2d-player",
    category: "upstream",
    name: "banana-live2d-player",
    version: "0.8.0",
    license: "AGPL-3.0-only",
    copyright: "저작권 고지 없음 (LICENSE.md에 저작권 표시 없음)",
    licenseTextId: "agpl-3.0",
    sourceUrl: "https://github.com/banana-live2d/banana-live2d-player",
    notes:
      "LangCore upstream이 사용하는 WebGL2/물리/rig 파서 코어 SDK (npm exact pin).",
  }),
]);
