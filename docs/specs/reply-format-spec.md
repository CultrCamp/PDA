# 대화 응답 포맷과 위젯 계약 — ADR-015 개정 스펙

- **출처**: 2026-12-26 사용자 지시(`@to-spec`) — 현재 구현을 정본으로 ADR-015를 개정한다.
- **관련**: [ADR-015](../adrs/ADR-015.md), [FR-06](../srs/FR-06.md), [FR-11](../srs/FR-11.md), [US-11](../user_story/US-11.md)
- **상태**: 설계 문서. 이 문서의 개정은 구현·검증 완료를 뜻하지 않는다. 2026-12-31 통합 로깅 진단 추가는 응답 계약을 바꾸지 않으며 [ADR-046 검증 기록](../adrs/ADR-046.md#검증-기록)을 따른다.

## Problem Statement

[ADR-015](../adrs/ADR-015.md)는 2026-12-22 승인 당시 채팅 모델 응답을 "버전된 structured content parts 배열"로, 실시간 계약을 "parts 이벤트"로, 저장을 "모델 응답 전체는 이스케이핑 후 저장"으로 적었다. 이후 구현은 JSONC 봉투(`version`, `chat`, `voice`, `parts`) 스트리밍, 파서 폴백, parts 검증과 위젯 렌더, `chat.part` 이벤트, 도구 실행 루프까지 확장됐다.

ADR-015만 읽으면 현재 응답 포맷·이벤트 이름·저장 범위·도구 루프 한도를 알 수 없고, 일부 문구는 구현과 다르다. 문서를 읽는 개발자와 검토자는 어느 서술이 현행 계약인지 판단하려고 코드를 다시 추적해야 한다. 현재 동작을 정본으로 ADR-015를 개정해 결정 기록과 구현이 같은 계약을 가리키게 한다.

## Solution

ADR-015의 기존 결정 문구와 2026-12-25 "Main 채팅과 렌더 도구의 연결"은 이력으로 보존한다. 상태 줄에 개정 사실을 적고 `## ADR-015 추가 승인` 섹션을 덧붙여, 현재 구현을 정본으로 응답 봉투, 스트리밍 파싱과 폴백, parts 검증, 이벤트와 전송 순서, 저장 범위, 도구 실행 루프, 검증 기준을 정의한다. 추가 승인 섹션은 이전 서술과 다르면 우선한다.

위젯 읽기 전용, 3경로 렌더, 렌더 실패 시 텍스트 폴백, 보안, 자동 반영 결정은 바꾸지 않는다. 위젯 표시 계약은 [ADR-019](../adrs/ADR-019.md)를 정본으로 하는 WidgetRail 전용이며 placement는 제거한다([ADR-038](../adrs/ADR-038.md), 2026-12-27 사용자 지시). 레거시 placement 입력은 무시한다. 2026-12-26 스펙 개정은 런타임 코드와 프롬프트를 바꾸지 않았고, 2026-12-27 ADR-038 placement 제거는 런타임 코드와 프롬프트를 갱신한다.

## User Stories

사용자 스토리는 [US-11 — ADR-015 개정: 현재 구현 기준 대화 응답·위젯 계약](../user_story/US-11.md)에 있다.

## Implementation Decisions

- **개정 방식**: 기존 ADR을 지우거나 새 번호를 만들지 않는다. [ADR 작성 및 유지보수 지침](../agents/general/adr_authoring.md)에 따라 기존 파일에 `## ADR-015 추가 승인` 섹션을 붙이고, 상태 줄에 2026-12-26 사용자 지시(`@to-spec`) 개정임을 적는다. 기존 2026-12-22 결정과 2026-12-25 추가 명세는 그대로 둔다.
- **우선순위**: 추가 승인 섹션은 응답 봉투·스트리밍·이벤트·저장 범위·검증 기준에서 이전 서술과 다르면 우선한다. 위젯 엔진·3경로·읽기 전용·렌더 실패 폴백·보안·자동 반영과 도구 연결 결정은 기존 서술을 유지한다. 위젯 표시 위치는 [ADR-019](../adrs/ADR-019.md)를 정본으로 WidgetRail 전용이며 placement는 제거한다([ADR-038](../adrs/ADR-038.md)).
- **응답 봉투**: Main의 일반 채팅 응답은 `version`(항상 1), `chat`(화면·이력 표시 텍스트), `voice`(TTS 발음형 텍스트), `parts`(순서 있는 버전된 content parts)를 가진 JSONC 객체다. text part의 연결 문자열은 `chat`과 같아야 한다. widget part는 template(`widget_id`, `data`), guideline(`widget_id`, `source`, `data`), generated(`template`, `data`) 모드를 가지며 표시 위치를 선택하지 않는다. 모든 widget part는 WidgetRail에 표시하고 레거시 `placement` 키는 입력에서 무시한다. 렌더할 수 없거나 데이터가 없는 위젯은 생략하고 텍스트를 유지한다. 일반 채팅이 아닌 도구 호출 응답에는 템플릿을 강제하지 않는다.
- **스트리밍 파싱과 폴백**: 서버는 text delta를 증분 파싱해 `chat`과 `voice`를 디코딩 즉시 각각 발행한다. 코드 펜스, JSONC 주석, 후행 쉼표, 임의 필드 순서, 중첩 part 컨테이너, 문자열 이스케이프와 surrogate pair를 처리한다. JSONC가 아닌 응답은 전체 텍스트를 `chat`과 `voice`로 사용한다. `chat`/`voice` 한쪽만 없으면 다른 쪽을 복제하고, 둘 다 없고 text part가 있으면 text part를 이어 붙인다. `parts` 파싱 실패는 `parts_error`로 표시하고 `chat`을 보존한 채 text-only로 폴백한다. `version` 파싱 실패는 `-1`로 표시한다. 한 모델 시도의 응답 텍스트가 16,000자를 넘으면 실패한다.
- **parts 검증**: 버전은 1 또는 미지정만 허용하고 part 수는 최대 16개다. text part 연결이 `chat`과 다르거나 알려진 part가 스키마에 맞지 않으면 위젯을 모두 버리고 `chat` 기반 text-only로 폴백한다. 알 수 없는 part 타입은 문자열 `text` 필드가 있으면 보존하고 없으면 버린다. text part 없이 widget part만 있으면 `chat` text part를 맨 앞에 삽입한다. widget 모드별 필수·금지 필드(template은 `widget_id` 필수, guideline은 `source` 필수, generated는 비어 있지 않은 `template` 필수)와 템플릿 길이 상한(65,536자)을 검증한다.
- **이벤트와 순서**: 대화 이벤트는 `chat.queued`, `chat.started`, `chat.delta`, `chat.voice`, `chat.part`, `chat.completed`, `chat.failed`, `chat.cancelled`다. `chat` 텍스트는 `chat.delta`, `voice`는 `chat.voice`로 스트리밍한다. 렌더를 마친 위젯은 턴 종료 이벤트 전에 `chat.part`로 한 번만 보내고 완료와 같은 트랜잭션에서 저장·발행한다. 취소·barge-in 세대는 위젯 part와 지연 이벤트를 발행하지 않는다(ADR-007/013, FR-06).
- **저장**: assistant 메시지 본문은 화면에 표시한 텍스트(`intermediate_chat + chat`)이고 part는 text part와 렌더 완료된 widget record다. widget record는 정제 HTML, 템플릿 해시, 위젯 버전, mode, widget_id를 가진 `WidgetPart`와 템플릿·가이드라인·`source`·`data`를 보존한다. 다른 기기와 이력은 저장된 part를 재생하며 도구를 다시 실행하지 않는다. 모델의 원본 JSONC 응답 원문은 대화 저장소에 저장하지 않고, 통합 로깅의 `server.logging.log_raw_model_jsonc: true`(기본 `false`)인 경우 격리된 콘텐츠 sink에만 남긴다(`chat_logging` 원문과 같은 방식의 trace 기반 dedup key로 중복 방지). 임시 대화는 영속 저장하지 않는다(ADR-011). 렌더 실패·타임아웃 시 해당 위젯만 건너뛰고 text part가 없으면 `chat` text part를 보충한다.
- **도구 실행 루프**: Main은 한 턴에서 최대 4번의 모델 시도와 최대 8번의 도구 호출을 실행한다. 첫 시도는 턴 요청 ID를, 이후 시도는 새 요청 ID를 쓴다. Provider 응답이 끝나 단일 Gateway 슬롯을 반환한 뒤 도구를 순서대로 실행하고 다음 추론은 슬롯을 다시 얻어 시작한다. 도구 실행 중에는 슬롯을 점유하지 않는다. 도구 호출을 반환한 시도의 assistant 원문과 `tool_calls`, 도구 결과는 다음 모델 요청 메시지로 전달한다. 도구 호출 전후의 사용자용 중간 문장과 최종 답변은 같은 텍스트 스트림으로 전달하고 중간 문장은 최종 저장 텍스트 앞에 붙인다. 도구 호출 조각과 내부 요청·결과 메시지는 채팅으로 내보내거나 이력에 저장하지 않는다. 스텝·도구 호출 한도 초과와 도구 호출 조립 오류는 `ToolLoopError`로 실패 처리하고 취소 확인은 다음 스텝과 각 도구 실행 전에 한다.
- **정본 근거**: 현재 구현의 근거는 Main 프롬프트(`main-v1.md`), `ReplyStreamParser`, `validate_reply_parts`, 채팅 워커의 part 렌더·저장 흐름, `PostgresChat.finish`, `MainAgent.run_turn`, 그리고 [FR-06](../srs/FR-06.md)이다. 프롬프트 사본은 런타임과 에이전트 패키지에 같은 내용으로 존재한다.
- **문서 범위**: 2026-12-26 개정은 ADR-015와 이 스펙, 사용자 스토리 문서만 다룬다. FR-06·AGENT_SPEC·DATA_MODEL·IA·SECURITY와 런타임 코드·프롬프트는 수정하지 않는다. FR-06의 `widget` 표현과 추가 승인 섹션의 `parts`(widget part) 표현 차이는 후속 문서 정리 항목으로 기록한다.
- **로깅 진단과 응답 계약(2026-12-31, [ADR-046](../adrs/ADR-046.md))**: `reply_format` JSONC 파서는 응답 포맷·프롬프트·검증 규칙을 바꾸지 않고 `reply.parse.finished` 구조화 진단(파싱 버전, `chat`/`voice` 존재·길이·복제 여부, `parts` 개수·타입·검증, 레거시 `widget` 존재·무시 여부, `parts_error`, `mode`, 복구 경로)만 기록한다. 진단 필드에는 원문을 담지 않으며, 원본 JSONC 응답은 `server.logging.log_raw_model_jsonc: true`일 때만 격리된 콘텐츠 sink로 가고 `chat_logging`의 원문과 같은 방식의 trace 기반 dedup key로 중복 저장을 피한다. 이 진단 추가는 응답 계약을 변경하지 않는다. 현재 운영 부팅 경로는 `log_raw_model_jsonc`와 `content_file`을 정책에 주입하지 않으므로 운영 부팅에서의 원본 JSONC 콘텐츠 sink 저장은 미배선·미검증이다(파서 진단·정책·훅은 단위 테스트로 검증).
- **발행 규칙**: 프로젝트 규칙상 `to-spec`은 GitHub 이슈를 만들지 않는다. 이 스펙 문서가 설계 정본이다.

## Testing Decisions

- **좋은 테스트의 기준**: 외부에서 관찰 가능한 동작만 확인한다. 이 개정은 문서 작업이므로, 개정 문구가 가리키는 현재 구현 동작을 기존 경계 테스트로 확인하고 변경 문서의 링크·앵커·목록 정합성을 별도로 검증한다. 코드 변경이 없으므로 새 테스트 seam을 만들지 않는다.
- **문서 검증 seam (1회성 검증)**:
  - 변경한 Markdown의 상대 링크와 앵커가 실제 파일·제목과 일치하는지 확인한다.
  - ADR 목록([docs/adrs/README.md](../adrs/README.md), [docs/ADR.md](../ADR.md))의 행 수와 파일 수가 그대로인지, 새 ADR 번호를 만들지 않았는지 확인한다.
  - 사용자 스토리 목록([docs/user_story/README.md](../user_story/README.md), [docs/USER_STORY.md](../USER_STORY.md))에 US-11이 추가되고 행 수와 파일 수가 일치하는지 확인한다.
  - ADR-015 제목·상태·추가 승인 섹션 머리말이 ADR 작성 및 유지보수 지침의 형식과 맞는지 확인한다.
- **구현 정본 확인 seam (기존 pytest 경계, 코드 변경 없음)**:
  - `tests/test_reply_format.py`: JSONC 봉투 스트리밍, 코드 펜스·주석·후행 쉼표·필드 순서, 문자 단위 스트리밍, 평문·필드 누락·parts 오류·빈 응답 폴백, text part 기반 `chat` 유도.
  - `tests/test_parts.py`: 버전·개수·text 연결 일치·widget 모드별 payload 검증과 text-only 폴백.
  - `tests/test_widget_engine.py`, `tests/test_widget_persistence.py`: 3경로 렌더, 렌더 실패 폴백, 저장·이력 재생, `chat.part` 순서, 취소 시 part 미발행.
  - `tests/test_chat_worker.py`, `tests/test_chat_tool_loop.py`, `tests/test_chat_widget_tool.py`, `tests/test_chat_tool_boundaries.py`: 스트리밍 이벤트, 도구 루프, 중간 문장 결합, 한도·취소, `widget.render` 연결.
- **로깅 진단 정합성 seam (2026-12-31)**: `tests/test_reply_format.py`가 `reply.parse.finished` 진단 필드·원문 미기록·`log_raw_model_jsonc` 콘텐츠 sink 훅·dedup을, `tests/test_logging_before_after.py`·`tests/test_logging_e2e_trace.py`가 JSONC `parts_error` 진단과 응답 계약 불변을 확인한다. 2026-12-31 실행 결과: `uv run pytest tests/test_logging_*.py -q` → `489 passed, 1 skipped`(Windows 호스트의 POSIX 권한 비트 검사 1건 skip, 응답 계약과 무관), `uv run ruff check apps packages tests` → `All checks passed!`, `uv run ty check packages/logging` → `All checks passed!`. 상세·미검증 항목은 [ADR-046 검증 기록](../adrs/ADR-046.md#검증-기록)을 따른다.
- **수동 검증**: 별도 브라우저 검증은 필요하지 않다. 개정 전후 ADR-015 문구와 구현·FR-06을 직접 대조하고, 실행한 테스트 명령과 결과를 작업 요약에 남긴다.

## Out of Scope

- 런타임 코드·프롬프트·DB 스키마·마이그레이션 변경.
- 새로운 응답 포맷이나 위젯 모드 결정. 현재 구현에 없는 기능 추가.
- ADR-015를 Superseded/Deprecated로 표시하거나 새 ADR 번호를 만드는 일.
- 위젯 엔진·샌드박스·sanitize·CSP 정책 변경.
- Specialist 역할(emotion, memory, research, infrastructure, secretary, proactive)의 strict JSON 출력 포맷 개정.
- FR-06·AGENT_SPEC·DATA_MODEL·IA·SECURITY의 표현 정리(예: FR-06의 `widget` 표현).
- GitHub 이슈 생성 또는 기존 이슈 갱신(`to-spec` 규칙).

## Further Notes

### 요구사항 보존 대응표

| 원문 및 승인 근거 | 보존할 동작·제약 | 변경 후 위치 또는 담당 이슈 | 처리 상태와 변경 승인 근거 | 검증 기준·증거 |
| --- | --- | --- | --- | --- |
| [ADR-015](../adrs/ADR-015.md) 2026-12-22 결정 1 (structured content parts, JSON 스키마 검증, 텍스트 폴백) | 응답은 structured parts를 포함하고 서버가 검증하며 실패·미지원 part는 텍스트로 폴백 | ADR-015 추가 승인 "응답 봉투"·"parts 검증" | 유지·구체화 (2026-12-26 사용자 지시 `@to-spec`) | `test_reply_format.py`, `test_parts.py` |
| ADR-015 2026-12-22 결정 1 (parts 이벤트, 텍스트 스트리밍, 위젯 완료 시 1회 전송) | 텍스트 스트리밍, 위젯 part는 렌더 완료 시 1회 전송 | ADR-015 추가 승인 "이벤트와 스트리밍 순서" (`chat.delta`, `chat.voice`, `chat.part`) | 유지·이벤트 이름 구체화 | `test_widget_persistence.py`, `test_chat_worker.py` |
| ADR-015 2026-12-22 결정 2~5 (읽기 전용, placement, 3경로, 데이터 흐름) | 위젯 읽기 전용, template/guideline/generated, 데이터 도구→`widget.render` | ADR-015 2026-12-27 추가 승인, [ADR-019](../adrs/ADR-019.md), [ADR-038](../adrs/ADR-038.md) | 부분 변경: 표시 위치는 WidgetRail 전용이고 placement 제거, 레거시 입력 무시 (2026-12-27 사용자 지시) | `test_widget_engine.py`, `test_chat_widget_tool.py` |
| ADR-015 2026-12-22 결정 6 (정제 HTML·템플릿/데이터 저장, 모델 응답 전체 저장) | 정제 HTML과 템플릿/가이드라인·데이터 저장, 다른 기기 렌더 | ADR-015 추가 승인 "저장" | 부분 변경: 표시 텍스트와 part만 저장하고 원본 LLM 응답은 비저장 (2026-12-26 사용자 지시) | `test_widget_persistence.py`, `test_chat_worker.py` |
| ADR-015 2026-12-22 결정 7~9 (렌더 실패 폴백, 보안, 자동 반영) | 실패 시 텍스트 유지, 샌드박스·sanitize·CSP, 별도 승인 없음 | ADR-015 기존 결정 유지 | 유지 | `test_widget_engine.py`, 보안 테스트 |
| ADR-015 2026-12-25 "Main 채팅과 렌더 도구의 연결" | 슬롯 반환 후 순차 도구 실행, `widget.render` 결과 직접 첨부, 병렬·자율 작업 제외 | ADR-015 기존 섹션 유지 + 추가 승인 "도구 실행 루프" | 유지·한도 구체화 | `test_chat_tool_loop.py`, `test_chat_tool_boundaries.py` |
| [FR-06](../srs/FR-06.md) 일반 JSONC 응답·도구 실행 MUST | `chat`/`voice` 사용, 한쪽 누락 폴백, 평문 처리, 위젯 서버 검증, 도구 호출 형식 비강제 | FR-06 유지, ADR-015 추가 승인에서 구체화 | 유지 | `test_reply_format.py`, `test_chat_worker.py` |

### 참고

- [ADR-015](../adrs/ADR-015.md)는 2026-12-22 원 결정을 보존하고, 2026-12-26 추가 승인 섹션을 추가한다. 추가 승인 섹션이 응답 포맷·이벤트·저장·검증 기준에서 이전 문구보다 우선한다.
- 구현 근거: Main 프롬프트(`main-v1.md`), `ReplyStreamParser`, `validate_reply_parts`, `WidgetSpecPart`/`WidgetPart`/`WidgetRecord`, 채팅 워커의 part 렌더 흐름, `PostgresChat.finish`, `MainAgent.run_turn`, `chat_outbox` 이벤트 타입.
- 런타임 프롬프트(`persona/main-v1.md`)와 에이전트 패키지의 Main 프롬프트 사본 두 곳은 같은 내용이다.
- `reply_format.py` 모듈 docstring은 이전 `widget` 키 예시를 언급하지만 실제 구현은 `parts`를 사용한다. 코드 변경은 이번 범위 밖이다.
- FR-06의 `widget` 표현은 실제 응답 키 `parts` 안의 widget part와 이름이 다르다. 요구사항 의미는 유지되므로 이번 개정에서는 기록만 한다.
- 검증 기록: 실행한 테스트 명령과 결과는 작업 요약에 남긴다.
