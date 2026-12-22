# 이슈 #8 음성 대화 인계

[Push-to-Talk으로 말하고 응답을 끊는다](https://github.com/CultrCamp/PDA/issues/8)의 현재 구현과 검증 기록이다. 기준 커밋은 `cc77f496900419f51158f0c8a80410cbf21262c9`이며 Phase 2의 FR-04/06/09, NFR-02/08 및 ADR-002/003/007/010/012에 대응한다. 사용자 요청에 따라 최초 화면을 수정했다. 수동 검수 중 발견한 연결 취소 오류를 수정했으며 검수 완료와 명시적 승인은 아직 남아 있다. 승인 전에는 코드 리뷰·커밋이나 다음 작업 단계로 진행하지 않는다.

## 현재 동작과 구현 위치

- `packages/providers/src/pda_providers/{speech,mock_speech,openai_speech}.py`: 독립 STT/TTS Protocol, 합성 Mock, OpenAI-compatible HTTP 어댑터를 제공한다. 모델은 서버의 기능별 Provider 설정을 따른다. STT는 메모리에서 만든 WAV를 보내고 TTS는 24 kHz 모노 PCM을 스트리밍한다.
- `apps/api/src/pda_api/{voice,voice_providers}.py`: `/api/v1/voice/ws`는 세션·정확한 Origin을 검증하고 유휴 상태와 처리 중에도 인증을 재확인한다. JSON 프레임에 버전·세대 ID·순번을 넣고 PCM은 Base64로 전달한다. 녹음은 최대 60초이며 프레임·오디오 크기를 제한한다.
- 녹음 완료 후 STT 결과를 기존 durable 대화 큐에 자동 제출한다. 인식문 수정·확인 단계는 없다. 기존 단일 LLM Gateway로 텍스트 응답을 생성하고 문장 단위 TTS로 보낸다. STT 실패 시 대화를 제출하지 않으며, TTS 실패 시 텍스트 응답을 유지한다.
- 제출 중 취소가 겹치면 `asyncio.shield`로 제출 결과를 확인한 뒤 생성된 작업에 취소를 요청한다. 결과가 불명확한 제출을 다시 실행하지 않는다. 중지·새 녹음·연결 종료는 세대를 먼저 무효화한다. 원격 LLM 종료가 불명확하면 기존 Gateway 슬롯을 해제하지 않는다. 재연결 시 오디오를 자동 재생하지 않는다.
- `apps/web/src/{VoiceControls.tsx,voice.ts,voice-worklet.ts}`와 `AvatarStage.tsx`: 대화 입력 폼 밖의 작은 아바타 오버레이 dock에서 녹음 시작/완료와 음성 출력 중지를 제어한다. 사용자 조작으로 마이크·AudioContext를 활성화하고 AudioWorklet으로 캡처, WebAudio로 재생한다. 출력 중지는 로컬 재생을 멈추며, 전체 응답 취소는 기존 응답 중지 동작을 따른다. 화면 숨김·오프라인·장치 종료 시 캡처와 재생을 정리한다.
- `ProviderCard.tsx`와 Provider API·저장소: Provider 편집 화면에서 STT 인식 언어와 TTS 음성·말하기 스타일을 저장한다. `ProviderSpeechOptions`로 검증하고 capability별 모델 바인딩에 대응하는 `speech_options` JSONB(`{"schema_version":1,"stt":{"language":...},"tts":{"voice":...,"style":...}}`)에 보존한다. STT 언어 입력은 STT 모델 행, TTS 음성·스타일 입력은 TTS 모델 행에 인접해 배치한다. 새 녹음을 시작하면 서버가 선택한 STT 소스의 언어와 TTS 소스의 음성·스타일을 읽는다. 메인 화면에는 이 설정을 두지 않는다.

원본 오디오는 메모리에서만 다루며 DB·outbox·로그·브라우저 저장소에 보존하지 않는다. 자동 제출한 텍스트에는 기존 대화 저장 정책이 적용된다. 새 의존성은 추가하지 않았다.

## capability와 제약

`GET /api/v1/voice/capabilities`는 설정만 읽으며 외부 제공자를 호출하지 않는다. 실제 음성 처리를 시작할 때 `/models`에서 선택 모델을 확인하지만 모델 목록만으로 STT/TTS 호환성이 검증되지는 않는다. Provider 오류와 미지원 옵션은 명시적으로 실패 처리한다.

음성 목록과 기능 선언은 어댑터 기준이다. 말하기 스타일은 `gpt-4o-mini-tts`를 선택했을 때 편집할 수 있고 단어 timing은 미지원이다. 실제 제공자가 이 기능을 지원하는지는 아직 검증하지 않았다.

음성 사용량을 원자적으로 예약·정산하지 못하므로 Hard 정책 소스는 `quota_unavailable`로 차단한다. Unlimited에서도 제공자 자체 한도는 적용된다. 음성 비용·토큰 정산의 완전성은 미검증이다. 연속 대화·호출어·감정 엔진·립싱크 완성은 이번 PTT 검증 범위에 포함하지 않는다.

## 수동 검수에서 발견한 연결 취소 오류

사용자가 실제 검수 중 `Request cancelled: client disconnected`를 보고했다. 읽기 전용 DB·로그 확인에서 작업 시작은 `04:09:56.767`, lease 만료는 `04:10:04.771`, upstream HTTP 200 헤더 수신은 `04:10:07.965`, 저장소 오류는 `04:10:08.144`였다. 첫 응답을 기다리는 동안 8초 lease를 갱신하지 않아 유효한 작업이 만료됐다.

`PostgresChat.renew_lease()`는 같은 실행 소유자의 실행 중이며 아직 만료되지 않은 작업만 원자적으로 8초 연장하고 heartbeat를 기록한다. `ChatWorker`는 컨텍스트 조회와 첫 토큰 대기 중에도 2초마다 갱신하며, 갱신 I/O 전체를 2초로 제한한다. 완료 기록 직전에도 lease를 다시 확인한다. 갱신 실패나 소유권 상실 시 upstream 처리를 정리하고 완료를 기록하지 않는다. 원격 종료가 불명확한 Gateway 슬롯은 계속 보존한다.

음성 처리의 고정 65초 제한과 대화 추적의 180초 제한도 제거했다. 음성 어댑터는 선택한 Provider의 전체 요청 timeout을 적용하고 대화 추적은 완료·취소·인증 실패까지 기다린다. 추가 원격 추론이나 암묵적 재시도는 하지 않는다. 사용 중인 Bifrost Provider의 저장된 timeout은 `ProviderService`를 통해 60초에서 300초로 변경하고 감사 기록을 남겼다. `.env`의 LLM 기본값 60초는 바꾸지 않았으며 기존 Provider 설정이 우선한다.

회귀 테스트는 lease 30ms·첫 토큰 60ms 조건에서 기존 `ChatUnavailable` 실패를 재현한 뒤 수정 후 통과했다. 소유권 상실 시 upstream을 취소하고 완료 기록 없이 unknown 슬롯을 유지하는 경우도 통과했다. 이번 수정에는 UI 변경이 없다.

## 자동 검증

외부 제공자를 호출하지 않는 합성 fixture 결과다. 아래 개별 Python 항목은 전체 회귀에 포함되며 별도로 합산하지 않는다.

| 검증 | 결과 |
|---|---|
| 전체 Python | 198개 통과, 5개 건너뜀. 격리된 PostgreSQL·Redis 자격 증명이 필요한 테스트는 미실행 |
| 음성 Provider 계약 | 19개 통과: HTTP 오류·timeout·PCM·크기 제한·부분 실패·닫기·옵션 거부 |
| 음성 API | 15개 통과: 자동 제출·취소 경쟁·인증·Origin·세대/순번·재연결·텍스트 fallback·오디오 비영속 |
| 음성 Provider registry / Provider CRUD / migration | 각각 3개 / 4개 / 6개 통과 |
| 웹 단위 / Live2D adapter 단위 | 각각 9개(음성 2개 포함) / 13개 통과 |
| lint·타입·build | lease 수정 후 Python lint·타입 검사 통과. 웹 lint·타입·build는 최종 UI 수정 시 통과 |
| 최종 UI의 Edge E2E | 음성 1개와 Provider 설정 1개 통과 |
| 이전 UI 시점의 Edge E2E | PWA 1개·인증 2개·아바타 3개 통과. 최종 UI 수정 후 재실행한 결과는 아님 |

`postgres.py`는 lease 수정과 함께 포맷을 정리했다. 저장소 전체 `ruff format --check .`에는 기준 커밋부터 있던 미수정 파일 `tests/local_chat_preview.py`, `tests/test_realtime_and_history.py` 2개가 남는다.

최종 음성 E2E는 가짜 마이크와 Mock으로 키보드 시작·자동 제출·재생·출력 중지, 데스크톱/모바일 viewport 및 입력 폼 위치 유지를 확인했다. 실제 마이크 권한 거부와 모바일 재생 정책은 사용자 검수 대상이다. 화면 증거는 다음 경로에 보관했다.

- [데스크톱](C:/Users/kudny/.codex/visualizations/2026/12/21/01a296aa-bb0d-74f3-ba42-05bd2702e37e/voice-desktop.png)
- [모바일 viewport](C:/Users/kudny/.codex/visualizations/2026/12/21/01a296aa-bb0d-74f3-ba42-05bd2702e37e/voice-mobile.png)
- [녹음 중](C:/Users/kudny/.codex/visualizations/2026/12/21/01a296aa-bb0d-74f3-ba42-05bd2702e37e/voice-recording.png)
- [Provider 음성 설정](C:/Users/kudny/.codex/visualizations/2026/12/21/01a296aa-bb0d-74f3-ba42-05bd2702e37e/voice-provider-settings.png)

## 실제 서버에서 사용자 검수

사용자의 명시적 요청으로 `.env` 설정을 사용하는 서버를 `uv run --locked python -m pda_api.server`로 시작했다. 검수 주소는 [https://localhost:9444/app](https://localhost:9444/app)이다. 기존 소유자가 등록돼 있으며 Mock Setup Token을 사용할 필요가 없다.

시작 시 migration 8을 적용했다. lease 수정 후 같은 주소에서 서버를 다시 시작했고 PostgreSQL·Redis 연결과 `/health/ready`의 HTTP 200, `normal`, database `ok`, worker `ready`를 확인했다. 이는 서버 준비 상태 확인이며 수정 후 실제 STT·LLM·TTS 성공을 검증한 결과가 아니다. 에이전트가 독립적인 실제 LLM 테스트를 보내지는 않았다.

이전 unknown 요청은 사용자가 원격 종료를 명시적으로 확인하고 해제를 승인했다. `ProviderService`의 운영자 해제로 해당 요청 ID·owner epoch·사유를 검증하고 감사 기록을 남겼으며 슬롯의 idle 상태를 확인했다. 다른 요청이나 unknown 슬롯을 자동 해제하는 정책은 추가하지 않았다. 사용자는 현재 서버에서 같은 발화를 다시 검수해야 한다.

- [ ] Provider 편집 화면에서 STT 언어와 TTS 음성·스타일을 저장하고 다시 열었을 때 유지되는지 확인한다. 스타일은 지원 모델에서만 편집되는지 확인한다.
- [ ] 메인 설정·확인 폼 없이 아바타 dock만 보이며 좁은 화면에서도 대화 입력줄을 밀거나 가리지 않는지 확인한다.
- [ ] 사용자가 허용한 실제 API 범위에서 녹음을 시작·완료한다. 마이크 활성 상태가 보이고 완료 후 마이크가 꺼지는지, 확인 버튼 없이 인식문이 자동 제출되는지 확인한다.
- [ ] 실제 음성 응답과 출력 중지, 전체 응답 중지, 새 녹음 중단을 확인한다. 이전 세대의 오디오가 늦게 재생되지 않는지 확인한다.
- [ ] 마이크 거부·연결 유실·화면 숨김 이후 안내와 텍스트 대화 fallback을 확인한다. 실제 모바일에서는 사용자 조작 후 재생과 백그라운드 제한도 확인한다.
- [ ] 새 화면에 대한 사용자 검수와 명시적 승인 완료.

실제 유료 API·Provider 호환성·실기기·모바일 PWA·ARM64 검증은 아직 미완료다. 실제 제공자 검수는 사용자가 직접 수행하거나 별도로 허용한 자격 증명·범위에서 진행한다. 인수 기준 체크박스는 증거로 확인한 항목만 갱신하고 수동 검수 대기 항목은 미완료로 남긴다.

## 자동 테스트 재현

서버 수동 검수와 분리해 실행한다. 저장소 루트 기준이며 새 프로그램이나 브라우저를 설치할 필요는 없다.

```powershell
$env:UV_CACHE_DIR = Join-Path (Get-Location) '.uv-cache'
uv run --locked pytest
uv run --locked ruff check .
uv run --locked ty check
```

`apps/web`에서는 다음 명령을 사용한다. E2E가 자체 합성 HTTPS fixture를 실행하며 실제 `.env` 서버를 사용하지 않는다.

```powershell
npm test
npm run lint
npm run typecheck
npm run build
$env:PDA_PLAYWRIGHT_CHANNEL = 'msedge'
npm run test:e2e:voice
npm run test:e2e:providers
```

## migration과 되돌리기

`migrations/0008_provider_speech_options.sql`은 `provider.speech_options` 열을 추가한다. 기본값은 schema version 1, voice `alloy`, language `ko`, style `null`이다. JSONB 객체와 schema version을 제약하고 DB schema version을 8로 올린다. 사용자 요청으로 시작한 실제 `.env` 서버에서 적용됐다.

`migrations/0009_provider_speech_optional_voice.sql`은 `alloy` 기본 voice를 제거하고, `migrations/0010_provider_capability_speech_options.sql`은 `provider.capability_speech_options` 열에 capability-keyed 구조(`{"schema_version":1,"stt":{"language":...},"tts":{"voice":...,"style":...}}`)로 데이터를 이관한 뒤 기존 `provider.speech_options` 열을 삭제해 DB schema version을 10으로 올린다. 모델 바인딩이 없는 capability 항목은 `null`이며, 미설정 voice는 TTS 항목에 키를 두지 않는다. 0010은 열 삭제를 포함하는 단방향 migration이므로 다운그레이드에는 별도 복원 migration이 필요하다.

자동 down migration은 없다. 이전 실행 파일은 schema version 7을 엄격히 확인하므로 코드만 이전 버전으로 바꿔 실행하면 안 된다. 열 삭제나 schema version 수정을 자동으로 수행하지 않는다. 수정 버전을 적용하는 방법을 우선하고, 복원이 필요하면 백업·데이터 보존·삭제 정책을 검토해 사용자가 승인한 절차로 진행한다.

현재 다음 단계는 사용자 수동 검수와 명시적 승인이다. 코드 리뷰·커밋은 아직 하지 않았다. 실제 제공자·모바일 검증과 음성 사용량의 원자적 정산은 별도 범위로 남는다.
