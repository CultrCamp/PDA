import type { LicenseEntry } from "../types.ts";

// Bundled character packs under apps/web/public/models/. Versions are the
// pinned upstream commits recorded in vendor/ASSET_MANIFEST.md §3; license
// texts are byte-for-byte copies of each pack's LICENSE.md.
export const BUNDLED_CHARACTER_ENTRIES: readonly LicenseEntry[] = Object.freeze([
  Object.freeze({
    id: "character-hanaka-haru",
    category: "bundled-character",
    name: "하나카 하루 (Hanaka Haru)",
    version: "db36f0c823403187a5ddd1286a4a053f1e7e85dd",
    license: "CC-BY-NC-ND-4.0",
    copyright: "Copyright fregmented",
    licenseTextId: "model-hanaka-haru",
    sourceUrl: "https://github.com/fregmented/hanaka_haru",
    notes:
      "모델 ID: hanaka-haru · 43파츠 · 비상업적 이용 및 저작자 서면 허가 없는 파츠·아트워크 변형 재배포를 금지합니다.",
  }),
  Object.freeze({
    id: "character-iruka",
    category: "bundled-character",
    name: "iRUKA (이루카)",
    version: "f7055f127bb5c173759d4931e78a484509b95cf6",
    license: "CC-BY-NC-ND-4.0",
    copyright: "Copyright fregmented",
    licenseTextId: "model-iruka",
    sourceUrl: "https://github.com/fregmented/iRUKA",
    notes:
      "모델 ID: iruka · 41파츠 · 비상업적 이용 및 저작자 서면 허가 없는 파츠·아트워크 변형 재배포를 금지합니다.",
  }),
  Object.freeze({
    id: "character-baek-sundeok",
    category: "bundled-character",
    name: "백순덕",
    version: "689672b96d405c28013b62f09be8d596be107106",
    license: "CC-BY-NC-ND-4.0",
    copyright: "Copyright fregmented",
    licenseTextId: "model-baek-sundeok",
    sourceUrl: "https://github.com/fregmented/baek-sundeok",
    notes:
      "모델 ID: baek-sundeok · 46파츠 · 비상업적 이용 및 저작자 서면 허가 없는 파츠·아트워크 변형 재배포를 금지합니다.",
  }),
]);
