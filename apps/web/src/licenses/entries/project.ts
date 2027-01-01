import type { LicenseEntry } from "../types.ts";

export const PROJECT_ENTRIES: readonly LicenseEntry[] = Object.freeze([
  Object.freeze({
    id: "project-pda",
    category: "project",
    name: "PDA",
    version: "1.0.28",
    license: "AGPL-3.0",
    copyright: "PDA 프로젝트 기여자",
    licenseTextId: "agpl-3.0",
    notes:
      "대응 소스(Corresponding Source)는 배포 시 확정된 경로로 제공됩니다. @pda/live2d-adapter를 포함합니다.",
  }),
]);
