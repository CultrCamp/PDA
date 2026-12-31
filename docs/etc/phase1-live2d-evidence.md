# Phase 1 Live2D 아바타 렌더 검증 증거 (#2)

검증일: 2026-12-22 KST (최초 2026-12-20, `baek-sundeok` 추가 재검증) · 대응: Issue #2, Phase 1 Exit Criteria, FR-09, FR-21, FR-25, NFR-01, ADR-002, ADR-007, ADR-009

## 1. Upstream & 자산 허가 검증

- **공식 Upstream 고정**: `vendor/langcore-live2d-studio` git submodule → `e49a900f0228a9ec037971507f83081e20839aca` (`AGPL-3.0-only`, 원본 무수정 유지, 패치 경로 `vendor/patches/`).
- **렌더러 SDK 고정**: `banana-live2d-player@0.8.0` (`AGPL-3.0-only`, 순수 TS/WebGL2, ARM64/AMD64 브라우저 중립).
- **Upstream 번들 모델 제외**: `vendor/langcore-live2d-studio/public/model/**`, `public/characters/**`, `public/mediapipe/**` 전량 제외(앱 코드·빌드·서빙에서 차단).
- **사용자 제공 허용 모델만 포함** (`apps/web/public/models/`):
  - `hanaka-haru` (`fregmented/hanaka_haru@db36f0c823403187a5ddd1286a4a053f1e7e85dd`, 43 RGBA PNG, schema 2, `CC-BY-NC-ND-4.0`, 저작자 `fregmented`)
  - `iruka` (`fregmented/iRUKA@f7055f127bb5c173759d4931e78a484509b95cf6`, 41 RGBA PNG, schema 2, `CC-BY-NC-ND-4.0`, 저작자 `fregmented`)
  - `baek-sundeok` (`fregmented/baek-sundeok@689672b96d405c28013b62f09be8d596be107106`, 46 RGBA PNG, schema 2, `CC-BY-NC-ND-4.0`, 저작자 `fregmented`)
- 상세 매니페스트: [`vendor/ASSET_MANIFEST.md`](../../vendor/ASSET_MANIFEST.md)

## 2. 자동 검증 결과

| Seam | 검증 대상 | 실행 명령 | 결과 |
| --- | --- | --- | --- |
| **S1** | Adapter 경계 (초기화/정리, 라이선스 차단, 오류 상태, idle, 표정·강도, 시선, 동작, 립싱크, 모션 감소, `hanaka-haru`/`iruka`/`baek-sundeok` 리깅 로드) | `npm --prefix packages/live2d-adapter run lint`, `typecheck`, `test` | 통과 (13개 테스트, 2026-12-22 재검증) |
| **S3** | Submodule 커밋 고정, 원본 무수정, 허용 모델 외 유입 차단, `rig.json` 및 전체 파츠 텍스처 정합성 | `npm --prefix packages/live2d-adapter test` | 통과 (2개 테스트) |
| **S2** | 합성 fixture (`packages/live2d-adapter/fixtures/synthetic/`) Chromium WebGL2 실제 픽셀 렌더, 초기화 실패(`ASSET_LOAD_FAILED`) 및 재시도 복구, `prefers-reduced-motion: reduce` | `npm --prefix apps/web run test:e2e:avatar` | 통과 |
| **S4** | 실제 허용 에셋(`hanaka-haru` 43파츠, `iruka` 41파츠, `baek-sundeok` 46파츠) 데스크톱(`1280×820`)·모바일(`Pixel 7`) WebGL2 실제 렌더, 모델 전환, 표정 전환, 대화 숨기기/보기 토글 시 캔버스 크기 불변(데스크톱 세그먼트 검증) | `npm --prefix apps/web run test:e2e:avatar` | 통과 (Windows 11 Pro / Playwright Chromium WebGL2, 2026-12-22 재검증) |

## 3. 미검증 / Pending 항목

- **실제 모바일 단말기(iOS Safari / Android Chrome PWA) 및 ARM64 SBC(RPi5/DietPi) 브라우저 실기기 WebGL2 프레임·메모리 측정**: `pending` (현재 Windows 11 Pro Chrome 데스크톱 및 Playwright Pixel 7 뷰포트 에뮬레이션으로 검증).
- **Linux AMD64/ARM64 GitHub Actions 및 Docker Compose 전체 스택 E2E**: 원격 PR CI / 격리 Docker 환경에서 검증 예정 (`pending`).
- **최종 본체 라이선스 확정**: `AGPL-3.0-only` 결합 방식 검토 후 별도 결정 (`pending`, ADR-009).
