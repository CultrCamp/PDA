# OpenAI 호환 `/realtime` Provider와 서버 WebRTC·WebSocket 전송 스펙

- **출처**: 2026-12-31 사용자 지시(`@to-spec`) — "OpenAI 호환 `/realtime` 프로바이더를 설계한다. WebRPC 및 WS 통신을 지원한다. 음성입력 및 텍스트(이미지 첨부시 이미지도 같은 요청에) 입력이 함께 지원되어야 하며, 출력은 텍스트 및 음성 출력이 동시에 지원되어야 한다." 같은 날 추가 지시: "`/realtime` provider에 stt/llm/tts는 기본 capability로 지원되며, vision은 선택 capability로 지원된다." 같은 날 확인: `WebRPC`는 OpenAI Realtime API의 WebRTC 전송이며, 연결은 서버↔provider WebRTC(브라우저는 기존 BFF 유지), 선택된 realtime provider가 필요한 capability를 모두 덮으면 음성·텍스트 통합 대화 턴 전체를 하나의 realtime 세션으로 처리한다.
- **관련**: [FR-06](../srs/FR-06.md), [FR-14](../srs/FR-14.md), [FR-17](../srs/FR-17.md), [FR-23](../srs/FR-23.md), [ADR-003](../adrs/ADR-003.md), [ADR-007](../adrs/ADR-007.md), [ADR-012](../adrs/ADR-012.md), [ADR-014](../adrs/ADR-014.md), [ADR-015](../adrs/ADR-015.md), [ADR-019](../adrs/ADR-019.md), [ADR-024](../adrs/ADR-024.md), [ADR-040](../adrs/ADR-040.md), [ADR-047](../adrs/ADR-047.md), [ADR-048](../adrs/ADR-048.md), [US-28](../user_story/US-28.md)
- **상태**: 설계 문서. 구현·검증 완료를 뜻하지 않는다.

## Problem Statement

현재 AI Provider는 REST 기반 OpenAI-compatible 소스(`/v1/models`, `/v1/chat/completions`, `/v1/audio/transcriptions`, `/v1/audio/speech`)와 독립 TTS(TypeCast), 번들 온디바이스 STT(tinyasr)만 안다. 음성 대화는 STT → LLM → TTS의 세 단계를 각각 다른 Provider·모델로 처리하므로 단계마다 왕복 지연과 설정 부담이 생기고, 음성 입력과 텍스트·이미지 입력을 한 요청에서 받아 텍스트와 음성을 함께 내는 OpenAI-compatible `/realtime` 엔드포인트(WebSocket·WebRTC 이벤트 프로토콜)를 등록·선택할 수 없다. `/realtime` Provider를 `stt`·`llm`·`tts` 기본 capability와 선택 `vision` capability로 등록하고, 이 Provider가 턴에 필요한 capability를 모두 덮을 때 하나의 realtime 세션으로 턴을 처리할 수 있어야 한다.

또한 WebRTC 전송을 브라우저가 Provider에 직접 연결하면 기존의 "모든 LLM 요청은 서버에서만 처리"·"키를 프론트엔드에 노출하지 않는다" 불변식이 깨진다. 전송은 서버가 Provider와 맺고, 브라우저는 기존의 인증된 BFF 음성 WebSocket과 SSE 이벤트를 그대로 사용해야 한다.

## Solution

`openai_realtime`이라는 코드 소유 Provider Adapter를 추가한다. 이 Adapter는 OpenAI-compatible `/realtime` 엔드포인트에 **서버에서** 연결해 **WebSocket**과 **WebRTC** 두 전송을 지원한다. Provider는 `stt`·`llm`·`tts`를 기본 capability로 가지며 `vision`은 사용자가 켜고 끄는 선택 capability다.

선택된 realtime Provider가 턴에 필요한 capability(`llm`, 음성 출력 시 `tts`, 서버 STT 음성 입력 시 `stt`, 이미지 전송 시 `vision`)를 모두 덮으면, 그 턴은 STT → LLM → TTS 3단계 대신 **하나의 realtime 세션**으로 처리된다. 입력은 음성 오디오 또는 텍스트이며, 텍스트에 이미지 첨부가 있으면 같은 요청의 같은 사용자 메시지에 `input_image`로 함께 보낸다. 출력은 텍스트(전사)와 음성이 같은 응답에서 함께 제공된다. 음성 출력이 꺼져 있거나 `SFW`이면 텍스트만 요청한다.

realtime Provider가 턴의 capability를 모두 덮지 못하면 기존 파이프라인이 유지되고, Adapter는 capability별 계약(`LLMProvider`·`STTProvider`·`TTSProvider`·`VisionProvider`)을 각각 realtime 세션으로 구현해 선택된 capability만 사용한다.

대화 이력·기억·감정·성격·도구 실행·위젯·영속화·barge-in·세대 무효화·요청 큐·단일 LLM 슬롯·사용량 원장·로그 마스킹은 계속 서버가 관리한다. 브라우저는 기존 인증된 음성 WebSocket과 이벤트 스트림을 그대로 사용하며 프로토콜 변경이 없다.

## User Stories

사용자 스토리는 [US-28 — OpenAI 호환 `/realtime` Provider와 서버 WebRTC·WebSocket 전송](../user_story/US-28.md)에 있으며, 같은 목록을 아래에 둔다.

1. 소유자로서 OpenAI-compatible `/realtime` 엔드포인트를 AI Provider로 등록하고 싶다. 그래서 별도 프록시 없이 realtime 모델을 쓸 수 있다.
2. 소유자로서 realtime Provider가 `stt`·`llm`·`tts`를 기본 capability로 갖길 원한다. 그래서 세 기능을 한 Provider에서 함께 선택할 수 있다.
3. 소유자로서 realtime Provider의 `vision` capability를 선택적으로 켜고 끌 수 있길 원한다. 그래서 이미지 입력을 realtime 세션에서 직접 처리할지 별도 Vision 경로를 쓸지 고를 수 있다.
4. 소유자로서 realtime 세션 모델과 입력 전사 모델을 각각 지정하고 싶다. 그래서 모델별로 전사와 응답을 따로 고를 수 있다.
5. 소유자로서 realtime Provider의 전송을 WebSocket으로 선택할 수 있길 원한다. 그래서 WebRTC를 지원하지 않는 엔드포인트도 쓸 수 있다.
6. 소유자로서 realtime Provider의 전송을 WebRTC로 선택할 수 있길 원한다. 그래서 WebRTC만 제공하는 엔드포인트나 WebRTC 미디어 경로를 쓸 수 있다.
7. 소유자로서 WebRTC·WebSocket 모두에서 API 키가 서버에만 머물길 원한다. 그래서 브라우저·로그·URL에 키가 노출되지 않는다.
8. 소유자로서 브라우저가 Provider에 직접 연결하지 않길 원한다. 그래서 기존 인증·재증명·Origin 검증·세대 무효화 경계가 그대로 적용된다.
9. 소유자로서 Provider 연결 검사가 선택한 전송으로 세션 핸드셰이크만 확인하고 응답 생성 비용을 쓰지 않길 원한다. 그래서 실제 모델 호출 없이 연결·인증·모델·음성을 검증할 수 있다.
10. 소유자로서 realtime Provider에 `embedding`·`decision`이나 필수 capability 누락, 세션 모델 불일치, 알 수 없는 전송을 저장하면 명확한 검증 오류를 받길 원한다. 그래서 잘못된 설정이 런타임에 조용히 실패하지 않는다.
11. 소유자로서 realtime Provider 설정이 Provider API·DTO·설치용 YAML에 일관되게 저장·조회되길 원한다. 그래서 다른 Provider와 같은 방식으로 운영할 수 있다.
12. 소유자로서 Provider 목록에서 realtime Provider의 capability와 전송을 확인하길 원한다. 그래서 어떤 방식으로 동작하는지 알 수 있다.
13. 소유자로서 realtime Provider가 `stt`·`llm`·`tts`를 모두 덮으면 음성 턴을 하나의 realtime 세션으로 처리하길 원한다. 그래서 STT → LLM → TTS 3단계 왕복을 줄인다.
14. 소유자로서 realtime Provider가 턴에 필요한 capability를 모두 덮으면 텍스트 턴도 하나의 realtime 세션으로 처리하길 원한다. 그래서 텍스트로 입력해도 음성 응답을 함께 받는다.
15. 소유자로서 텍스트에 이미지를 첨부하면 이미지가 같은 요청의 같은 메시지로 realtime 세션에 전달되길 원한다. 그래서 이미지와 질문을 한 번에 이해하게 할 수 있다.
16. 소유자로서 이미지가 아닌 첨부(PDF·텍스트·Office)는 기존 첨부 추출 경로로 문맥에 들어가길 원한다. 그래서 기존 첨부 계약이 유지된다.
17. 소유자로서 `vision` capability를 끄면 이미지가 기존 별도 Vision Provider 경로로 분석되길 원한다. 그래서 선택 capability를 끄는 의미가 분명하다.
18. 소유자로서 음성 출력이 꺼져 있거나 `SFW` 모드이면 realtime 세션이 텍스트만 출력하길 원한다. 그래서 기존 보이스 출력 설정과 `SFW` 계약이 유지된다.
19. 소유자로서 음성 출력이 켜져 있으면 realtime 세션이 텍스트(전사)와 음성을 같은 응답에서 함께 내길 원한다. 그래서 화면과 음성을 동시에 받는다.
20. 소유자로서 서버 STT 대신 번들 tinyasr 온디바이스 STT가 선택되면 전사 텍스트로 realtime 세션을 시작하길 원한다. 그래서 온디바이스 STT와 realtime 응답을 함께 쓸 수 있다.
21. 소유자로서 realtime Provider가 턴의 capability를 일부만 덮으면 기존 STT·LLM·TTS 파이프라인이 유지되길 원한다. 그래서 혼합 Provider 구성이 깨지지 않는다.
22. 소유자로서 realtime Provider를 LLM·STT·TTS·Vision 각각의 단독 Provider로도 선택할 수 있길 원한다. 그래서 기존 파이프라인에서도 realtime 엔드포인트를 쓸 수 있다.
23. 소유자로서 캐릭터 음성 바인딩이 realtime Provider의 음성을 가리킬 수 있길 원한다. 그래서 캐릭터별 음성을 realtime 세션 출력 음성으로 쓴다.
24. 소유자로서 PTT로 말하면 오디오가 realtime 세션에 전달되고 Provider 입력 전사가 사용자 메시지로 저장되길 원한다. 그래서 음성 입력과 기록이 한 세션에서 처리된다.
25. 소유자로서 입력 전사가 비었거나 유효하지 않으면 응답을 요청·저장하지 않고 기존 "음성을 인식하지 못했습니다" 오류를 받길 원한다. 그래서 빈 전사가 대화를 오염시키지 않는다.
26. 소유자로서 음성 턴의 오디오가 디스크·DB·로그에 저장되지 않길 원한다. 그래서 음성 원문이 운영 기록에 남지 않는다.
27. 소유자로서 realtime 응답의 텍스트 전사가 기존처럼 `chat.delta`로 스트리밍되길 원한다. 그래서 채팅 화면이 같은 방식으로 표시된다.
28. 소유자로서 realtime 응답의 오디오가 기존 `speech.chunk`·`speech.completed`·`voice.plan` 이벤트로 재생되길 원한다. 그래서 기존 재생·립싱크·barge-in 경로가 유지된다.
29. 소유자로서 realtime 턴의 중단·barge-in이 Provider 응답을 취소하고 세션을 닫으며 늦은 오디오·텍스트를 폐기하길 원한다. 그래서 끊은 응답이 뒤늦게 재생되지 않는다.
30. 소유자로서 realtime 턴에서도 도구 호출이 기존 정책·래퍼·호출 한도로 실행되길 원한다. 그래서 도구 권한과 감사 경계가 유지된다.
31. 소유자로서 도구 결과로 렌더된 위젯이 기존 WidgetRail·저장 경로로 표시되길 원한다. 그래서 위젯 계약이 유지된다.
32. 소유자로서 realtime 턴의 도구 호출 조각·내부 결과가 채팅이나 이력에 저장되지 않길 원한다. 그래서 기존 도구 실행 루프 계약이 유지된다.
33. 소유자로서 realtime 세션에 최근 대화 이력이 텍스트 항목으로 주입되길 원한다. 그래서 새 세션에서도 문맥 있는 답을 받는다.
34. 소유자로서 realtime 세션이 한 턴 동안 단일 LLM 슬롯과 Provider 요청 큐 슬롯을 점유하길 원한다. 그래서 동시 LLM 요청 1 불변식과 큐 상한이 유지된다.
35. 소유자로서 다른 LLM 요청이 슬롯을 점유 중이거나 큐가 가득 차면 realtime 턴이 명시적 오류로 실패하길 원한다. 그래서 무한 대기나 외부 호출이 생기지 않는다.
36. 소유자로서 realtime Provider가 실패·시간 초과해도 다른 Provider로 몰래 전환하지 않길 원한다. 그래서 실패 원인이 분명하다.
37. 소유자로서 realtime 응답 사용량이 응답별로 사용량 원장에 기록되길 원한다. 그래서 비용·한도를 다른 Provider처럼 관리한다.
38. 소유자로서 realtime 세션의 오디오·Base64·전사 원문이 운영 로그·감사·메트릭에 기록되지 않길 원한다. 그래서 민감한 내용이 운영 기록에 퍼지지 않는다.
39. 소유자로서 realtime Provider가 저장·조회·수정·삭제·검사·큐·사용량 API에서 다른 Provider와 같은 계약을 따르길 원한다. 그래서 기존 운영 절차가 유지된다.
40. 소유자로서 realtime Provider를 끄거나 삭제하면 다음 턴부터 기존 Provider·파이프라인으로 돌아가길 원한다. 그래서 롤백과 전환이 안전하다.
41. 소유자로서 realtime 전송이 WebRTC로 설정됐는데 서버가 WebRTC를 지원하지 못하면 가짜 성공 없이 명시적 오류를 받길 원한다. 그래서 설정과 실제 동작이 어긋나지 않는다.
42. 소유자로서 realtime 턴의 응답 포맷이 JSONC `chat`/`voice`/`parts` 봉투를 쓰지 않고 전사를 표시 텍스트로 쓴다는 사실을 문서로 확인하길 원한다. 그래서 기존 포맷 계약과의 차이를 오해하지 않는다.
43. 소유자로서 realtime Provider의 음성 표현이 CSI Director/Compiler 제어를 받지 않는다는 손실 보고를 받길 원한다. 그래서 표현 손실을 숨기지 않는다.
44. 소유자로서 realtime Provider와 기존 Provider·대화·음성 설정이 서로 영향을 주지 않길 원한다. 그래서 마이그레이션과 회귀가 안전하다.
45. 소유자로서 realtime 세션으로 처리된 턴이 기존 기억·감정·성격 갱신과 임시 대화 비영속 규칙을 그대로 따르길 원한다. 그래서 다른 턴과 같은 정책이 적용된다.
46. 소유자로서 realtime Provider가 연결 검사·Provider 화면·음성 capability 응답에서 다른 Provider와 일관되게 표시되길 원한다. 그래서 설정 화면에서 혼동하지 않는다.

## Implementation Decisions

### Provider 모델과 어댑터

- **새 Adapter 타입**: 코드 소유 Adapter `openai_realtime`을 Adapter 레지스트리에 등록한다. 외부 설정으로 임의 플러그인을 로드하지 않는다.
- **Capability 규칙**: `supported_capabilities`는 `stt`, `llm`, `tts`, `vision`이다. `stt`·`llm`·`tts`는 기본 capability로 Provider를 생성·수정할 때 항상 포함되어야 하며 뺄 수 없다. `vision`은 선택 capability로 사용자가 추가·제거할 수 있다. `embedding`·`decision`은 이 Adapter에서 거부한다. 기존 `ProviderCapability`·DTO·설치용 YAML·Provider 서비스 검증에 이 규칙을 추가한다.
- **모델 규칙**: `capability_models.llm`이 realtime 세션 모델이다. `capability_models.tts`와 `vision`을 켰을 때의 `capability_models.vision`은 세션 모델과 같아야 한다. `capability_models.stt`는 입력 오디오 전사에 쓰는 전사 모델이며 세션 모델과 달라도 된다. 네 값 모두 비어 있지 않아야 하며 불일치는 422 검증 오류로 거부한다. 모델 목록·기본값을 코드에 하드코딩하지 않는다.
- **전송 설정**: Provider 옵션 `realtime_options`(JSONB, `schema_version: 1`)에 `transport`(`websocket` 기본, `webrtc`)를 둔다. Provider 생성·수정·조회 DTO, 인메모리·PostgreSQL 저장소, 설치용 YAML이 이 옵션을 다룬다. 다른 Adapter 타입에 `realtime_options`가 오면 거부한다. 기존 Provider 행은 `{"schema_version": 1, "transport": "websocket"}` 기본값으로 하위 호환한다.
- **엔드포인트**: Provider `endpoint`는 다른 OpenAI-compatible Provider와 같은 Base URL 정규화·SSRF 검증을 따른다. Adapter는 WebSocket에서 `ws(s)://<base>/realtime?model=<세션 모델>`을, WebRTC에서 `POST <base>/realtime/calls` SDP 교환을 파생한다. API 키는 서버가 보내는 `Authorization: Bearer` 헤더에만 사용하며 URL·쿼리·로그·오류 메시지에 넣지 않는다.
- **음성 capability 설명**: `speech_capabilities("tts")`는 설정·캐시된 음성 목록, `supports_style=False`, `supports_timing=False`, `sample_rate=24000`, `audio_format="pcm_s16le"`를 반환한다. `speech_capabilities("stt")`는 `supports_language=True`를 반환한다. `capability.settings`의 스트리밍·사용량 보고 플래그는 다른 Adapter와 같은 계약을 따르고 원격 취소는 `response.cancel`과 `response.done`(cancelled) 확인으로 성립한다.
- **연결 검사(`test`)**: 선택한 전송으로 연결해 세션 핸드셰이크(`session.created` → `session.update` → `session.updated`)만 확인하고 `response.create`를 보내지 않고 닫는다. WebRTC는 SDP 교환과 데이터 채널 열림까지 확인한다. 모델·음성·전송이 거부되면 명시적 오류 코드로 실패하며 가짜 성공을 반환하지 않는다. 연결 검사는 모델 응답을 생성하지 않는다.
- **요청 큐**: realtime 세션 하나가 Provider 요청 하나다. Provider 요청 큐 슬롯을 세션 열림부터 닫힘까지 점유하고, 큐가 가득 차면 외부 연결 전에 `REQUEST_QUEUE_FULL`로 거부한다. 동시성·버퍼 설정, 실행 중 변경, 큐 지표는 기존 Provider 큐 계약(ADR-024)을 그대로 따른다.
- **사용량 원장**: 각 응답의 `response.done` 사용량(입력·출력·오디오 토큰이 보고되면 포함)을 Provider 사용량 원장에 기록하고 측정값·추정값을 구분한다. 응답별로 한 번 기록하며 이중 계산하지 않는다.

### 전송: WebSocket과 WebRTC (서버↔Provider)

- **서버 전용 연결**: 브라우저는 Provider에 직접 연결하지 않는다. 브라우저는 기존 인증된 음성 WebSocket과 SSE 이벤트를 그대로 사용하고, Provider 연결·세션·이벤트 처리는 모두 PDA 서버가 수행한다. 클라이언트 시크릿·임시 키·WebRTC 미디어 채널을 브라우저에 노출하지 않는다.
- **WebSocket 전송(기본)**: 서버가 Provider WebSocket에 `Authorization` 헤더로 연결해 JSON 이벤트를 주고받는다. 세션 설정은 `session.update`로 보내고 `session.created`·`session.updated`로 확인한다. 턴 도중 연결이 끊기면 자동 재연결 없이 턴을 실패 처리한다.
- **WebRTC 전송**: 서버가 RTCPeerConnection을 만들고 24 kHz 모노 PCM16 오디오 트랙과 `oai-events` 데이터 채널을 추가해 SDP offer를 생성한 뒤 Provider WebRTC 호출 엔드포인트와 SDP를 교환하고 answer를 적용한다. 데이터 채널의 JSON 이벤트는 WebSocket과 같은 세션 이벤트로 정규화하고, Provider 오디오 트랙은 24 kHz 모노 PCM16 청크로 변환해 기존 음성 이벤트로 보낸다. 브라우저에서 온 PCM은 서버가 WebRTC 오디오 트랙으로 공급한다.
- **WebRTC 의존성 게이트**: 서버 WebRTC에는 별도 라이브러리(예: aiortc 계열)가 필요하다. 새 의존성은 라이선스, Python 3.15 지원, linux/amd64·linux/arm64 wheel·빌드 가능성을 구현 전에 확인한다. 도입할 수 없으면 `webrtc` 전송 저장·사용은 `realtime_transport_unavailable` 명시적 오류로 실패하며 가짜 성공이나 조용한 WebSocket 전환을 하지 않는다.
- **전송 추상화**: Adapter 내부에서 두 전송을 하나의 세션 이벤트 인터페이스로 정규화해 세션 설정·입력·출력·취소·오류 처리 로직이 전송과 무관하게 동작한다. ICE/DTLS 실패는 `realtime_transport_failed`로 실패한다.

### 세션 수명과 턴 실행

- **턴 단위 세션**: realtime 세션은 턴 하나 동안만 유지한다. 채팅 워커가 턴을 claim하고 단일 LLM Gateway durable slot과 Provider 큐 슬롯을 획득한 뒤 세션을 열고, 응답 완료·턴 취소·실패·시간 초과 시 세션을 닫고 슬롯을 반환한다. 세션 상태를 턴 사이에 유지하지 않으며 서버 대화 저장소가 문맥의 정본이다.
- **선택 규칙(공용 Resolver)**: 턴에 realtime 세션을 쓸지는 API 서버와 채팅 워커가 같은 Resolver로 판단한다. LLM Provider를 기존 선택 순서(`is_default` → `fallback_order` → 식별자)로 해석한 결과가 활성 `openai_realtime` Provider이고, 그 턴이 요구하는 다른 capability도 모두 같은 Provider로 해석될 때만 realtime 턴이다. 요구 capability는 `llm` 항상, 음성 출력 시 `tts`(캐릭터 음성 바인딩 또는 선택된 TTS Provider), 서버 STT 음성 입력 시 `stt`, 이미지 첨부를 세션으로 보낼 때 `vision`이다. 하나라도 다른 Provider로 해석되면 기존 파이프라인이 적용된다.
- **capability별 구현**: Adapter는 기존 Provider 계약도 구현한다. `create_llm`은 텍스트 전용 realtime 세션으로 `LLMProvider`(메시지·도구·취소·사용량)를, `create_stt`는 입력 오디오 전사 세션으로 `STTProvider`를, `create_tts`는 주어진 텍스트를 Provider가 말하는 세션으로 `TTSProvider`를, `create_vision`은 `input_image` 입력 세션으로 `VisionProvider`를 구현한다. 각 호출은 별도 세션·요청이며 같은 큐·시간 초과·오류 계약을 따른다. 단독 TTS는 CSI 제어 엔진이 아니라 Provider 고유 발화이므로 원문 충실도를 보장하지 않고 `supports_style=False`·`supports_timing=False`로 보고한다.
- **세션 설정**: `instructions`는 기존 Main 프롬프트 번들(핵심 프롬프트·성격·기억 문맥)을 바탕으로 realtime 전달 규칙(JSONC 봉투 대신 자연스러운 발화, 코드·수식·마크다운을 읽지 않기, 도구 사용 규칙)을 더한 버전된 프롬프트로 구성한다. `output_modalities`는 음성 출력이 켜져 있으면 `["audio"]`(오디오 + 전사), 꺼져 있으면(`SFW`, `speech=false`, 보이스 출력 끔) `["text"]`다. `audio.input.format`·`audio.output.format`은 24 kHz 모노 PCM16(`pcm_s16le`)이고, `audio.output.voice`는 캐릭터 음성 바인딩의 음성이다. `audio.input.transcription`은 `{model: stt 모델, language: stt 언어 설정}`으로 입력 전사를 켠다. `audio.input.turn_detection`은 `null`(수동 커밋, PTT)이며 서버가 커밋·응답 생성을 제어한다. `tools`는 기존 도구 카탈로그를 퍼미션 필터 후 같은 이름·별칭으로 전달하고 `tool_choice`는 `auto`다. 추론 노력 등 모델별 선택 파라미터는 기본값으로 두고 별도 제어하지 않는다.
- **음성 입력**: 인증된 음성 WebSocket의 `voice.start`·`voice.audio`·`voice.commit`·`voice.cancel` 프레임과 24 kHz PCM 캡처는 그대로다. `voice.commit`에서 realtime 경로가 선택되면 음성 세션은 그 턴의 PCM을 **프로세스 내부 voice input 핸드오프**(1회성·TTL·용량 상한, 메모리만, 영속 저장·로그 없음)에 등록하고 텍스트가 아직 없는 voice 턴을 제출한다. 워커는 턴을 claim해 슬롯·큐를 얻고 세션을 연 뒤 오디오를 `input_audio_buffer.append`로 전송하고 `input_audio_buffer.commit`을 보낸다. `conversation.item.input_audio_transcription.completed`(시간 초과 상한)로 전사를 받아 기존 검증(1~4000자, 영숫자 최소 1자)을 적용해 사용자 메시지 텍스트를 저장하고 `voice.transcript`를 보낸 뒤 `response.create`로 응답을 요청한다. 전사가 비었거나 유효하지 않으면 응답을 요청·저장하지 않고 기존 `empty_transcript` 오류로 턴을 실패 처리한다.
- **핸드오프 대체 경로**: 핸드오프 항목이 없거나 만료된 경우(워커가 다른 프로세스이거나 서버가 재시작된 경우) 워커는 `voice_input_unavailable`로 실패하기 전에, 음성 세션이 realtime Provider의 `stt` capability로 전사해 일반 텍스트 턴으로 제출하는 기존 서버 STT 경로로 폴백한다. 이때 응답 세션은 텍스트 입력 realtime 세션이다.
- **텍스트 입력**: `POST /api/v1/turns`의 요청 계약(텍스트, `speech`, `mode`, `attachment_ids`)은 바뀌지 않는다. API 서버는 제출 시 같은 Resolver로 realtime 턴 여부를 판단해 realtime 턴이면 별도 TTS 후속 작업을 시작하지 않는다. 워커는 세션을 열고 사용자 메시지 항목 하나에 `input_text`와 (vision capability가 켜져 있고 첨부가 이미지이면) `input_image`를 같은 요청으로 보낸 뒤 `response.create`를 보낸다.
- **이미지 입력**: realtime 세션으로 보내는 이미지는 Provider가 지원하는 PNG·JPEG만 같은 사용자 메시지 항목의 `input_image` 데이터 URL로 보낸다. WebP 등 다른 이미지 형식과 이미지가 아닌 첨부는 기존 첨부 추출·별도 Vision Provider 경로를 유지한다. `vision` capability가 꺼져 있으면 이미지도 기존 별도 Vision 경로로만 처리한다. 첨부 선택·동의·저장·TTL·삭제 보안 계약은 바뀌지 않는다.
- **대화 이력**: 새 세션마다 기존 Chat Completion 경로가 보내던 최근 대화 이력과 같은 범위를 텍스트 전용 대화 항목(사용자 `input_text`, 어시스턴트 `output_text`)으로 주입한다. 어시스턴트의 과거 오디오는 재생·주입하지 않는다. 기억·성격·핵심 프롬프트는 `instructions` 또는 시스템 항목으로 전달한다.
- **출력 이벤트 매핑**: 오디오 출력 모드에서 `response.output_audio.delta`(base64 PCM16 24 kHz 모노)는 기존 음성 이벤트 `voice.plan`(응답 시작 시 현재 캐릭터·감정 스냅샷 기반, CSI 기능은 생략으로 보고)·`speech.chunk`(`pcm_s16le`, 24 kHz)·`speech.completed`·`speech.stopped`로, `response.output_audio_transcript.delta`는 `chat.delta`로 매핑한다. 텍스트 출력 모드에서는 `response.output_text.delta`가 `chat.delta`로 매핑한다. 텍스트와 음성은 같은 응답에서 함께 전달된다. realtime 턴은 `chat.voice`를 내보내지 않는다.
- **응답 포맷 예외**: realtime 턴은 JSONC `chat`/`voice`/`parts` 봉투와 스트리밍 JSONC 파서를 사용하지 않는다. 표시·저장 텍스트는 응답 전사(또는 `output_text`)이고, assistant 메시지는 표시 텍스트와 text part로 저장한다. 도구 결과로 렌더된 위젯 part는 기존 렌더·저장·`chat.part` 발행 경로를 그대로 사용한다. 코드·수식·마크다운을 읽지 않게 하는 지시는 세션 instructions에 두며 기존 TTS 텍스트 필터는 적용하지 않는다.
- **CSI 손실 보고**: realtime Provider의 음성은 Provider가 직접 생성하므로 CSI Director/Compiler의 표현 제어·Speech IR 템플릿 적용 대상이 아니다. `voice.plan`은 현재 감정·캐릭터 스냅샷의 emotion·expression·motion(`speaking`)으로 만들고 loss report에 CSI 표현 기능을 `omitted`로 보고한다. 음성·감정 표현은 세션 instructions와 Provider 음성 선택으로만 제어한다.
- **도구 실행**: `response.function_call_arguments.delta`/`.done`·`response.output_item.done`으로 도구 호출을 조립해 기존 `ChatToolSession`·퍼미션 필터·래퍼·취소 확인으로 실행하고, `conversation.item.create`의 `function_call_output`으로 결과를 보낸 뒤 `response.create`로 계속한다. 턴당 모델 시도 4회·도구 호출 8회 한도를 기존 도구 루프와 같이 적용한다. 도구 호출 조각과 내부 요청·결과는 채팅·이력에 내보내지 않으며, 도구 호출 전후의 사용자용 중간 문장은 최종 텍스트 앞에 붙인다.
- **취소·barge-in**: `voice.cancel`·턴 취소는 워커가 `response.cancel`을 보내고 `response.done`(cancelled)을 상한 시간 안에 확인한 뒤 세션을 닫는다. 확인하지 못하면 기존 Gateway와 같이 슬롯을 미확인 상태로 표시하고 확인 전에는 새 LLM 요청을 허용하지 않는다. 세대가 바뀐 뒤 도착하는 오디오·텍스트·도구 이벤트는 폐기하며 이미 재생한 오디오는 자동 재합성·재생하지 않는다.
- **실패 처리**: Provider 오류·시간 초과·전송 실패·잘못된 전사·큐 가득 참·슬롯 사용 중·미지원 모델은 기존 `chat.failed`/`voice.failed`와 안정적인 오류 코드로 실패 처리한다. 한 턴 안에서 다른 Provider나 다른 전송으로 자동 폴백하지 않는다. 재시도는 새 턴이다.
- **슬롯·큐 수명**: 세션은 단일 LLM Gateway durable slot을 세션 수명 동안 점유한다. Gateway에 세션 범위 획득(기존 claim·release·mark_unknown 의미 재사용)을 추가하고 두 번째 Gateway 인스턴스를 만들지 않는다. Provider 요청 큐 슬롯도 세션 수명 동안 점유하며 취소·종료 시 함께 반환한다.
- **Preflight Request 제외**: realtime 턴은 Chat Completion을 실행하지 않으므로 ADR-040의 Preflight Request와 Reasoning Effort 제어를 수행하지 않는다. 기억 검색과 도구 사용은 안전 기본값(둘 다 사용)으로 두고, 임시 대화 비영속 정책이 우선한다.
- **후처리·정책**: 기억·감정·성격 갱신은 기존 워커 후처리와 같은 입력(사용자 전사와 표시된 최종 텍스트)으로 수행한다. 임시 대화는 영속 저장하지 않으며 Provider 세션 상태를 저장하지 않는다. 사용량 정책 Hard 차단·Soft 경고는 다른 Provider와 같다.

### Provider 화면·API·문서

- **Provider 화면**: Provider 생성·수정에서 `openai_realtime` 타입을 선택할 수 있고, capability 영역은 `stt`·`llm`·`tts`를 고정 기본 capability로, `vision`을 선택 체크박스로 표시한다. 모델 입력은 `stt`(전사 모델)와 세션 모델(`llm`, `tts`, `vision` 공통)로 나누고, 전송 선택(`websocket`/`webrtc`)을 제공한다. 연결 검사 버튼은 선택한 전송으로 검사한다.
- **음성 capability 응답**: `/api/v1/voice/capabilities`와 음성 세션 설명은 기존 필드로 realtime Provider의 STT·TTS 가용성을 반영한다. 음성 WebSocket 프레임 종류와 클라이언트 프로토콜은 바뀌지 않는다.
- **문서**: FR-06·FR-14·FR-23, ADR-048, US-28, DATA_MODEL의 Provider 행·`realtime_options`, DEPLOYMENT의 서버 WebRTC 의존성·전송 설정을 함께 갱신한다.

## Testing Decisions

- **좋은 테스트의 기준**: 내부 함수 이름이나 구현 구조가 아니라 외부에서 관찰 가능한 계약을 확인한다. "realtime Provider가 capability·모델·전송 규칙대로 저장·거부되는가", "선택한 전송으로 세션 핸드셰이크가 동작하고 연결 검사가 응답을 생성하지 않는가", "음성·텍스트·이미지 입력이 올바른 세션 이벤트로 매핑되는가", "오디오·전사가 기존 `speech.*`·`chat.delta` 이벤트로 전달되는가", "슬롯·큐가 세션 수명 동안 점유되고 취소 시 반환되는가", "기존 Provider·음성·턴 계약이 회귀하지 않는가"를 본다. 테스트 더블은 유닛 테스트 내부에만 두고 제품 브라우저에 시험 모드나 가짜 성공 경로를 넣지 않는다. 실제 외부 Provider 호출은 사용자 허용 범위에서만 수행하고 CI는 Mock을 사용한다.
- **Seam 1 — Provider 어댑터·레지스트리 경계**
  - 기존 `tests/test_providers_api.py`, `tests/test_provider_service_typecast.py`, `tests/test_provider_capability_storage.py`, `tests/test_install_config.py`, `tests/test_migrations.py`를 확장한다.
  - 새 `tests/test_openai_realtime_provider.py`에서 모의 realtime 서버/전송(WebSocket 테스트 서버와 가짜 WebRTC 전송 구현)으로 capability·모델·전송 검증, 세션 설정 이벤트, 입력 오디오·텍스트·이미지 매핑, 출력 오디오·전사 매핑, 도구 function call 처리, `response.cancel`, 오류 코드 매핑, Provider 요청 큐 슬롯의 세션 수명 점유, 사용량 기록, 연결 검사 핸드셰이크(응답 미생성), 두 전송의 동일 세션 이벤트 정규화, 키의 URL·로그 미노출을 확인한다. 실제 WebRTC 스택·실제 Provider 연동은 별도 검증 항목이다.
  - 기존 선례: `tests/test_openai_compatible_provider.py`, `tests/test_typecast_speech.py`, `tests/test_request_queue.py`, `tests/test_provider_capability_storage.py`.
- **Seam 2 — 서버 음성·턴·음성출력 경계**
  - 기존 `tests/test_voice_api.py`, `tests/test_voice_provider_registry.py`, `tests/test_chat_worker.py`, `tests/test_chat_worker_attachments.py`, `tests/test_chat_tool_loop.py`, `tests/test_llm_gateway.py`, `tests/test_gateway_routing_and_slot.py`, `tests/test_speech_pipeline.py`, `tests/test_character_speech_api.py`, `tests/test_character_activation_validator.py`를 확장한다.
  - realtime 선택 Resolver(필요 capability 충족/부분 충족), 한 턴 = 한 세션, 음성 핸드오프와 `voice_input_unavailable` 폴백, 입력 전사 검증·빈 전사 실패, 오디오·전사 이벤트 매핑과 음성 출력 끔/`SFW`의 텍스트 전용, 텍스트+이미지 같은 요청·vision 비활성 시 별도 경로, 이력 주입, 도구 루프·위젯, 기억·감정·성격 후처리, 슬롯·큐 점유와 취소 반환, barge-in·늦은 이벤트 폐기, 실패 시 자동 폴백 없음, 기존 Provider·음성·턴 회귀를 확인한다.
- **Seam 3 — 웹 경계**
  - 음성·채팅 클라이언트 프로토콜은 바뀌지 않으므로 기존 `apps/web/tests/voice.test.ts`, `apps/web/tests/chat-turn.test.ts`, `apps/web/e2e/voice.spec.ts`, `apps/web/e2e/sfw-and-viewport.spec.ts` 회귀를 유지한다.
  - Provider 화면은 기존 `apps/web/e2e/providers.spec.ts`·`settings-ui.spec.ts`와 `apps/web/tests/character-speech.test.ts` seam에서 `openai_realtime` 타입·기본 capability 고정·vision 선택·전송 선택·연결 검사 UI를 확인한다.
- 새 테스트 seam은 위 세 경계로 제한하고 기존 seam을 우선 확장한다.

## Out of Scope

- 브라우저↔Provider 직접 WebRTC 연결, 클라이언트 시크릿 발급, 브라우저 WebRTC 미디어/데이터 채널, sideband WebSocket.
- 연속 대화·서버 VAD(`turn_detection`) 기반 자동 턴 전환·호출어. PTT 수동 커밋만 다룬다.
- realtime 세션을 여러 턴 동안 유지하는 상태 보존, Provider 대화 상태의 영속화.
- realtime 턴의 JSONC `chat`/`voice`/`parts` 응답 봉투, `chat.voice` 이벤트, CSI Director/Compiler 표현 제어·Speech IR 템플릿 적용.
- Preflight Request·Reasoning Effort 제어를 realtime 턴에 적용하는 것.
- 다른 전송으로의 자동 폴백, 다른 Provider로의 턴 내 자동 폴백, realtime Provider의 `embedding`·`decision` capability.
- WebRTC 서버 라이브러리 선택의 확정, 실제 Provider·실제 WebRTC ICE/DTLS·ARM64·실기기 검증.
- SIP·전화 연결, 오디오 변환·리샘플링 품질 최적화, Provider 음성 복제·설계.

## Further Notes

- **OpenAI Realtime API 확인(2026-12-31, 공식 문서)**: 전송은 WebRTC(브라우저 직접 또는 서버 SDP 교환·sideband)와 WebSocket(서버-서버 권장)을 지원한다. `output_modalities`는 `["audio"]`(오디오 + 전사) 또는 `["text"]`만 지정할 수 있고 둘을 동시에 지정할 수 없다. `conversation.item.create`는 `input_text`·`input_image`(PNG/JPEG 데이터 URL)와 function call·function call output 항목을 지원하며 어시스턴트 오디오 이력은 채울 수 없다. 입력 전사는 `audio.input.transcription`의 별도 전사 모델(`gpt-live-transcribe`·`gpt-transcribe`·`gpt-realtime-whisper` 등)로 수행되고 비동기 이벤트로 온다. 출력 이벤트는 `response.output_audio.delta`·`response.output_audio_transcript.delta`·`response.output_text.delta`·`response.function_call_arguments.*`·`response.done`이고 취소는 `response.cancel`이다. 이 목록은 구현 시점의 Provider 버전·모델에 따라 달라질 수 있으므로 Adapter는 모델 목록·지원 기능을 하드코딩하지 않고 연결 검사와 실제 세션 오류로 판정한다.
- **요구사항 보존 대응표**

| 원문 및 승인 근거 | 보존할 동작·제약 | 변경 후 위치 또는 담당 이슈 | 처리 상태와 변경 승인 근거 | 검증 기준·증거 |
| --- | --- | --- | --- | --- |
| 2026-12-31 사용자 지시 "OpenAI 호환 `/realtime` 프로바이더를 설계한다" | `/realtime` 엔드포인트를 AI Provider로 등록·선택 | 이 스펙, ADR-048, FR-06/14/23, US-28 | 신규 추가 | Seam 1·2 |
| 2026-12-31 사용자 지시 "WebRPC 및 WS 통신을 지원한다" + 확인 "WebRPC=WebRTC, 서버↔provider WebRTC" | WebSocket(기본)·WebRTC(서버↔Provider) 전송, 브라우저는 기존 BFF | 이 스펙, ADR-048, US-28.5~8, US-41 | 신규 추가 | Seam 1(전송 정규화·핸드셰이크), 실제 WebRTC는 별도 검증 |
| 2026-12-31 사용자 지시 "음성입력 및 텍스트(이미지 첨부시 이미지도 같은 요청에) 입력이 함께 지원" | 음성·텍스트 입력, 이미지는 같은 요청의 같은 메시지에 | 이 스펙, ADR-048, FR-06/17, US-28.14~18, US-28.24~26 | 신규 추가 | Seam 2 |
| 2026-12-31 사용자 지시 "출력은 텍스트 및 음성 출력이 동시에 지원" | `output_modalities=["audio"]`의 오디오 + 전사 동시 출력, 음성 끔 시 텍스트 전용 | 이 스펙, FR-06, US-28.18~19, US-28.27~28 | 신규 추가 | Seam 1·2 |
| 2026-12-31 추가 지시 "stt/llm/tts는 기본 capability, vision은 선택 capability" | `stt`·`llm`·`tts` 필수, `vision` 선택 | 이 스펙, ADR-048, US-28.2~4, US-28.17 | 신규 추가 | Seam 1 |
| AGENTS.md §3.1 "모든 LLM 요청은 서버에서만 처리, 키를 frontend/PWA/log/git에 노출 금지" | Provider 연결은 서버만 수행, 브라우저는 BFF만 사용 | ADR-003, ADR-012, ADR-048, 이 스펙 | 유지: 서버↔Provider WebRTC·WebSocket, 브라우저 직접 연결 금지 | Seam 1 키·연결 경계, Seam 2 |
| FR-06 "LLM/STT는 OpenAI 호환 소스를 기본으로 하며... 기능별 독립 소스로 분리" | 기존 OpenAI-compatible 소스·기능별 모델 선택 유지 | FR-06, FR-14, 이 스펙 | 유지·realtime Adapter 추가 | 기존 Provider 테스트 회귀 |
| FR-06 JSONC `chat`/`voice` 응답, 위젯 part, TTS 텍스트 필터, CSI 표현 제어 | 일반 Chat Completion 턴의 응답 포맷·TTS·CSI 계약 | FR-06, ADR-014, ADR-015, 이 스펙 "응답 포맷 예외"·"CSI 손실 보고" | 변경: realtime 턴은 전사를 표시 텍스트로, Provider 오디오를 음성으로 사용하며 JSONC 봉투·`chat.voice`·CSI 표현 제어를 적용하지 않음을 명시 (2026-12-31 사용자 지시의 내재적 결과) | Seam 2 |
| FR-06 "매 사용자 대화 턴은 Chat Completion 실행 전에 Preflight Request" (ADR-040) | Preflight Request·Reasoning Effort 제어 | FR-06, ADR-040, 이 스펙 | 변경: realtime 턴은 Chat Completion을 실행하지 않아 Preflight 미적용, 기억·도구는 안전 기본값 사용 | Seam 2 |
| FR-14 "프로바이더로 들어오는 모든 요청은 내부 리퀘스트 큐를 통해 처리", "단일 LLM Gateway durable slot" | Provider 큐·단일 LLM 슬롯 불변식 | FR-14, ADR-024, 이 스펙 | 유지: 세션 수명 동안 큐·슬롯 점유 | Seam 1·2 |
| FR-14/FR-23 사용량 원장·Hard/Soft 정책 | 사용량 기록·정책 | FR-14, FR-23, 이 스펙 | 유지: `response.done` 사용량 기록 | Seam 1 |
| FR-06/FR-23 민감 원문 미기록, 오디오·Base64·전사 비기록 | 로그·감사·메트릭에 원문 미기록 | FR-23, ADR-046, 이 스펙 | 유지 | Seam 1·2 |
| FR-06 PTT 계약·barge-in·세대 무효화 | `voice.start/audio/commit/cancel` 프레임, 세대·취소·늦은 이벤트 폐기 | FR-06, ADR-007, 이 스펙 | 유지 | 기존 `tests/test_voice_api.py` 회귀, Seam 2 |
| FR-17 첨부·카메라·화면 공유 계약 | 첨부 검증·동의·저장·TTL·별도 Vision 경로 | FR-17, 이 스펙 | 유지: PNG/JPEG만 세션에 직접, 나머지는 기존 경로 | Seam 2 |
| FR-13 Normal/SFW/음성 어시스턴트 모드와 보이스 출력 설정 | `SFW`·보이스 출력 끔 시 TTS 생략 | FR-13, FR-06, 이 스펙 | 유지: `output_modalities=["text"]`로 대응 | Seam 2 |
| ADR-047 tinyasr 온디바이스 STT 우선 선택 | 온디바이스 STT 전사는 기존 `voice.transcript`로 제출 | ADR-047, 이 스펙 | 유지: 전사 텍스트로 realtime 응답 세션 사용 | Seam 2 |
| ADR-003/ADR-012 OpenAI-compatible 단일 AI 소스·기능별 모델 | 기존 Provider 등록·모델 선택·연결 검사 계약 | ADR-003, ADR-012, 이 스펙 | 유지·realtime Adapter 추가 | 기존 Provider 테스트 회귀 |
| 초기 설정 Provider 연결 검사·설치용 YAML(ADR-026) | Provider 검사·YAML 적용 | FR-24/25/26, 이 스펙 | 유지·`openai_realtime`과 `realtime_options` YAML 지원 추가 | `tests/test_install_config.py` |
| `to-spec` 규칙 | 스펙 문서가 로컬 정본, GitHub 이슈 발행은 스킬 규칙에 따름 | 이 스펙 | 유지 | 이슈 본문·링크 확인 |

- 이 스펙은 로컬 문서가 정본이다. 구현·검증 결과는 관련 이슈와 [ROADMAP](../ROADMAP.md)에 기록한다.
