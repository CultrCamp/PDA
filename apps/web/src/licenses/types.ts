export const LICENSE_CATEGORY_ORDER = [
  "project",
  "web-runtime",
  "server-runtime",
  "color-scheme",
  "bundled-character",
  "upstream",
] as const;

export type LicenseCategory = (typeof LICENSE_CATEGORY_ORDER)[number];

export const LICENSE_CATEGORY_LABELS: Readonly<Record<LicenseCategory, string>> =
  Object.freeze({
    project: "프로젝트",
    "web-runtime": "웹 런타임 라이브러리",
    "server-runtime": "서버 런타임 라이브러리",
    "color-scheme": "내장 컬러 스킴",
    "bundled-character": "번들 캐릭터 자산",
    upstream: "업스트림 · 벤더 구성요소",
  });

export interface LicenseEntry {
  readonly id: string;
  readonly category: LicenseCategory;
  readonly name: string;
  readonly version: string;
  readonly license: string;
  readonly copyright: string;
  readonly licenseTextId: string;
  readonly sourceUrl?: string;
  readonly notes?: string;
}

export interface LicenseExclusion {
  readonly id: string;
  readonly name: string;
  readonly reason: string;
}

export interface LicenseManifest {
  readonly schemaVersion: 1;
  readonly updatedAt: string;
  readonly entries: readonly LicenseEntry[];
  readonly excluded: readonly LicenseExclusion[];
}

export interface LicenseValidationResult {
  readonly ok: boolean;
  readonly errors: readonly string[];
}
