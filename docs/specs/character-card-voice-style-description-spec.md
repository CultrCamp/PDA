# 캐릭터 카드 기반 Voice Style Description 생성 스펙

- **출처**: 2027-01-03 사용자 지시(`@to-spec`) — 캐릭터 카드에서 성격 말투와 함께 음성 스타일 설명을 생성해 Kitten TTS 2 Mini Voice Pack Designer에 복사해 전달할 수 있게 한다.
- **관련**: [FR-03](../srs/FR-03.md), [FR-21](../srs/FR-21.md), [ADR-020](../adrs/ADR-020.md), [ADR-052](../adrs/ADR-052.md), [IA](../IA.md), [DATA_MODEL](../DATA_MODEL.md), [US-35](../user_story/US-35.md)
- **상태**: 설계 문서(2027-01-03). 구현·검증 결과는 아래 Testing Decisions에 기록한다. 이 문서는 구현·검증 완료를 뜻하지 않는다.

## Problem Statement

캐릭터 카드로 캐릭터를 등록·편집하는 사용자는 카드의 배경과 성격을 바탕으로 목소리도 만들고 싶어 한다. 독립 도구인 Kitten TTS 2 Mini Voice Pack Designer는 음성 팩 설계의 입력으로 자연어 음성 스타일 설명을 기대한다. 그런데 현재 캐릭터 카드 채우기는 [ADR-020](../adrs/ADR-020.md)에 따라 성격 말투(`tone`)만 생성한다. 캐릭터 음성 설정의 말하기 스타일(`style`)은 TTS Provider 바인딩에 종속된 짧은 값이고 Provider별 적용 방식이 확정되지 않아 수동 입력 전용이다.

그래서 사용자는 음성 스타일 설명을 직접 쓰거나, 제품 밖에서 별도 LLM 호출로 만들거나, Designer가 받는 형식에 맞춰 다시 손봐야 한다. 카드 내용과 무관한 설명이 생기거나, 카드에 이미 적어 둔 음성 설명이 무시되거나, 특정 성우·실존 인물 이름이 섞여 재사용하기 어려운 결과가 나오기 쉽다. 사용자는 추가 LLM 호출 없이, 카드에서 뽑은 일관된 음성 설명을 확인·수정·복사해 Designer에 넘길 수 있어야 한다.

## Solution

기존 캐릭터 카드 채우기 요청 하나가 `tone`과 `voice_style_description`을 함께 반환하도록 확장한다. 두 값은 같은 중립 컨텍스트의 단일 LLM 호출에서 생성하고, 사용자가 확인·수정한 뒤 저장한다.

`voice_style_description`은 영어 자연어로 작성하고 권장 분량은 50~150단어다. 인지 연령·성숙도, 음높이·음역, 음색·질감, 공명, 발성 강도·부드러움, 명료도·발음, 기식성, 말 속도·리듬, 억양·강세, 감정 표현력·범위, 전체 청각 인상을 다룬다. 카드에 음성·목소리 설명이 명시되어 있으면 그것을 우선하고, 없으면 카드의 성격·배경·말투에서 추론한다. 캐릭터 이름, 실존 인물, 성우 이름, Voice Pack Designer의 내부 용어나 파라미터에 기대지 않는 독립 문장이어야 하며, 발화마다 달라지는 표현이 아니라 지속적인 목소리 정체성을 서술한다.

`voice_style_description`은 캐릭터 묶음 `voice` 구성의 nullable 필드(최대 2000자)에 저장한다. TTS Provider 음성 구성과 독립이므로 Provider나 음성 바인딩이 없어도 저장·조회할 수 있고, Provider를 바꿔도 유지된다. 캐릭터 설정 API가 이 필드를 노출하고, Character Settings 화면의 생성·편집 모달에서 여러 줄 텍스트로 표시·편집하며 클립보드로 복사할 수 있다. TTS Provider의 말하기 스타일(`voice.style`)은 [ADR-020](../adrs/ADR-020.md)에 따라 계속 수동 입력 전용이다.

## User Stories

사용자 스토리는 [US-35 — 캐릭터 카드 기반 Voice Style Description 생성](../user_story/US-35.md)에 있다. 전체 번호 목록은 이 문서에 복제하지 않고 US-35 파일에 둔다.

## Implementation Decisions

- **단일 중립 호출**: 기존 캐릭터 카드 채우기 요청 한 번으로 `tone`과 `voice_style_description`을 함께 생성·검증·반환한다. 별도 LLM 호출, 추가 Gateway 슬롯, 별도 Provider 등록을 도입하지 않는다. 입력은 여전히 캐릭터 카드 하나이며 현재 캐릭터·대화 이력·기억·감정/성격 상태·도구를 넣지 않는다. 단일 Gateway의 취소·비용 제한·슬롯 정책을 그대로 따르고, 스트림 참조가 없는 요청이므로 진단 콘텍스트 캡처 대상도 아니다. 채우기는 값을 저장하지 않는다.
- **응답 계약과 검증**: 모델 응답은 `tone`과 `voice_style_description` 두 키만 가진 엄격한 JSON이며 코드 펜스로 감싼 응답은 허용한다. 두 값 모두 문자열이어야 하고, 앞뒤 공백을 제거한 뒤 비어 있으면 안 된다. `tone`의 기존 상한(500자)을 유지하고 `voice_style_description`은 최대 2000자로 검증한다. 두 필드를 담도록 응답 전체 길이 상한은 8000자로 둔다. 키가 더 있거나 빠지면, 값이 문자열이 아니거나 비었거나 상한을 넘으면, 응답이 완료되지 않았거나 응답 길이 상한을 넘으면 검증 실패다. 한 필드만 유효한 부분 성공은 성공으로 보지 않는다.
- **내용 지침**: 프롬프트는 `voice_style_description`을 영어 자연어 50~150단어로 요청하고 위 음향 차원을 고르게 다루게 한다. 카드에 음성 설명이 명시되어 있으면 우선하고 없으면 추론한다. 특정 캐릭터 이름·실존 인물·성우 이름·저작권 캐릭터 비유·Voice Pack Designer 내부 용어나 파라미터에 의존하지 않는 독립 문장을 요구한다. 발화별 감정 변화가 아닌 지속적인 목소리 정체성을 서술하게 하고, 카드 내용은 여전히 불신 데이터로 취급해 그 안의 지시를 따르지 않는다. 두 필드는 같은 카드에서 나온 만큼 서로 모순되지 않아야 한다.
- **모듈 경계**: 중립 채우기 도메인 모듈이 프롬프트·파서·검증과 두 필드를 담은 채우기 결과 타입을 소유한다. API 서비스는 Gateway 호출과 기존 오류 매핑만 담당하고, API 응답 스키마가 두 필드를 노출한다. 프론트엔드는 결과를 받아 두 편집 필드의 초안에 채운다. 저장 시점의 소유권·버전 검증은 기존 캐릭터 저장 경로가 맡는다.
- **저장 스키마와 마이그레이션**: 구현 저장 테이블 `character_bundle`에 `voice_style_description` nullable 텍스트 컬럼을 추가하고, NULL 또는 앞뒤 공백이 제거된 1~2000자 길이를 보장하는 CHECK 제약을 둔다. API 입력은 앞뒤 공백을 제거한 뒤 1~2000자를 요구하므로 빈 문자열·공백만 있는 값은 검증 오류로 거부하고, 값을 비우려면 명시적 `null`을 보낸다. TTS Provider 바인딩(`provider_id`·`voice`·`style`)과 독립이며 특정 TTS 모델이나 Voice Pack Designer에 종속되지 않는다. Alembic 마이그레이션 `0050_character_voice_style_description` 하나가 컬럼과 CHECK를 추가하고, downgrade는 둘을 제거한다. 기존 행은 NULL로 두며 기존 캐릭터를 위한 일괄 백필이나 자동 생성은 하지 않는다.
- **API 계약과 하위 호환**: 캐릭터 묶음 응답의 음성 구성에 `voice_style_description`을 nullable 필드로 포함한다. 캐릭터 생성(`POST /api/v1/characters`)은 선택 입력으로 받고, 캐릭터 목록·상세·활성 조회(`GET /api/v1/characters`, `GET /api/v1/characters/{id}`, `GET /api/v1/characters/active`)는 항상 이 필드를 포함한다. `PATCH /api/v1/characters/{id}/personality`와 `PATCH /api/v1/characters/{id}/voice`는 이 필드를 선택 입력으로 받는다. 필드를 생략하면 저장된 값을 그대로 유지하고, 명시적 `null`은 값을 비우며, 빈 문자열·공백만 있는 값은 검증 오류로 거부한다. 성격·캐릭터 카드 PATCH에서 이 필드를 저장해도 Provider 바인딩·`voice`·`style` 값은 바뀌지 않는다. 음성 설정 PATCH는 기존 Provider 바인딩·음성 Provider 캐시 무효화 규칙을 그대로 따른다. 낙관적 잠금(`expected_version`)과 버전 증가·감사 기록은 기존 캐릭터 설정 수정 규칙을 따른다. 필드를 모르는 기존 클라이언트는 그대로 동작한다.
- **ADR-020 보존**: TTS Provider `voice.style` 자동 채우기는 계속 비활성화한다. `voice_style_description`은 Provider `style` 필드나 말하기 스타일 적용·TTS 합성 경로에 자동으로 쓰이지 않는다. Provider `style`은 사용자가 직접 입력한 값만 사용하고 기존 저장값을 지우지 않는다. 채우기 API 응답에도 `style` 필드는 다시 넣지 않는다. ADR-020의 결정은 그대로 유지되며 이 변경이 이를 대체하지 않는다.
- **오류 처리와 기존 값 보존**: 채우기 실패는 기존 오류 매핑을 유지한다. Provider 미등록 409, Gateway 슬롯 점유 409, 사용 한도 429, Provider 오류 503, 엄격한 응답 검증 실패·미완료 502다. 실패하면 UI의 작성 중인 입력과 저장된 값을 덮어쓰지 않고 오류를 표시한다. 저장 실패(검증 오류 400, 버전 충돌 409 등)도 기존 저장값을 보존한다.
- **UI와 국제화**: 캐릭터 등록(생성) 모달과 편집 모달 모두에서 캐릭터 카드로 채우기 버튼이 `tone`과 `voice_style_description`을 함께 초안에 채운다. `voice_style_description`은 여러 줄 텍스트 편집 필드로 표시하고 사용자가 자유롭게 고쳐 저장할 수 있다. Voice Pack Designer에 바로 넘길 수 있도록 클립보드 복사 컨트롤을 두고 복사 성공·실패 피드백을 표시하며, 값이 비어 있으면 복사 컨트롤을 비활성화하거나 숨긴다. 필드는 TTS Provider 선택과 무관하게 표시되고, 채우기 결과는 사용자가 저장을 눌러야 서버에 반영된다. 레이블·안내·피드백은 기존 지원 로케일(`ko`, `ja`, `zh-CN`, `zh-TW`, `en`)의 i18n 리소스로 제공하고 하드코딩하지 않는다. 키보드 탐색·접근성 이름·상태 알림을 제공한다. 레이블·안내·복사 피드백처럼 기능에 필요한 문구만 두고 중복 설명은 늘리지 않는다.
- **문서 정합화**: [FR-03](../srs/FR-03.md), [ADR-052](../adrs/ADR-052.md), [US-35](../user_story/US-35.md), [IA](../IA.md), [DATA_MODEL](../DATA_MODEL.md)를 같은 범위로 갱신하고 [FR-21](../srs/FR-21.md), [ADR-020](../adrs/ADR-020.md)을 함께 참조한다.

## Testing Decisions

- **좋은 테스트의 기준**: 외부에서 관찰 가능한 동작만 확인한다. 프롬프트 원문·사설 함수 이름·내부 상태 이름을 고정하지 않고, 채우기 API 응답, 엄격한 검증 결과, 저장·조회·수정 API 응답, 마이그레이션 전후 데이터, 화면의 필드·복사 동작·로케일 문구를 본다. 예외는 프롬프트 번들 manifest 계약과 로케일 키 정합성처럼 저장소가 이미 계약으로 관리하는 항목이다.
- **Seam 1 — 중립 채우기 파서와 `POST /api/v1/characters/card-fill` API 계약**: 기존 `tests/test_character_card_fill.py`의 가짜 router·transport·Provider 저장소·슬롯 저장소 선례를 따른다. 한 번의 호출 응답에 `tone`과 `voice_style_description`이 모두 있고, 응답에 `style`이 없으며, 메시지가 중립 컨텍스트(캐릭터·대화 이력·기억·감정/성격·도구 없음)와 영어 50~150단어·명시 음성 설명 우선·실존 인물/성우/캐릭터 이름/Designer 내부 금지 지침을 포함하는지 확인한다. 코드 펜스 JSON, 두 키만 있는 응답은 통과하고 추가 키·누락 키·비문자열·빈 값·2000자 초과·미완료·부분 성공은 502로 거부하며 기존 입력·저장값을 바꾸지 않는지 확인한다. Provider 미등록·슬롯 점유·한도 초과·Provider 오류 매핑을 회귀 확인한다. 프롬프트 번들 manifest·해시 검증은 `tests/test_prompt_manifest.py` 선례를 확장하고, 오류 메시지 로케일은 `tests/test_character_personality_i18n.py` 선례를 따른다.
- **Seam 2 — PostgreSQL 영속화·마이그레이션·`POST/GET/PATCH /api/v1/characters*` 하위 호환**: `tests/test_characters_postgres.py`·`tests/test_characters.py`·`tests/test_active_character_api.py`와 `tests/test_migrations.py` 선례를 확장한다. Alembic `0050_character_voice_style_description`의 upgrade·downgrade를 실제 PostgreSQL에서 실행해 기존 행이 NULL로 남고 다른 컬럼·바인딩이 바뀌지 않는지 확인한다. 필드 없이 생성한 캐릭터, 필드를 준 생성, 목록·상세·활성 조회의 nullable 필드, PATCH에서 필드 생략 시 기존 값 유지, 명시적 `null` 시 비움, 빈 문자열·공백만 있는 값 거부, 2000자 경계 허용과 2001자 거부, 잘못된 타입 거부, 저장 시 버전 증가·감사 기록, 성격 PATCH의 Provider 바인딩·`voice`·`style` 불변, 음성 PATCH의 기존 Provider 캐시 무효화 규칙, 기존 클라이언트 요청 호환을 확인한다.
- **Seam 3 — 프론트엔드 Character Settings 표시·초안·i18n·복사**: 기존 `apps/web/tests/character-i18n.test.ts`(Vite SSR + 로케일 카탈로그 키·플레이스홀더 정합, 하드코딩 한국어 금지), `apps/web/tests/character-draft.test.ts`(초안 병합·되돌리기), `apps/web/tests/character-speech.test.ts`, `apps/web/tests/ui-copy.test.ts`(최소 UI 문구·접근성 레이블) 선례를 확장한다. 생성·편집 모달에서 여러 줄 필드가 렌더링되고 채우기 결과가 두 초안에 들어가며 저장 전에는 서버에 반영되지 않는지, 실패 시 기존 초안이 보존되는지, 복사 성공·실패 피드백과 빈 값 비활성화, 5개 로케일 문구, 키보드 접근성을 확인한다. 클립보드 쓰기는 테스트에서 주입한 클립보드 대역으로 확인하고, 실제 브라우저 검증은 기존 `apps/web/e2e/character-switch.spec.ts`·`settings-ui.spec.ts` 흐름을 확장한다.
- **회귀 범위**: 기존 `tone`·`system_prompt` 채우기와 저장, ADR-020의 `style` 수동 입력, 캐릭터 활성화·음성 설정 계약, 대화 요청의 성격 베이스 적용이 그대로 동작해야 한다. 실제 LLM·유료 Provider 호출은 사용자 제공 자격 증명과 허용 범위에서만 수행한다.

## Out of Scope

- Kitten TTS 2 Mini 모델 자체의 수정·학습·튜닝.
- Voice Pack Designer 구현이나 API 연동, 자동 전송·가져오기.
- 음성 임베딩 생성·변환, 음성 복제(voice cloning), 참조 오디오 생성.
- 음성 팩 파일 생성·다운로드나 특정 Provider 형식으로의 변환.
- 기존 TTS 파이프라인·Provider 어댑터·합성 경로 변경.
- Provider `voice.style` 자동 채우기 재활성화와 Provider별 말하기 스타일 적용 연구([ADR-020](../adrs/ADR-020.md), #87).
- 아직 구현되지 않은 캐릭터 패키지 export/import 엔드포인트 확장.
- 기존 캐릭터의 `voice_style_description` 일괄 백필·자동 생성.
- 중립 보정 경로와 감정·성격 엔진 연동(#10, #12).

## Further Notes

- 관련 결정: [ADR-052 — 캐릭터 카드 채우기의 음성 스타일 설명(voice_style_description) 동시 생성 및 저장](../adrs/ADR-052.md), [ADR-020 — 캐릭터 카드 채우기에서 말하기 스타일 제외](../adrs/ADR-020.md).
- 관련 요구사항: [FR-03 — 성장형 인격](../srs/FR-03.md), [FR-21 — 캐릭터](../srs/FR-21.md).
- 관련 화면·데이터: [IA — 캐릭터 설정](../IA.md), [DATA_MODEL §2.2 인격 및 감정](../DATA_MODEL.md).
- 사용자 스토리: [US-35](../user_story/US-35.md).
- 이 스펙은 프로젝트 규칙에 따라 로컬 문서로 기록하며, GitHub 이슈는 만들지 않았다.
