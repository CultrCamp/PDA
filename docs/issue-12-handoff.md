# 이슈 #12 근거 있는 장기 기억과 인격 변화 이력 인계

[근거 있는 장기 기억과 인격 변화 이력을 관리한다](https://github.com/CultrCamp/PDA/issues/12) 구현 기록입니다. Phase 3의 FR-03/10/22, NFR-07/12, ADR-001/005/010/013/017에 대응합니다.

## 구현 범위

- `packages/memory/src/pda_memory/`
  - `model.py`: 기억 5계층(Core/Working/Recent/Long-term/Archive), 6유형(단기/일화/의미/절차/관계/자기), scope(owner_shared/character), fact_kind(explicit/inferred/verified_external), provenance, validity, importance/confidence, revision/link/tombstone, mutable personality traits/version, neutral calibration 계약.
  - `engine.py`: typed proposal 검증, low-confidence skip/review, 자동 core 변경 금지, 추론 자동 사실화 금지, 중복 병합, 상충 링크, optimistic version, tombstone 존중, scope 우선 검색, export. Personality 경험 자격 조건·변화폭/윈도우 한도·사용자 편집/복원.
  - `role.py`: 대화 turn에서 근거 있는 MemoryRole proposal 추출, PersonalityExperienceRole의 bounded mutable trait proposal.
  - `calibration.py`: 중립 컨텍스트 전용 프롬프트, strict JSON 파싱, idempotency·실패·버전 경합 시 기존 상태 보존.
- `packages/persistence/src/pda_persistence/memory.py`, `personality.py`
  - PostgreSQL 기억·리비전·출처·링크·tombstone·검색·export 저장소.
  - PostgreSQL mutable traits 이력, base personality version 이력(암호화), 중립 보정 요청/결과 이력, character version/대화 busy 검증, 감사 로그.
  - `character_store.py`: 캐릭터 생성/성격 수정 시 base version 기록.
  - `postgres.py`: Claim에 character_id와 mutable traits 표현 스냅샷 추가.
- `packages/agent-runtime/src/pda_agent_runtime/neutral_calibration.py`
  - 기존 등록 LLM Router/Gateway를 사용하는 중립 caller. 캐릭터 System prompt·대화 이력·감정/성격 엔진·도구를 컨텍스트에 넣지 않음.
- `apps/worker/src/pda_worker/chat.py`, `runtime.py`
  - 성공한 일반 대화 완료 후 기억 추출·적용과 성격 경험 적용. 실패 시 대화 완료 유지.
- `apps/api/src/pda_api/memories.py`, `personality.py`, `main.py`, `server.py`
  - 기억 검색·생성·상세·이력·링크·수정·고정·삭제·export.
  - 성격 traits 조회·수정·이력·복원, base 이력·복원, 중립 보정 실행·이력.
- `apps/web/src/MemoryView.tsx`, `navigation.ts`, `App.tsx`, `CharacterSettings.tsx`
  - 기억 검색·상세·수정·고정·삭제·내보내기 화면.
  - 성격 변화/base 이력·복원, 중립 보정 실행 UI.

## Migration / rollback

- 0012는 다른 작업에서 이미 사용 중이어서 `0012_character_model_id_format.sql`을 보존하고, 기억은 `0013_memory.sql`, 성격 이력은 `0014_personality_history.sql`로 배치했습니다.
- 0013/0014는 추가형이며 기존 대화·캐릭터 데이터를 삭제하지 않습니다. 0014는 기존 persona/persona_traits를 초기 mutable/base version으로 백필합니다.
- 자동 down migration은 없습니다. 롤백 기본은 확장 스키마·데이터를 보존한 호환 빌드 복귀입니다.

## 검증

- Python 전체: `395 passed, 11 skipped` (PostgreSQL/Redis 전용 테스트 환경 미지정으로 skipped).
- `ruff check .`: 통과.
- `ty check apps/api apps/worker packages tests deploy`: 통과.
- 웹: `npm run typecheck`, `npm run lint`, `npm run build` 통과. `npm test`: 46 passed. 기존 500 kB 번들 경고 유지.
- 단위/API/워커 테스트: 기억 계층·유형·scope·provenance·low confidence·병합/상충/리비전/버전/tombstone/export, personality gold-set 긍정/부정 조건·점진 한도·이력/복원·중립 보정 idempotency/실패/격리, 워커 성공/실패 연동.
- PostgreSQL 통합 테스트(`tests/test_memory_postgres.py`)는 작성했으나 `PDA_TEST_POSTGRES` 미설정으로 아직 실행되지 않았습니다.

## 미검증 및 남은 단계

- 실제 PostgreSQL에서 0013/0014와 저장소·암호화·감사·claim 표현 검증은 환경 설정 후 실행 필요.
- 실제 LLM 중립 보정 호출은 사용자가 지정한 테스트 자격 증명·비용 범위에서 수행하며, 현재는 mock/fake caller로 검증했습니다.
- 웹 UI의 화면 증거와 검증 결과는 아직 기록하지 않았습니다. 별도 확인 대기로 후속 작업을 중단하지 않습니다.
- 이슈 #12의 수용 기준 체크박스 갱신 및 코드 리뷰는 후속 단계입니다.
