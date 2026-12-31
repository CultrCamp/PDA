# 음성 어시스턴트 모드 스펙

- **출처**: 2026-12-30 사용자 지시(`@to-spec`) — "음성 어시스턴트 모드 만들어. 이때는 텍스트/이미지/화면 입력이 없고, PTT 버튼만 남아있다."
- **관련**: [FR-13](../srs/FR-13.md), [FR-06](../srs/FR-06.md), [FR-17](../srs/FR-17.md), [ADR-019](../adrs/ADR-019.md), [IA](../IA.md), [채팅 화면 디자인 스펙](../design/specs/chat.md), [US-21](../user_story/US-21.md)
- **상태**: 설계 문서. 구현·검증 완료를 뜻하지 않는다.

## Problem Statement

`Normal` 모드의 채팅 입력 영역에는 텍스트 입력창, 파일·이미지 첨부, 카메라, 화면 공유, 전송 버튼과 PTT가 함께 있다. 음성으로만 대화하고 싶을 때도 이 컨트롤들이 모두 보여 입력 영역이 복잡하고, 텍스트·이미지·화면 입력을 실수로 시작할 여지가 있다.

## Solution

`Normal`/`SFW`와 나란히 기기별 화면 모드 `음성 어시스턴트`(`voice`)를 추가한다. 이 모드는 Companion 레이아웃과 캐릭터 Live2D, TTS, PTT 음성 입력을 유지하되, 채팅 입력 영역에는 PTT 버튼만 남긴다. 텍스트 입력, 첨부·이미지 선택, 카메라, 화면 공유, 전송 버튼은 표시하지 않는다.

모드는 `ChatTopBar`에서 전환하고 기기별로 저장한다. 음성 어시스턴트 모드로 들어가면 대기 중인 첨부를 비우고 활성 카메라·화면 공유를 중지한다. `Normal`로 돌아가면 기존 전체 입력 영역이 복구되고, `SFW`는 기존처럼 Live2D·TTS·음성 입력을 비활성화한다. 마이크 권한 거부·STT 미지원·음성 연결 실패 시에도 키보드로 `Normal` 모드로 전환해 텍스트 입력을 사용할 수 있다.

## User Stories

사용자 스토리는 [US-21 — 음성 어시스턴트 모드](../user_story/US-21.md)에 있다.

## Implementation Decisions

- **모드 모델**: 화면 모드 타입은 `normal`, `sfw`, `voice` 세 값이다. 선택값은 기존 기기 로컬 저장 키(`pda:chat-mode`)에 저장하고 서버 전역으로 동기화하지 않는다. 저장값이 없거나 알 수 없는 값이면 `Normal`로 동작한다.
- **전환 UI**: `ChatTopBar`의 화면 모드 그룹에 `Normal`, `SFW`, `음성` 버튼을 둔다. `음성` 버튼은 접근성 이름과 툴팁으로 `음성 어시스턴트 모드`를 제공한다. 선택 상태는 `aria-pressed`로 표현하고 키보드 포커스를 유지한다.
- **레이아웃과 출력**: 음성 어시스턴트 모드는 `Normal`과 같은 Companion 레이아웃을 사용한다. 캐릭터 Live2D, `WidgetRail`, `ChatDrawer`, `ChatTopBar`, 보이스 출력 토글을 그대로 두며 `SFW`처럼 채팅창을 확장하지 않는다. TTS와 보이스 출력 토글은 `Normal`과 동일하게 동작한다.
- **입력 영역**: 음성 어시스턴트 모드의 `ChatComposer`는 PTT 컨트롤과 오류·상태 알림만 렌더링한다. 텍스트 입력창, 첨부 목록·파일 선택, 카메라, 화면 공유·민감영역 가림, 전송 버튼을 렌더링하지 않는다. PTT의 녹음 시작·완료, 마이크 음소거, 상태 안내는 기존 `VoiceControls`를 그대로 사용한다.
- **입력 제한의 실행**: 음성 어시스턴트 모드로 전환할 때 대기 중인 첨부를 비우고 활성 캡처를 `chat_mode_changed` 사유로 중지한다. 이 모드에서는 첨부 업로드와 카메라·화면 공유 시작을 막는다. `Normal`로 돌아가면 기존 첨부·캡처 계약이 복구된다.
- **모드 전환과 초안**: `Normal`↔음성 어시스턴트 전환은 작성 중인 텍스트 초안을 유지한다. 음성 어시스턴트에서 `SFW`로 전환하면 기존 `SFW` 계약대로 Live2D·TTS·음성 입력을 비활성화한다. `SFW`에서 음성 어시스턴트로 전환하면 온라인·인증·대화가 준비된 경우 PTT와 TTS를 다시 사용할 수 있다.
- **서버 계약**: 음성 어시스턴트 모드는 새 서버 모드를 추가하지 않는다. 이 모드의 텍스트 턴 요청과 PTT 음성 세션은 기존 `normal` 모드로 전달해 TTS를 유지한다. 서버 TTS 합성 생략은 기존처럼 `sfw`에만 적용한다.
- **음성 실패 안내**: 음성 어시스턴트 모드에서 마이크 권한 거부, STT 미지원, 음성 연결 종료가 발생하면 상태 문구가 `Normal` 모드에서 텍스트를 사용하도록 안내한다. 모드 전환 컨트롤은 항상 키보드로 접근할 수 있어 음성 입력 없이도 모든 기능을 사용할 수 있다.
- **문서 정합화**: [FR-13](../srs/FR-13.md)의 화면 모드 요구사항과 검증 기준, [FR-06](../srs/FR-06.md)의 PTT 계약, [ADR-019](../adrs/ADR-019.md) 추가 승인, [IA](../IA.md), [채팅 화면 디자인 스펙](../design/specs/chat.md)을 함께 갱신한다.
- **범위 밖**: 서버 턴·음성 프로토콜의 모드 enum 확장, DB 스키마·마이그레이션, 연속 대화·호출어·VAD, PTT 누르는 방식 변경, 음성 어시스턴트 모드의 첨부·카메라·화면 공유 허용, 모드의 서버 전역 동기화, Penpot 정적 시안 갱신.

## Testing Decisions

- **좋은 테스트의 기준**: 외부에서 관찰 가능한 계약만 확인한다. 컴포넌트 내부 상태 이름이 아니라 음성 어시스턴트 모드에서 PTT만 렌더링되는지, 금지된 입력 컨트롤이 없는지, 모드가 기기별로 저장·복원되는지, `Normal`/`SFW` 기존 동작이 유지되는지를 본다.
- **Seam 1 — 웹 컴포넌트 렌더링 테스트(최상위 seam)**: 기존 `react-dom/server`와 Vite SSR 로더 선례를 따라 `ChatComposer`를 음성 어시스턴트 모드로 렌더링해 PTT 버튼만 입력 컨트롤로 존재하고 텍스트·첨부·카메라·화면 공유·전송 컨트롤이 없음을 확인한다. 같은 테스트에서 `ChatTopBar`가 세 번째 모드 버튼을 노출하고 보이스 출력 토글이 활성 상태임을 확인한다.
- **Seam 2 — 기기 설정 단위 테스트**: 기존 `devicePrefs` 테스트 seam에서 `voice` 값의 저장·복원, 알 수 없는 값의 `Normal` 폴백, 저장소 실패 시 안전 동작을 확인한다.
- **Seam 3 — 실제 서버 기반 Playwright E2E**: 기존 `sfw-and-viewport` E2E seam에서 음성 어시스턴트 모드 전환, `data-mode="voice"`, Live2D 유지, 입력 컨트롤 제거, 새로고침 후 모드 유지, `Normal` 복귀 시 입력 영역 복구를 확인한다. PTT·TTS·`SFW` 서버 TTS 생략은 기존 `voice` E2E가 담당한다.
- 새 테스트 seam을 만들지 않는다. 서버 API·DB 계약을 변경하지 않으므로 서버 테스트는 추가하지 않는다.

## Out of Scope

- 서버 `POST /api/v1/turns` 및 음성 WebSocket의 `mode` enum에 `voice` 추가.
- DB 스키마·마이그레이션·설정 저장소 변경.
- 연속 대화, 호출어, VAD, 자동 재생 등 새 음성 파이프라인.
- PTT 버튼을 누르고 있는 동안 녹음하는 방식으로 변경.
- 음성 어시스턴트 모드에서 파일·이미지 첨부, 카메라, 화면 공유 제공.
- 화면 모드의 서버 전역 동기화와 다른 기기 전파.
- Penpot `PDA` 정적 시안·컴포넌트 갱신.
- `Normal`/`SFW`의 기존 레이아웃·TTS·입력 계약 변경.

## Further Notes

### 요구사항 보존 대응표

| 원문 및 승인 근거 | 보존할 동작·제약 | 변경 후 위치 또는 담당 이슈 | 처리 상태와 변경 승인 근거 | 검증 기준·증거 |
| --- | --- | --- | --- | --- |
| [FR-13.26](../srs/FR-13.md), [FR-13.28](../srs/FR-13.md) (화면 모드는 `Normal`/`SFW` 2종, 기기별 저장, 알 수 없는 값은 `Normal`) | `Normal`/`SFW` 구분, `ChatTopBar` 전환, 기기별 저장, 4개 구 모드 제거 | [FR-13.26](../srs/FR-13.md), [FR-13.28](../srs/FR-13.md), [FR-13.51](../srs/FR-13.md)~[FR-13.53](../srs/FR-13.md) | 변경: 세 번째 `음성 어시스턴트` 모드 추가 (2026-12-30 사용자 지시) | `apps/web/tests/device-prefs.test.ts`, `apps/web/tests/chat-composer.test.ts`, `apps/web/e2e/sfw-and-viewport.spec.ts` |
| [FR-13.27](../srs/FR-13.md), [FR-13.29](../srs/FR-13.md) (`SFW` Live2D·TTS·음성 입력 비활성, 서버 TTS 생략) | `SFW` 레이아웃 확장, TTS·음성 입력 비활성, 서버 TTS 생략 | [FR-13.27](../srs/FR-13.md), [FR-13.29](../srs/FR-13.md) 유지 | 유지 | 기존 `apps/web/e2e/sfw-and-viewport.spec.ts`, `apps/web/e2e/voice.spec.ts` |
| [ADR-019](../adrs/ADR-019.md) `ChatComposer` 입력 구성(텍스트·첨부·화면 공유·PTT·전송) | `Normal`/`SFW`의 기존 입력 구성과 전송 대기·접근성 계약 | [ADR-019](../adrs/ADR-019.md) 추가 승인, [FR-13.51](../srs/FR-13.md) | 변경: 음성 어시스턴트 모드에서 PTT만 표시, 나머지 모드 유지 (2026-12-30 사용자 지시) | `apps/web/tests/chat-composer.test.ts`, `apps/web/e2e/sfw-and-viewport.spec.ts` |
| [FR-17](../srs/FR-17.md) 첨부·카메라·화면 공유 계약 | `Normal`의 첨부·캡처 계약과 보안 불변식 | [FR-17](../srs/FR-17.md) 유지, [FR-13.51](../srs/FR-13.md) | 유지: 음성 어시스턴트 모드에서는 숨김·중지·시작 차단만 추가 | 기존 `tests/test_attachment_api.py`, `apps/web/e2e/capture.spec.ts` |
| [FR-06](../srs/FR-06.md) PTT·TTS·barge-in 계약 | 기존 PTT 녹음·전사 제출·응답 스트리밍·TTS 계약 | [FR-06](../srs/FR-06.md) 유지·명시 | 유지: 음성 어시스턴트 모드도 같은 파이프라인 사용 | 기존 `tests/test_voice_api.py`, `apps/web/e2e/voice.spec.ts` |
| [IA §6](../IA.md) "음성 없이 모든 기능 접근 가능" | 음성 입력 없이도 모든 기능 조작 | [IA §6](../IA.md), [FR-13.53](../srs/FR-13.md) | 유지: 키보드로 `Normal` 전환해 텍스트 입력 사용 | `apps/web/tests/chat-composer.test.ts`, E2E 모드 전환 |
| 서버 턴·음성 프로토콜의 `mode` 계약 | 기존 `normal`/`sfw` 요청 계약과 DB 비변경 | 이 스펙, 구현 | 유지: `voice`는 요청 시 `normal`로 전달 | 기존 서버 테스트, 코드 diff |

- 이 스펙은 로컬 문서로 기록하며, `to-spec` 규칙에 따라 GitHub 이슈는 만들지 않았다.
- 구현과 검증 결과는 [ROADMAP](../ROADMAP.md)의 2026-12-30 변경 기록에 남긴다.
