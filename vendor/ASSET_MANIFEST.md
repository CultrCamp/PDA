# Live2D Vendor & Asset License Manifest

기준일: 2026-12-20 KST · 대응: FR-09, FR-21, FR-25, ADR-002, ADR-009

## 1. Upstream 코드 및 렌더러 고정

| 구성 요소 | 출처 | 고정 버전 / 커밋 | 라이선스 | 비고 |
| --- | --- | --- | --- | --- |
| `vendor/langcore-live2d-studio` | `https://github.com/Misakago/langcore-live2d-studio` | `e49a900f0228a9ec037971507f83081e20839aca` (main, `v1.1.0` 이후 `banana-live2d-player` 분리판) | `AGPL-3.0-only` | git submodule 고정. 원본 무수정 유지. 수정 필요 시 `vendor/patches/`로 관리. |
| `banana-live2d-player` | `https://github.com/banana-live2d/banana-live2d-player` (npm) | `0.8.0` (exact pin) | `AGPL-3.0-only` | LangCore upstream이 사용하는 WebGL2/물리/rig 파서 코어 SDK. 코어 진입점(`.`)은 순수 TS/WebGL2, ARM64/AMD64 브라우저 중립. |

> **라이선스 유의 (ADR-009)**:
> - `langcore-live2d-studio`와 `banana-live2d-player@0.8.0`의 코드는 `AGPL-3.0-only`입니다. 비공개 저장소 여부는 라이선스 의무를 면제하지 않으며, 본체 공개 전 결합 방식과 Corresponding Source 제공 범위를 최종 확정해야 합니다.
> - 앱 코드는 `packages/live2d-adapter` 파사드 경계를 통해서만 `banana-live2d-player`를 호출하며, `vendor/langcore-live2d-studio`의 내부 소스를 직접 수정하거나 복사하지 않습니다.

## 2. Upstream 번들 모델 제외 정책

`vendor/langcore-live2d-studio` 내부의 다음 자산은 **전부 제외**하며, 본 애플리케이션(`apps/web`, `packages/`)에서 복사·참조·서빙·번들링하지 않습니다.

- `vendor/langcore-live2d-studio/public/model/**` (`langcore` / 语核酱, CC BY-NC-ND 4.0) — 제외
- `vendor/langcore-live2d-studio/public/characters/**` (커뮤니티 캡슐 CC BY-NC-ND 4.0 및 `ai-*` AI 娘 합집 개별 비상업 라이선스) — 제외
- `vendor/langcore-live2d-studio/public/mediapipe/**` (Apache-2.0, Phase 1 미사용) — 제외

## 3. 현재 번들 모델 목록 (`apps/web/public/models/`)

현재 번들에는 아래 세 모델의 런타임 팩(`characters/<id>/**`)을 무수정 원본으로 포함합니다. 이 목록은 신규 캐릭터팩의 등록·사용을 제한하는 허용 목록이 아닙니다. 새 팩은 등록·설정 후 바로 사용·테스트하며 별도 심사 대기를 두지 않습니다. 형식·호환성 검사와 자산의 이용·재배포 조건은 적용합니다.

| 모델 ID | 표시 이름 | 출처 저장소 | 고정 커밋 | 포함 경로 | 파츠 수 / 형식 | 라이선스 및 저작자 |
| --- | --- | --- | --- | --- | --- | --- |
| `hanaka-haru` | 하나카 하루 (Hanaka Haru) | `https://github.com/fregmented/hanaka_haru` | `db36f0c823403187a5ddd1286a4a053f1e7e85dd` | `apps/web/public/models/hanaka-haru/` | 43 RGBA PNG · LangCore `rig.json` schema 2 (`996×1328`) | `CC-BY-NC-ND-4.0` · Copyright `fregmented` (`LICENSE.md` 포함) |
| `iruka` | iRUKA(이루카) | `https://github.com/fregmented/iRUKA` | `f7055f127bb5c173759d4931e78a484509b95cf6` | `apps/web/public/models/iruka/` | 41 RGBA PNG · LangCore `rig.json` schema 2 (`864×1152`) | `CC-BY-NC-ND-4.0` · Copyright `fregmented` (`LICENSE.md` 포함) |
| `baek-sundeok` | 백순덕 | `https://github.com/fregmented/baek-sundeok` | `689672b96d405c28013b62f09be8d596be107106` | `apps/web/public/models/baek-sundeok/` | 46 RGBA PNG · LangCore `rig.json` schema 2 (`1080×1440`) | `CC-BY-NC-ND-4.0` · Copyright `fregmented` (`LICENSE.md` 포함) |

### 포함 및 준수 조건

- 각 모델 디렉터리에 원본 `pack.json`, `rig.json`, `avatar.png`, `LICENSE.md`, `parts/*.png`를 수정 없이 보존합니다.
- UI와 메타데이터에 저작자(`fregmented`)와 라이선스(`CC-BY-NC-ND-4.0`)를 표시합니다.
- 상업적 이용 및 저작자 서면 허가 없는 파츠/아트워크 변형 재배포를 금지합니다.

## 4. 테스트 전용 합성 Fixture

| 경로 | 용도 | 라이선스 |
| --- | --- | --- |
| `packages/live2d-adapter/fixtures/synthetic/` | 단위·계약·Playwright E2E 자동 테스트용 100% 자체 생성 최소 `rig.json` + 프로그래밍 생성 PNG | 프로젝트 자체 합성 테스트 데이터 (외부 아트워크 없음) |
