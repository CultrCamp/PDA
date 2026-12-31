# tinyasr 번들 온디바이스 STT Provider와 로컬 VAD 스펙

- **출처**: 2026-12-31 사용자 지시(`@to-spec`) — "tinyasr을 이용한 번들 STT Provider를 기획한다. 이 Provider는 자동으로 등록되며, 비활성화만 할 수 있다. `https://github.com/dkaraush/tinyasr`가 이 STT 모델의 주소이다. web(온디바이스 wasm)기반으로 개발한다. VAD기능은 tinyasr의 VAD를 이용해 구현한다." 같은 날 추가 결정: 컨테이너에 전체 모델을 저장하고 사용자 언어 설정에 따라 로드하며 영어를 기본으로 로드하고 자동 감지를 활성화한다. VAD는 무조건 tinyasr의 VAD를 사용한다. 연속 대화·호출어는 분리한다.
- **관련**: [FR-06](../srs/FR-06.md), [FR-13](../srs/FR-13.md), [FR-14](../srs/FR-14.md), [FR-23](../srs/FR-23.md), [ADR-003](../adrs/ADR-003.md), [ADR-007](../adrs/ADR-007.md), [ADR-012](../adrs/ADR-012.md), [ADR-024](../adrs/ADR-024.md), [ADR-047](../adrs/ADR-047.md), [US-27](../user_story/US-27.md)
- **상태**: 설계 문서. 구현·검증 완료를 뜻하지 않는다.

## Problem Statement

현재 음성 입력의 STT는 서버가 OpenAI-compatible Provider에 요청하는 방식만 있다. 음성 입력을 쓰려면 사용자가 STT를 지원하는 Provider를 등록하고 API 키·모델·연결 검사를 준비해야 하며, 음성 오디오는 서버를 거쳐 외부 STT 제공자로 전송된다. 새 설치에서 별도 설정 없이 바로 쓸 수 있는 음성 인식 수단이 없고, 네트워크·비용·개인정보 측면에서 온디바이스 인식의 이점을 활용하지 못한다.

또한 로컬 VAD가 아직 구현되지 않았다. VAD를 별도 모델·별도 감지 로직으로 추가하면 음성 인식과 발화 종료 판정이 이중화되고, 모바일 브라우저에서 불필요한 비용과 불일치가 생긴다.

사용자는 설정 없이 자동으로 등록되는 번들 STT Provider를 원하며, 이 Provider는 끄고 켜는 것과 인식 언어 설정만 허용되어야 한다. 음성 인식과 VAD는 브라우저 안에서 WebAssembly로 실행되어야 하고, VAD는 tinyasr가 제공하는 VAD를 그대로 사용해야 한다. 컨테이너에 전체 모델을 두고 사용자 언어 설정에 따라 로드하며, 영어를 기본으로 로드하고 자동 감지를 활성화해야 한다.

## Solution

tinyasr를 사용하는 **번들 온디바이스 STT Provider**를 추가한다. 서버는 소유자마다 이 Provider를 자동 등록하고, 사용자는 Provider 목록에서 활성/비활성과 STT 인식 언어 설정을 전환할 수 있다. Provider는 기본적으로 활성이며, 별도 API 키·endpoint·모델 입력·연결 검사·삭제·그 밖의 설정 편집을 제공하지 않는다. 인식 언어 설정은 Provider 설정이 아니라 사용자 언어 설정이며, 번들 Provider는 이 값에 따라 모델을 로드한다.

이 Provider가 선택된 음성 세션에서는 브라우저가 tinyasr WebAssembly와 언어 모델을 로드해 마이크 입력을 온디바이스에서 전사한다. 컨테이너 이미지에는 업스트림의 전체 언어 모델 팩, 언어 자동 감지 모델, Silero VAD, WebAssembly 빌드가 포함된다. 브라우저는 사용자 언어 설정에 따라 필요한 모델을 같은 출처에서 로드하고, 영어(`en-ru-uk`)를 기본 모델로 먼저 로드하며, 자동 감지(`tinylid`)를 활성화한다. 오디오와 VAD 처리는 기기 밖으로 나가지 않으며, 완성된 전사만 기존 인증된 음성 WebSocket으로 제출해 기존 대화 제출·응답 스트리밍·TTS·barge-in·세대 무효화 경로를 그대로 사용한다. 서버는 선택된 STT 실행 위치가 서버인지 온디바이스인지 클라이언트에 알리고, 온디바이스 세션에서는 전사 프레임만, 서버 세션에서는 오디오·커밋 프레임만 허용한다.

VAD는 온디바이스 STT가 선택된 모든 세션에서 tinyasr 세션에 내장된 Silero VAD와 발화 종료(`eou`) 판정을 무조건 사용한다. 별도 VAD 모델·에너지 기반 게이트·VAD 비활성 경로를 추가하지 않는다. 이 스펙은 VAD/EOU 엔진과 이벤트 계약을 제공하고, 연속 대화·호출어 모드의 화면·정책은 [#9](https://github.com/CultrCamp/PDA/issues/9)로 분리한다.

기존 사용자 STT Provider가 있으면 그 Provider가 우선 선택되고, 번들 Provider는 다른 활성 STT Provider가 없을 때 선택된다. 번들 Provider는 설치용 YAML에 기록하지 않으며 초기 설정의 Provider 연결 검사 통과로 계산하지 않는다.

## User Stories

사용자 스토리는 [US-27 — tinyasr 번들 온디바이스 STT Provider와 로컬 VAD](../user_story/US-27.md)에 있으며, 같은 목록을 아래에 둔다.

1. 소유자로서 별도 Provider 등록이나 API 키 입력 없이 바로 사용할 수 있는 음성 인식 Provider를 원한다. 그래서 새 설치에서도 음성 입력을 바로 쓸 수 있다.
2. 소유자로서 번들 STT Provider가 Provider 목록에 자동으로 등록되고 기본 활성 상태이길 원한다. 그래서 설정을 찾아 헤매지 않아도 된다.
3. 소유자로서 번들 STT Provider를 비활성화할 수 있길 원한다. 그래서 다른 STT Provider를 쓰거나 음성 입력을 끌 수 있다.
4. 소유자로서 비활성화한 번들 STT Provider가 서버 재시작·재접속 후에도 비활성 상태로 유지되길 원한다. 그래서 매번 다시 끄지 않아도 된다.
5. 소유자로서 비활성화한 번들 STT Provider를 다시 활성화할 수 있길 원한다. 그래서 필요할 때 바로 되돌릴 수 있다.
6. 소유자로서 번들 STT Provider는 활성/비활성과 인식 언어 설정만 바꿀 수 있고 endpoint·모델 파일·키·삭제·서버 연결 검사는 할 수 없길 원한다. 그래서 실수로 동작을 망가뜨리지 않는다.
7. 소유자로서 번들 STT Provider가 API로 임의 생성·수정·삭제되지 않길 원한다. 그래서 서버가 소유한 기본 Provider가 사용자 Provider로 오인되지 않는다.
8. 소유자로서 번들 STT Provider의 상태가 Provider 목록에서 번들·온디바이스·자동 감지·VAD 지원으로 표시되길 원한다. 그래서 어떤 방식으로 동작하는지 알 수 있다.
9. 소유자로서 음성 입력 시 오디오가 서버로 전송되지 않고 브라우저 안에서만 인식되길 원한다. 그래서 음성 원문이 서버 STT 제공자에게 전달되지 않는다.
10. 소유자로서 온디바이스 인식 결과가 기존 PTT·대화 제출·응답 스트리밍·TTS·barge-in 흐름에 그대로 들어가길 원한다. 그래서 별도 대화 경로를 배우지 않아도 된다.
11. 소유자로서 `Normal`과 `음성 어시스턴트` 모드의 PTT에서 번들 STT를 사용하길 원한다. 그래서 두 모드에서 같은 음성 입력을 쓴다.
12. 소유자로서 `SFW` 모드에서는 번들 STT와 VAD가 비활성화되길 원한다. 그래서 기존 SFW 계약이 유지된다.
13. 소유자로서 사용자 언어 설정에 따라 알맞은 인식 모델이 로드되고 영어가 기본으로 준비되길 원한다. 그래서 별도 모델 선택 없이도 영어와 내 언어를 쓸 수 있다.
14. 소유자로서 음성 인식 모델이 처음 사용할 때 컨테이너의 같은 출처 자산에서 로드되고 진행률이 표시되길 원한다. 그래서 기다리는 동안 상태를 알 수 있다.
15. 소유자로서 모델 로드를 취소할 수 있길 원한다. 그래서 원하지 않으면 전송을 중단할 수 있다.
16. 소유자로서 한 번 받은 모델이 캐시되어 다음 사용부터 빠르게 준비되길 원한다. 그래서 매번 큰 모델을 다시 받지 않는다.
17. 소유자로서 모델이 컨테이너의 같은 출처에서만 로드되고 외부 CDN·인터넷에 의존하지 않길 원한다. 그래서 외부 서비스에 음성 데이터나 요청이 가지 않는다.
18. 소유자로서 모델·WASM 자산의 버전과 무결성이 검증되길 원한다. 그래서 손상된 캐시나 다른 버전을 조용히 사용하지 않는다.
19. 소유자로서 브라우저가 온디바이스 WASM을 지원하지 않으면 이유를 안내받고 텍스트 입력을 계속 쓰길 원한다. 그래서 음성 입력이 불가능해도 대화가 막히지 않는다.
20. 소유자로서 모델 로드·엔진 오류가 나면 턴이 제출되지 않고 명확한 오류를 보길 원한다. 그래서 잘못된 전사로 대화가 오염되지 않는다.
21. 소유자로서 빈 전사는 기존처럼 "음성을 인식하지 못했습니다" 안내를 받길 원한다. 그래서 무음이나 잡음이 대화로 제출되지 않는다.
22. 소유자로서 녹음이 60초를 넘으면 기존처럼 자동 종료되길 원한다. 그래서 무한 녹음과 메모리 증가를 막는다.
23. 소유자로서 녹음 중 음소거하면 음성이 인식되지 않길 원한다. 그래서 민감한 말이 전사·제출되지 않는다.
24. 소유자로서 녹음 취소·새 세대 시작 시 이전 세대의 늦은 전사가 제출되지 않길 원한다. 그래서 취소한 말이 대화에 섞이지 않는다.
25. 소유자로서 페이지 숨김·오프라인·마이크 종료 시 온디바이스 인식과 VAD가 즉시 멈추길 원한다. 그래서 백그라운드에서 마이크가 계속 동작하지 않는다.
26. 소유자로서 이미 다른 STT Provider를 설정했다면 번들 STT가 그 Provider를 자동으로 덮어쓰지 않길 원한다. 그래서 기존 설정이 유지된다.
27. 소유자로서 다른 활성 STT Provider가 없을 때만 번들 STT가 선택되길 원한다. 그래서 명시적 설정이 우선한다.
28. 소유자로서 번들 STT를 비활성화해도 다른 STT Provider 설정이 바뀌지 않길 원한다. 그래서 Provider 전환이 독립적이다.
29. 소유자로서 서버가 음성 세션에서 온디바이스/서버 STT 실행 위치를 알려 주고 그에 맞는 입력만 받길 원한다. 그래서 잘못된 프레임이 조용히 처리되지 않는다.
30. 소유자로서 온디바이스 모드에서 오디오·커밋 프레임을 보내면 서버가 거부하길 원한다. 그래서 서버 STT가 의도치 않게 실행되지 않는다.
31. 소유자로서 서버 STT 모드에서 전사 프레임을 보내면 서버가 거부하길 원한다. 그래서 클라이언트가 서버 STT를 우회하지 못한다.
32. 소유자로서 온디바이스 STT 세션에서 VAD가 항상 tinyasr의 Silero VAD를 사용해 발화 진행과 끝을 판정하길 원한다. 그래서 별도 VAD 모델이나 중복 감지, VAD 비활성 경로를 두지 않는다.
33. 소유자로서 VAD가 발화 종료(`eou` > 0.5)와 유효한 전사가 있을 때만 턴을 제출하길 원한다. 그래서 침묵·낮은 신뢰도의 일시 정지가 턴으로 제출되지 않는다.
34. 소유자로서 로그·감사·메트릭에 오디오 바이트·Base64·전사 원문이 남지 않길 원한다. 그래서 민감한 음성 내용이 운영 기록에 퍼지지 않는다.
35. 소유자로서 tinyasr·Silero VAD·학습 데이터 출처와 라이선스가 고지되길 원한다. 그래서 재배포 조건을 확인할 수 있다.
36. 소유자로서 초기 설정 YAML에 번들 STT가 기록되지 않고, 초기 설정의 Provider 연결 검사 통과로 잘못 계산되지 않길 원한다. 그래서 기존 설치 절차가 유지된다.
37. 소유자로서 기존 서버 STT/TTS Provider와 요청 큐·사용량 정책이 번들 STT 추가로 바뀌지 않길 원한다. 그래서 기존 운영이 회귀하지 않는다.
38. 소유자로서 번들 STT를 끄거나 되돌려도 기존 Provider·대화·음성 설정이 보존되길 원한다. 그래서 마이그레이션과 롤백이 안전하다.
39. 소유자로서 컨테이너에 전체 언어 모델이 포함되어 자동 감지가 찾은 언어 모델을 같은 출처에서 바로 로드하길 원한다. 그래서 언어별로 모델을 따로 설치하지 않아도 된다.
40. 소유자로서 자동 감지가 활성화되어 있고 감지가 확실하면 해당 언어 모델로 전환해 계속 인식하길 원한다. 그래서 언어를 직접 고르지 않아도 된다.
41. 소유자로서 자동 감지가 확실하지 않으면 영어 모델을 유지하길 원한다. 그래서 잘못된 언어 전환이 잦지 않는다.
42. 소유자로서 인식 언어를 자동·한국어·영어로 설정하고 그 설정이 재접속 후에도 유지되길 원한다. 그래서 사용 환경에 맞는 모델을 고정할 수 있다.

## Implementation Decisions

### Provider 등록과 소유권

- Provider 저장소와 공개 DTO에 `source`(`user`/`bundled`)를 추가한다. 기존 Provider 행은 `user`로 마이그레이션한다. `adapter_type`에 `tinyasr`를 추가한다.
- 번들 STT Provider는 `provider_key=tinyasr`, `source=bundled`, `adapter_type=tinyasr`, `capabilities=["stt"]`, `capability_models.stt="auto"`, `speech_options.stt.language=null`(자동 감지), `enabled=true`, `is_default=false`, `fallback_order=100`, `allow_fallback=false`, 비밀 없음으로 시딩한다. `language=null`은 자동 감지, `ko`/`en`은 고정 언어를 뜻한다. `endpoint`는 네트워크 요청에 쓰지 않는 고정 식별자(`on-device://tinyasr`)를 저장하고 화면에는 endpoint 대신 온디바이스 실행 위치를 표시한다. 큐·사용량 정책·타임아웃 필드는 기존 스키마 호환을 위해 저장하지만 서버 발 요청에 사용하지 않는다.
- 번들 Provider는 서버 기동 시 소유자가 있으면 자동 시딩하고, 초기 설정 완료 시에도 시딩한다. 시딩은 멱등이며 사용자가 바꾼 `enabled`와 `speech_options.stt.language`를 보존하고 서버가 소유한 고정 필드만 재조정한다. 같은 `provider_key`의 사용자 Provider가 이미 있으면 덮어쓰지 않고 시딩을 건너뛰고 경고를 기록한다.
- 번들 Provider는 사용자가 생성·삭제할 수 없고, 수정 API는 `enabled`와 `speech_options.stt.language`만 허용한다. 그 밖의 필드(endpoint·capabilities·모델·키·타임아웃·기본 Provider·Fallback·큐·사용량 등)가 하나라도 오면 거부한다. 삭제 API와 서버 연결·모델 검사 API도 번들 Provider를 거부한다. UI는 번들 Provider 카드에서 활성 토글과 인식 언어 선택(자동·한국어·영어)만 제공하고 편집·검사·삭제·기본 Provider·Fallback·큐·사용량·비밀·endpoint 입력을 숨긴다.
- 번들 Provider의 마지막 검사 상태는 `untested`로 둔다. 서버 검사 API는 가짜 성공을 반환하지 않고 명시적으로 거부한다. Provider 목록 UI는 번들 Provider에 검사 상태 대신 `번들`·`온디바이스`·`자동 감지`·`VAD` 배지를 표시하고, 현재 인식 언어 설정과 초기 모델을 표시한다.
- 초기 설정의 Provider 연결 검사 통과 조건은 번들 Provider를 세지 않는다. 설치용 YAML 생성 시 번들 Provider를 제외하고, YAML에서 `adapter_type=tinyasr`을 거부한다. 초기 설정 화면에 번들 Provider가 보이더라도 편집·검사 대상이 아니며, 기존처럼 검사를 통과한 사용자 Provider가 하나 이상 있어야 초기 설정을 완료할 수 있다.

### 선택 우선순위

- STT Provider 선택은 기존 `is_default`·`fallback_order`·식별자 정렬을 유지하되, 활성 사용자 STT Provider를 번들 Provider보다 항상 먼저 선택한다. 번들 Provider는 다른 활성 STT Provider가 없을 때만 선택된다.
- 사용자가 번들 Provider를 비활성화하면 다른 STT Provider의 선택·설정·동작은 바뀌지 않는다. 번들 Provider를 다시 활성화해도 이미 활성인 사용자 STT Provider를 자동으로 덮어쓰지 않는다.
- Provider 목록·capability 조회·음성 설정은 `source`를 노출해 클라이언트와 운영 화면이 번들 Provider를 구분할 수 있게 한다. 기존 API 소비자는 새 필드를 무시해도 기존처럼 동작한다.

### 음성 실행 경계와 프로토콜

- `GET /api/v1/voice/capabilities`의 `stt`는 `available`, `supports_language`에 더해 `execution`(`server`/`on_device`), `engine`(온디바이스일 때 `tinyasr`), `model`(초기 로드 모델: 자동이면 `en`, 한국어면 `ko`, 영어면 `en`), `language`(`null`=자동 감지, `ko`, `en`), `auto_detect`(온디바이스일 때 true), `supports_vad`를 반환한다. 서버 STT Provider는 `execution=server`, `auto_detect=false`, `supports_vad=false`로 유지한다.
- `voice.start`는 캡처 형식을 명시한다. 서버 STT 세션은 기존처럼 24 kHz 모노 PCM `pcm_s16le`를 사용하고, 온디바이스 STT 세션은 16 kHz 모노 `pcm_f32le`를 사용한다. 서버는 선택된 STT 실행 위치와 `voice.start`의 `sample_rate`가 맞지 않으면 형식 오류로 거부한다.
- `voice.ready`는 유효한 STT 설명자(`execution`, `engine`, `model`, `language`, `auto_detect`, `supports_vad`)와 캡처 형식을 다시 알려 준다. 클라이언트는 이 설명자로 캡처·전사 방식을 결정하고, 준비한 방식과 다르면 세션을 중단하고 명시적 오류를 표시한다. 온디바이스 세션에서 `language`가 `null`이면 영어 모델을 먼저 로드하고 `tinylid` 자동 감지를 활성화한다.
- 온디바이스 세션에서 클라이언트는 오디오·커밋 프레임을 보내지 않고, 전사가 완성되면 새 클라이언트→서버 프레임 `voice.transcript`(`{"text": "..."}`)를 보낸다. 서버는 온디바이스 `recording` 단계에서만 이 프레임을 받아 기존 서버 STT 결과와 같은 검증(공백 제거, 1~4000자, 영숫자 최소 1자)을 적용하고 기존 `submit_transcript` 경로로 제출한다. 서버는 같은 `voice.transcript` 이벤트로 전사를 확인해 주고 `voice.turn`·응답·TTS·barge-in 흐름을 이어 간다.
- 온디바이스 세션에서 `voice.audio`·`voice.commit`을 받으면 서버는 턴을 제출하지 않고 프로토콜 오류로 거부한다. 서버 STT 세션에서 `voice.transcript`를 받으면 같은 방식으로 거부한다. 잘못된 프레임이 조용히 서버 STT나 다른 턴으로 이어지지 않는다.
- 전사 검증 실패(빈 문자열·공백·영숫자 없음·길이 초과)는 기존 서버 STT 실패와 같은 `voice.failed`(`stage=stt`, `code=empty_transcript` 또는 명시적 오류 코드)로 처리하고 턴을 제출하지 않는다. 세대·시퀀스·취소·barge-in 규칙은 기존과 동일하며, 이전 세대의 늦은 전사 프레임은 무시된다.
- 서버 STT Provider(OpenAI-compatible 등)의 요청 경로·큐·사용량·오류 계약은 바뀌지 않는다. 번들 온디바이스 STT는 서버 발 요청이 없으므로 프로바이더 요청 큐와 사용량 원장 대상이 아니다. Provider 등록·선택·활성/언어 설정과 전사 제출의 인증·정책 경로는 서버가 계속 관리한다.

### 온디바이스 엔진과 캡처

- tinyasr는 전용 Web Worker에서 실행한다. Worker는 WebAssembly 모듈과 Silero VAD ONNX, 사용자 언어 설정에 해당하는 모델, 자동 감지용 `tinylid`를 로드하고 한 번에 하나의 인식 세션을 소유한다. 메인 스레드는 오디오 캡처와 UI만 담당한다.
- WebAssembly는 SIMD128 단일 스레드 빌드를 기본으로 사용하고, 브라우저가 Relaxed SIMD를 검증하면 해당 빌드를 사용한다. SharedArrayBuffer·COOP/COEP·멀티스레드 빌드는 요구하지 않는다. 이후 필요하면 교차 출처 격리가 있는 환경에서만 멀티스레드로 확장하되 이 스펙의 계약은 바꾸지 않는다.
- 마이크 캡처는 기본 AudioContext의 기기 샘플레이트로 열고 AudioWorklet에서 16 kHz 모노 Float32로 리샘플링해 40 ms(640 샘플) 청크로 Worker에 전달한다. 일부 환경에서 16 kHz AudioContext가 무음을 주는 문제를 피하기 위해 16 kHz 컨텍스트를 직접 열지 않는다.
- tinyasr 세션에는 16 kHz 모노 Float32 [-1, 1] 오디오를 공급한다. 세션은 PTT 한 번 또는 연속 대화의 한 발화 단위로 만들고, 종료 시 `finish`로 남은 이벤트를 모두 소진한 뒤 해제한다. 전사는 확정된 `commit` 단어를 순서대로 합쳐 만들고, `partial`은 진행 상태와 VAD 발화 판정에만 사용한다. 문단 모델(`tinypar`)은 사용하지 않는다. 언어 자동 감지(`tinylid`)는 사용자 언어 설정이 자동일 때 활성화한다.
- 언어 설정이 자동(`language=null`)이면 영어(`en-ru-uk`) 모델을 먼저 로드하고 `tinylid`를 함께 로드한다. `tinylid`는 VAD를 통과한 음성만으로 언어를 감지하고, 확실한 언어가 현재 모델과 다르면 컨테이너의 해당 언어 모델을 로드해 지금까지 버퍼링한 오디오를 새 모델에 다시 공급한다. 감지가 확실하지 않으면 영어 모델을 유지한다. 언어 설정이 `ko` 또는 `en`이면 해당 모델을 로드하고 자동 전환하지 않는다.
- PTT는 기존 녹음 시작·완료·60초 제한·음소거·취소·세대 무효화 계약을 유지한다. 음소거 중에는 로컬 엔진에 무음만 공급해 발화가 전사되지 않게 한다. 완료 시 유효한 전사가 있으면 `voice.transcript`를 한 번 보내고, 없으면 기존 빈 전사 안내를 표시하고 턴을 제출하지 않는다.
- 온디바이스 모드에서 PTT를 시작하면 클라이언트는 먼저 모델·WASM·VAD·자동 감지 자산이 준비됐는지 확인하고, 필요하면 같은 출처 자산 로드 진행률을 표시한다. 준비가 끝난 뒤에만 음성 WebSocket 세션을 열고 마이크를 연다. 준비 실패·취소 시 세션을 열지 않거나 취소하고 턴을 제출하지 않는다.
- 엔진과 모델은 음성 세션이 끝난 뒤 즉시 해제하지 않고 재사용하되, 일정 유휴 시간이 지나거나 페이지 숨김·오프라인 전환 시 Worker를 종료해 메모리를 회수한다. 다음 사용 시 캐시에서 다시 로드한다.
- 오류는 `wasm_unsupported`, `model_download_failed`, `model_integrity_failed`, `model_load_failed`, `on_device_engine_failed`, `empty_transcript` 등 안정적인 코드로 구분하고 화면에는 한국어 안내와 텍스트 입력 유지 방법을 표시한다. 오류 코드·전사 원문을 콘솔·로그에 남기지 않는다.

### 모델 자산·캐시·라이선스

- 컨테이너 이미지는 업스트림의 고정 커밋 기준으로 tinyasr WebAssembly 빌드, Silero VAD ONNX, `tinylid` 언어 감지 모델, 업스트림의 전체 언어 모델 팩을 포함한다. 웹은 이 자산을 같은 출처 정적 자산으로 제공한다. 런타임에 GitHub·HuggingFace·CDN 등 외부 네트워크에서 받지 않는다. 자산 매니페스트에 업스트림 커밋, 라이브러리 API 버전, 모델·VAD·자동 감지 모델 버전, 언어 코드와 모델 파일 매핑, 파일 크기, SHA-256을 기록한다.
- 브라우저는 사용자 언어 설정에 따라 필요한 모델만 로드한다. 자동(`language=null`)이면 영어(`en-ru-uk`)를 기본으로 먼저 로드하고 `tinylid` 감지 결과에 따라 해당 언어 모델을 같은 출처에서 추가로 로드한다. `ko`/`en` 설정이면 해당 모델만 로드한다. 모든 모델을 한 번에 메모리에 올리지 않는다.
- 로드한 모델과 VAD·자동 감지 자산은 같은 출처에서 받아 바이트의 SHA-256을 매니페스트와 대조한 뒤 브라우저의 IndexedDB에 버전별로 저장한다. 서비스 워커의 정적 셸 캐시에는 넣지 않는다. 서비스 워커 활성화 시 다른 캐시를 지우는 기존 정리 정책과 충돌하지 않도록 모델 캐시는 Cache Storage가 아니라 IndexedDB를 사용한다.
- 캐시된 모델은 버전과 무결성을 확인해 사용하고, 손상·불일치·구버전 캐시는 삭제하고 다시 받는다. 로드 중복 요청은 하나로 합치고 진행률·취소를 지원한다. WASM·VAD·자동 감지·모델은 앱 셸 초기 설치 용량에 포함하지 않는다. 컨테이너 이미지에는 전체 모델이 포함되므로 이미지 크기 증가를 배포 문서에 기록한다.
- tinyasr와 모델 파일의 라이선스 고지, Silero VAD(MIT)와 학습 데이터(YODAS v3, CC BY 3.0) 출처를 자산 디렉터리와 라이선스 고지에 포함한다. 업스트림 라이선스는 구현 시점의 실제 `LICENSE`·README로 다시 확인하고, 고정 커밋의 라이선스 파일을 함께 보관한다.

### VAD와 발화 종료

- VAD는 온디바이스 STT가 선택된 모든 세션에서 tinyasr 세션에 내장된 Silero VAD를 무조건 사용한다. VAD 비활성 설정이나 VAD 없이 인식하는 경로를 두지 않는다. 별도 VAD 모델·에너지 임계값 게이트·서버 VAD를 추가하지 않는다. tinyasr는 모델이 지정한 VAD 임계값과 자체 VAD 상태를 사용한다.
- tinyasr C API는 VAD 확률을 직접 노출하지 않고 VAD를 통과한 음성에 대해 `partial`·`commit`·`eou` 이벤트를 반환한다. 웹은 비어 있지 않은 `partial` 또는 `commit`이 오면 발화가 진행 중인 것으로, `eou.p > 0.5`이면 문장이 끝난 것으로, `eou.p <= 0.5`이면 발화가 이어질 수 있는 일시 정지로 판정한다.
- 연속 대화 소비자는 `eou.p > 0.5`이고 유효한 전사가 있을 때만 한 발화를 제출한다. 무음, 빈 전사, `eou.p <= 0.5`, 미완성 `partial`만으로는 제출하지 않는다. 이 스펙은 이 판정을 제공하는 VAD/EOU 엔진 계약까지 구현하며, 연속 대화 모드의 화면·호출어·자동 재생 정책은 #9 범위다.
- VAD와 캡처는 기존 음성 입력 중지 조건을 그대로 따른다. `SFW` 모드, 페이지 숨김, 오프라인, 마이크 트랙 종료, 세션 취소, 캐릭터 전환 시 즉시 중지하고 지연 이벤트를 폐기한다. 모바일 백그라운드·잠금 상태에서 마이크나 VAD가 계속 동작한다고 보장하지 않는다.

### UI와 접근성

- Provider 설정의 번들 STT 카드는 `번들`·`온디바이스`·`자동 감지`·`VAD` 배지, 실행 위치, 현재 인식 언어 설정과 초기 모델을 표시하고 활성 토글과 인식 언어 선택(자동·한국어·영어)만 제공한다. 편집·연결 검사·삭제·기본 Provider·Fallback·큐·사용량·비밀·endpoint 관련 컨트롤은 렌더링하지 않는다. "번들 STT는 기본 제공됩니다. 활성 상태와 인식 언어만 설정할 수 있습니다." 안내를 표시한다.
- Provider 생성 모달과 Provider 타입 선택에는 `tinyasr`를 노출하지 않는다. 초기 설정 화면에서도 번들 STT는 읽기 전용으로 표시되고 검사·편집 대상이 아니다.
- 음성 입력 UI는 모델 로드·인식 중·실패 상태를 `aria-live` 상태 문구로 알린다. PTT 버튼·활성 토글은 키보드 포커스와 접근성 이름을 유지하고, 온디바이스 준비 중에도 취소할 수 있어야 한다. `음성 어시스턴트` 모드에서 실패하면 기존처럼 `Normal` 모드 텍스트 입력 안내를 유지한다.
- `SFW` 모드에서는 번들 STT·VAD·PTT를 비활성화하고 텍스트 입력만 유지한다. 기존 `Normal`/`SFW`/`음성 어시스턴트` 모드 계약과 `음성 어시스턴트`의 PTT 전용 입력은 바꾸지 않는다.

### 보안·프라이버시·관측성

- 온디바이스 STT는 오디오 바이너리와 전사 원문을 서버로 보내지 않는다. 전사 원문은 기존 음성 WebSocket으로 제출되어 기존 대화·정책·기억·로그 규칙을 따른다. 운영 로그·감사·메트릭에는 오디오 바이트·Base64·전사 원문을 기록하지 않고 실행 위치·모델·오류 코드·길이·지연 같은 비민감 메타데이터만 남긴다.
- 전사 제출은 기존 음성 WebSocket의 인증·Origin 검증·재증명·세대·시퀀스·활성 캐릭터 컨텍스트를 그대로 통과한다. 별도 인증 우회 REST 경로를 추가하지 않는다. 서버는 온디바이스 Provider를 서버 STT 제공자처럼 실행하지 않으며, 서버 측 `transcribe` 경로가 호출되면 명시적 오류(`on_device_only`)로 실패한다.
- 번들 Provider는 코드가 소유하므로 API·YAML로 생성·삭제할 수 없고, 수정은 활성/비활성과 인식 언어 설정만 허용한다. 모델·WASM·자동 감지 자산은 같은 출처 자산과 매니페스트 무결성 검증으로만 로드하고 외부 URL을 허용하지 않는다.

### 마이그레이션과 호환

- DB 마이그레이션은 Provider 테이블에 `source`를 추가하고 `adapter_type` 허용 목록에 `tinyasr`를 추가한다. 기존 Provider는 `source=user`로 유지하고 기존 데이터·비밀·설정을 바꾸지 않는다. 다운그레이드는 번들 Provider 행을 제거한 뒤 추가 컬럼·제약을 되돌린다.
- 인메모리 Provider 저장소와 PostgreSQL 저장소, Provider API·DTO·웹 타입이 `source`와 `tinyasr`를 동일하게 다룬다. 기존 Provider 생성·수정·삭제·검사·큐·사용량 API와 테스트는 그대로 통과해야 한다.
- 설치용 YAML의 Provider 스키마는 `tinyasr`를 허용하지 않는다. 기존 YAML의 Provider 적용·저장·재기동 흐름은 번들 Provider 때문에 바뀌지 않는다.
- 롤백 시 번들 Provider 행과 관련 UI·프로토콜 확장을 되돌려도 사용자 Provider·대화·음성 설정은 보존된다. 클라이언트가 온디바이스 Provider를 지원하지 않으면 서버는 기존처럼 STT 미지원/텍스트 폴백으로 동작한다.

## Testing Decisions

- **좋은 테스트의 기준**: 내부 함수 이름이나 구현 구조가 아니라 외부에서 관찰 가능한 계약을 확인한다. "번들 Provider가 자동 등록되고 활성/비활성과 인식 언어 설정만 허용되는가", "온디바이스 세션에서 오디오가 서버로 가지 않고 전사만 기존 흐름으로 제출되는가", "사용자 언어 설정과 자동 감지에 따라 컨테이너의 올바른 모델이 로드되는가", "실행 위치가 다른 프레임이 거부되는가", "VAD/EOU가 항상 tinyasr VAD로 침묵·낮은 신뢰도에서 제출하지 않는가", "기존 서버 STT/TTS·초기 설정·마이그레이션이 유지되는가"를 본다. 테스트 더블은 유닛 테스트 내부에만 두고 제품 브라우저에 시험 모드나 가짜 성공 경로를 넣지 않는다.
- **Seam 1 — Provider 저장소·API·초기 설정·음성 서버 경계**
  - 기존 `tests/test_providers_api.py`, `tests/test_provider_service_typecast.py`, `tests/test_voice_api.py`, `tests/test_server_boot.py`, `tests/test_bundled_seeding.py`, `tests/test_migrations.py`를 확장한다.
  - 자동 시딩·멱등·활성/언어 설정 보존·고정 필드 재조정·`provider_key` 충돌 시 사용자 Provider 보존, 생성/삭제/그 외 수정/검사 거부, `source`·`adapter_type` 마이그레이션과 다운그레이드, 설치 YAML 제외·초기 설정 Provider 준비 조건 비포함을 확인한다.
  - STT 선택 우선순위(사용자 Provider 우선, 번들 Provider는 대체), `/api/v1/voice/capabilities`와 `voice.ready`의 실행 위치·초기 모델·언어 설정·자동 감지·VAD 설명자, 온디바이스 `voice.transcript` 제출·검증·빈 전사·취소·늦은 프레임, 온디바이스에서 `voice.audio`/`voice.commit` 거부, 서버 모드에서 `voice.transcript` 거부, 기존 서버 STT/TTS·큐·사용량 회귀를 확인한다.
  - 초기 설정 API에서 번들 Provider가 검사 통과 Provider로 계산되지 않고 YAML에 기록되지 않는지 확인한다. 기존 선례: `tests/test_setup_api.py`, `tests/test_bootstrap_setup.py`.
- **Seam 2 — 웹 음성 세션·온디바이스 엔진·Provider 카드 경계**
  - 기존 `apps/web/tests/voice.test.ts`를 확장해 `voice.transcript` 프레임, `voice.start`의 16 kHz/24 kHz 형식 분기, `voice.ready` 설명자 처리, 오류 메시지·늦은 세대 무시·음소거를 확인한다.
  - 새 `apps/web/tests/tinyasr.test.ts`에서 자산 매니페스트(전체 모델·언어 매핑·무결성)·캐시 키·사용자 언어 설정별 모델 선택·자동 감지 시 영어 초기 모델과 `tinylid` 전환·이벤트(`partial`/`commit`/`eou`)→전사 조립·VAD/EOU 제출 판정·모델 로드 취소·브라우저 미지원 오류 매핑을 Worker 경계의 유닛 테스트 더블로 확인한다. 실제 WASM·모델 바이너리는 이 유닛 테스트에서 실행하지 않는다.
  - Provider 카드·음성 UI 렌더링 테스트에서 번들 Provider가 활성 토글과 인식 언어 선택만 제공하고 편집·검사·삭제·endpoint·키·큐·사용량 입력을 렌더링하지 않는지, 모델 준비·실패 상태가 `aria-live`로 전달되는지 확인한다. 기존 선례: `apps/web/tests/chat-composer.test.ts`, `apps/web/tests/integration-card.test.ts`.
- **Seam 3 — 실제 서버 기반 Playwright 검증**
  - 기존 `apps/web/e2e/voice.spec.ts`·`apps/web/e2e/providers.spec.ts`의 실제 서버 하네스를 확장한다. 번들 Provider 자동 등록·활성 토글·인식 언어 설정·Provider 카드 표시·초기 설정 YAML 제외를 확인한다.
  - 온디바이스 음성 입력은 실제 tinyasr WASM·전체 모델 자산을 사용하는 실제 브라우저 검증으로 확인한다. 영어·한국어 음성 fixture가 준비되면 Playwright의 가짜 마이크 입력으로 전사 제출·`voice.audio` 미전송·TTS 완료까지 확인한다. fixture가 없으면 실제 WASM 로드·빈 전사·브라우저 미지원·모델 로드 실패 경로까지만 검증하고, 성공 전사는 실기기 수동 검증 항목으로 남긴다. 가짜 엔진 주입이나 시험 모드로 성공을 대신하지 않는다.
  - 실제 tinyasr 모델 로드 용량·컨테이너 이미지 크기·메모리·모바일 성능·청취 품질은 실기기 검증 항목으로 기록하고, 검증하지 않은 항목을 완료로 표시하지 않는다.
- 새 테스트 seam을 만들지 않고 기존 seam을 확장한다.

## Out of Scope

- 연속 대화 모드 UI·전환 정책, 로컬 호출어(웨이크 워드) 인식, 자동 재생, 모바일 백그라운드·잠금 상태 동작. 이 항목은 [#9](https://github.com/CultrCamp/PDA/issues/9)로 분리하며 이 스펙의 VAD/EOU 계약을 소비한다.
- `tinypar` 문단 모델, 업스트림에 없는 추가 언어 모델, 사용자 정의 모델·모델 파일 선택 UI.
- 서버에서 tinyasr를 실행하는 추론·VAD 경로.
- 스트리밍 `partial` 전사의 채팅 화면 실시간 표시·자막 UI.
- 기기별 자동 대체 STT Provider 전환. 온디바이스 Provider를 실행할 수 없는 기기에서는 명시적 오류와 텍스트 입력을 사용한다.
- 번들 STT의 사용량 원장·비용 계산·프로바이더 요청 큐 적용(서버 발 요청 없음).
- 사용자 Provider 생성 UI의 `tinyasr` 타입 노출, 설치 YAML의 `tinyasr` Provider 설정.
- tinyasr 모델 학습·파인튜닝, 음성 복제, 외부 STT 서비스 변경.
- GitHub 이슈 생성(`to-spec` 규칙에 따라 이슈를 만들지 않는다).

## Further Notes

- 업스트림 확인(2026-12-31): `https://github.com/dkaraush/tinyasr`. 공개 API 헤더 버전 10, 모델 파일 형식 TZF7, 라이브러리 버전 0.1.0. 태그·릴리스는 없다. 웹 데모는 WebAssembly 단일 스레드 폴백과 선택적 멀티스레드 빌드를 사용하고, 16 kHz 모노 Float32 오디오를 `tinyasr_session_push`/`finish`에 전달한다. 세션 이벤트는 `commit`, `replace`, `partial`, `eou`이며 `eou.p > 0.5`가 문장 종료다. `tinyasr_load`는 인식 모델과 Silero VAD ONNX(v5/v6)를 함께 요구한다.
- 라이선스 확인: 2026-12-29 커밋 `ded454fb883c967cbb970a866170ada4b7f85fc9`에서 GPL-3.0-or-later에서 Apache-2.0으로 변경됐다. 현재 `main`의 `LICENSE`와 README는 Apache-2.0이며 모델 파일도 Apache-2.0 범위다. 학습 데이터는 YODAS v3(CC BY 3.0), VAD는 Silero VAD(MIT)다. Context7 인덱스는 변경 직전 커밋(`8bdecc4d`)을 GPL-3.0으로 표시하므로 구현 시 고정 커밋의 `LICENSE`·README를 다시 확인하고 라이선스 파일을 함께 보관한다.
- 업스트림 언어 모델은 약 30여 개 팩(각 gzip 약 30~38 MiB)으로, 컨테이너 이미지에 전체 모델을 포함하면 이미지 크기가 수백 MiB~1 GiB 규모로 증가한다. 영어는 `en-ru-uk.tzf`(gzip 약 33.4 MiB)로 로드하고, 한국어는 `ko.tzf`(gzip 약 36.0 MiB, TZF7)다. 언어 자동 감지는 `tinylid`(약 4 MiB)로 수행한다. 이 수치는 업스트림 공개 자료 기준이며 이 제품의 실기기·대화 품질 검증 결과가 아니다.
- 2026-12-31 추가 결정으로 컨테이너에 전체 언어 모델과 `tinylid`를 포함하고, 사용자 언어 설정에 따라 모델을 로드하며, 자동 설정에서는 영어를 초기 모델로 로드하고 자동 감지를 활성화한다. 자동 감지가 확실하면 해당 언어 모델로 전환하고, 확실하지 않으면 영어를 유지한다. VAD는 온디바이스 STT 세션에서 항상 사용하며 VAD 비활성 경로를 두지 않는다. 연속 대화·호출어는 #9로 분리한다.
- VAD는 tinyasr 세션 내부에서 Silero VAD로 동작하며 C API가 별도 VAD 확률 이벤트를 노출하지 않는다. 이 스펙은 `partial`/`commit`/`eou` 이벤트로 발화 상태를 파생하고, 별도 VAD 모델을 추가하지 않는다. `eou.p <= 0.5`는 일시 정지로 취급한다.
- 현재 웹 음성 입력은 24 kHz 모노 PCM `pcm_s16le`를 서버로 보내고 서버 STT가 전사한다. 이 스펙은 온디바이스 세션에만 16 kHz `pcm_f32le` 캡처와 `voice.transcript` 제출을 추가하며, 서버 STT 세션 계약은 바꾸지 않는다.
- 현재 서비스 워커는 활성화 시 `pda-shell-*` 이외 캐시를 삭제하고 `/models/`를 셸 캐시 대상에 포함하지 않는다. 모델 캐시를 IndexedDB에 두어 이 정책과 충돌하지 않게 한다.
- 현재 초기 설정 Provider 준비 조건은 활성 Provider의 마지막 검사 상태가 `ok`인 것이다. 번들 Provider는 `untested`로 두어 이 조건을 대신하지 않게 하고, 설치용 YAML 생성에서 제외한다.
- 이 스펙은 로컬 문서가 정본이며 `to-spec` 규칙에 따라 GitHub 이슈를 만들지 않는다.

### 요구사항 보존 대응표

| 원문 및 승인 근거 | 보존할 동작·제약 | 변경 후 위치 또는 담당 이슈 | 처리 상태와 변경 승인 근거 | 검증 기준·증거 |
| --- | --- | --- | --- | --- |
| 2026-12-31 사용자 지시 "tinyasr을 이용한 번들 STT Provider" | 번들 STT Provider 자동 등록·활성/비활성·인식 언어 설정·웹 온디바이스 WASM | 이 스펙, ADR-047, FR-06/13/14/23, US-27 | 신규 추가 | Testing Decisions Seam 1~3 |
| 2026-12-31 사용자 지시 "VAD기능은 tinyasr의 VAD를 이용해 구현한다" + 추가 결정 "VAD를 위해 무조건 사용한다" | 온디바이스 STT 세션에서 tinyasr 내장 Silero VAD를 항상 사용, 별도 VAD·VAD 비활성 경로 금지 | 이 스펙, ADR-047, FR-06 | 신규 추가·연속 대화 UI는 #9로 분리 | Testing Decisions Seam 2·3, `eou` 판정 단위 테스트 |
| 2026-12-31 추가 결정 "컨테이너에는 전체 모델 저장하고, 사용자 언어 설정에 따라 로드한다. 영어는 기본으로 로드하고, auto detecting 활성화 한다" | 컨테이너에 전체 모델·tinylid 포함, 언어 설정별 로드, 영어 기본 초기 모델, 자동 감지 | 이 스펙, ADR-047, FR-06, US-27.13·39~42 | 신규 추가 | Seam 1·2 자산 매니페스트·언어 선택·자동 감지 테스트 |
| 2026-12-31 추가 결정 "연속 대화·호출어 분리" | VAD/EOU 계약만 제공하고 연속 대화·호출어 UI는 #9 | 이 스펙, ADR-047, FR-06 | 유지·분리 명시 | Out of Scope, #9 |
| FR-06 "VAD, 호출어, 오디오 분석/립싱크는 가능한 클라이언트에서 처리" | VAD·음성 처리를 클라이언트에서 수행 | FR-06, ADR-007, 이 스펙 | 유지·온디바이스 STT/VAD 구체화 | Seam 2, 실브라우저 검증 |
| FR-06 "LLM/STT는 OpenAI 호환 소스를 기본으로 하며... 기능별 독립 소스로 분리" | 서버 STT Provider와 기존 OpenAI-compatible 경로 유지 | FR-06, FR-14, 이 스펙 | 유지·온디바이스 번들 Provider를 추가 | 기존 `tests/test_voice_api.py`, `tests/test_providers_api.py` 회귀 |
| FR-14 "프로바이더로 들어오는 모든 요청은 내부 리퀘스트 큐를 통해 처리" | 서버가 실행하는 Provider 요청의 큐 강제 | FR-14, ADR-024, 이 스펙 | 유지·온디바이스 STT는 서버 발 요청이 없어 대상 아님을 명시 | Seam 1 기존 큐 테스트 회귀 |
| FR-23 "STT/TTS 계측, 민감 원문 미기록" | 오디오·Base64·전사 원문 미기록 | FR-23, 이 스펙 | 유지·온디바이스 메타데이터만 기록 | Seam 1 로그·감사 검증 |
| ADR-003 "AI Provider는 모델 추론 기능만 담당, 서버에서 실행" | Provider 경계와 서버 실행 원칙 | ADR-003, ADR-047, 이 스펙 | 변경: 온디바이스 STT는 클라이언트 실행 예외로 추가, 서버는 등록·선택·전사 제출만 관리 | Seam 1, ADR-047 |
| ADR-012 "OpenAI-compatible 단일 AI 소스 통합" | 기존 OpenAI-compatible 소스·기능별 모델 선택 유지 | ADR-012, 이 스펙 | 유지·비-AI 소스가 아닌 번들 Provider 추가 | 기존 Provider 테스트 회귀 |
| ADR-019 "Normal/SFW/음성 어시스턴트 모드, PTT 계약" | 모드·PTT·SFW 비활성·음성 어시스턴트 PTT 전용 | ADR-019, FR-13, 이 스펙 | 유지·온디바이스 STT/VAD도 같은 중지 조건 적용 | 기존 `apps/web/e2e/voice.spec.ts`, `sfw-and-viewport.spec.ts` 회귀 |
| ADR-028 "라이선스·출처 고지" | 번들 자산·업스트림 고지 | ADR-028, 이 스펙 | 유지·tinyasr/Silero/YODAS 고지 추가 | 라이선스 자산·고지 매니페스트 검증 |
| 초기 설정 "활성 Provider 하나 이상의 마지막 연결·모델 검사 통과" | 초기 설정 완료 조건 | FR-24/25/26, 이 스펙 | 유지·번들 STT는 검사 통과로 계산하지 않음 | `tests/test_setup_api.py`, `tests/test_server_boot.py` |
| ADR-026 "설치용 YAML Provider 설정" | Provider 설정을 YAML에 저장·재기동 적용 | ADR-026, 이 스펙 | 유지·번들 Provider는 YAML에서 제외 | `tests/test_install_config.py`, `tests/test_server_boot.py` |
| `to-spec` 규칙 | GitHub 이슈를 만들지 않음 | 이 스펙 | 유지 | 이슈 미생성 |
