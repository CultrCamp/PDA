# 이슈 #10 감정 상태와 아바타 표현 인계

[대화 맥락에 맞는 감정 상태와 아바타 표현을 적용한다](https://github.com/CultrCamp/PDA/issues/10) 구현 및 검증 기록입니다. Phase 2의 FR-03/04/06/15/21, ADR-001/002/005/007/010/011/013/014/017에 대응합니다.

## 구현 위치와 동작

- `packages/emotion/src/pda_emotion/`
  - `model.py`: V[-1,1], A/D/E[0,1], affection/familiarity[0,1] 상태, 제한 proposal/hint, 한도 설정, snapshot/event 계약.
  - `engine.py`: 시간 감쇠, 최대 변화폭 클램프, 장기 관계 별도 step/윈도우 한도, 힌트 허용 목록 검증, 결정론적 expression/motion/gaze/idle/voice style 계획, 단일 소유자 엔진 파사드.
  - `role.py`: Emotion 내부 역할의 결정론적 제한 delta/표현 힌트 proposal. 업무 문맥은 변화폭과 표현을 절제하고, 부재 이벤트는 중립으로 처리한다.
  - `store.py`: 저장소 프로토콜과 테스트·미리보기용 인메모리 저장소(소유권 epoch/lease, 이벤트 idempotency, 임시 모드 비영속).
- `packages/persistence/src/pda_persistence/emotion.py`
  - `PostgresEmotionStore`: 감정/관계 상태·이력·표현 강도 설정 영속화, 단일 소유자 행 잠금/epoch/lease, 중복 이벤트 방지.
- `migrations/0015_emotion.sql`
  - `emotion_state`, `relationship_state`, `emotion_event`, `emotion_engine_owner`, `settings` 추가.
  - `develop` 병합 시 캐릭터 migration(0011~0013)을 보존하고 중복이던 provider typecast migration을 `0014_provider_adapter_typecast.sql`로 재번호한 뒤 emotion migration을 `0015_emotion.sql`로 배치했다. `schema_version`은 `MAX(version)+1`로 삽입한다.
- `apps/worker/src/pda_worker/chat.py`, `runtime.py`
  - 성공한 `chat.completed` 뒤에만 Emotion role proposal을 적용한다. 이벤트 ID는 turn ID 기반 UUID5라 재시도해도 중복 적용되지 않는다. 감정 갱신 실패는 대화 완료를 깨지 않는다.
- `apps/api/src/pda_api/main.py`
  - `GET /api/v1/emotion/state`, `GET /api/v1/emotion/events`, `GET/PUT /api/v1/settings/expression` 추가.
- `apps/api/src/pda_api/speech_output.py`, `voice.py`
  - 검증된 감정 계획과 표현 강도로 TTS voice style을 선택한다. provider가 style을 지원하지 않으면 생략한다.
- `apps/web/src/emotion.ts`, `emotionApi.ts`, `useExpressionIntensity.ts`, `lipSync.ts`
  - 표현 계획 타입·축소·idle 매핑, 서버 설정 동기화, WebAudio RMS 립싱크 버스 구현.
- `apps/web/src/VoicePlayer.ts`, `AvatarStage.tsx`, `App.tsx`, `CharacterSettings.tsx`
  - 재생 클록 기반 AnalyserNode 립싱크, 감정 상태 조회/표시, 표현 강도 설정 UI, voice/motion capability 축소 반영.
- `packages/agent-runtime/src/pda_agent_runtime/persona/main-v1.md`
  - 표현 상태가 결정론적 모델이며 실제 감정·의식을 주장하지 않도록 지침 추가.

## 검증 결과

| 검증 | 결과 |
|---|---|
| Python 전체 | 358 passed, 8 skipped |
| 웹 단위 | 45 passed |
| Live2D adapter 단위 | 13 passed |
| 웹 typecheck / lint / build | 통과 |
| 아바타 E2E (`PDA_PLAYWRIGHT_CHANNEL=msedge`) | 3 passed |
| `ruff check .` / `ty check` | 통과 |
| PostgreSQL 통합 (`tests/test_emotion_postgres.py` 포함) | `PDA_TEST_POSTGRES` 미설정으로 skipped |

감정 엔진 단위 테스트는 범위/최대 변화폭/감쇠/장기 관계 별도 한도/힌트 검증/중립 보정 typed proposal/소유권 경합/재시작 복원/임시 모드/표현 강도 설정을 포함한다. 워커·API·음성 style·웹 매핑/립싱크 테스트도 추가했다.

## 미검증 및 남은 범위

- PostgreSQL에서 `0015_emotion.sql`과 `PostgresEmotionStore`의 실제 실행 검증은 환경 미설정으로 pending이다.
- 성격 말투·System prompt 수정의 **중립 보정 LLM 호출 경로**(#12 계약)는 아직 미구현이다. 이번 작업에서는 중립 보정 결과의 감정 typed proposal이 동일한 범위·변화폭·동시성·소유권 검증을 통과하는 엔진 경계를 구현·검증했다.
- UI 변경에 대한 사용자 검수는 아직 완료되지 않았다.
- 실제 TTS provider의 emotion style 적용 품질·청취 검증은 별도 실검증 범위다.

## migration과 되돌리기

- migration은 추가형이며 기존 테이블을 변경하지 않는다.
- 자동 down migration은 없다. 롤백 시 새 테이블 5개와 schema_version 12 행을 제거해야 하며, 기존 대화/기억 데이터는 영향을 받지 않는다.
- `develop`의 캐릭터 migration(`0011_character_bundles`, `0012_character_registration`, `0013_personality_base_prompt`) 뒤에 provider typecast를 `0014`, emotion을 `0015`로 배치했다. 이미 다른 DB가 중복 `0011` 순서로 적용된 경우 schema_version 재정렬이 필요할 수 있다.
