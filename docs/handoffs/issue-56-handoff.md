# #56 Personality 베이스 System prompt

## 범위와 대응 요구

FR-03/21, ADR-005/013. 사용자 요청에 따라 기존 캐릭터 등록·조회·대화 경로에 System prompt를 추가하고, 성격 말투/System prompt의 편집·저장을 제공한다. 배경스토리·초기 설정을 성격 말투와 별도로 입력하고 Personality 베이스로 저장한다. 기존 persona에는 값을 추정해 채우지 않는다.

사용자는 현재 없는 부분을 다른 명세/티켓에 기록하고 구현하지 말도록 지시했다. 중립 보정·감정/성격 엔진 연동은 이번에 구현하지 않았다. 사용자의 명시적 편집은 암호화 베이스와 말투에 저장되어 다음 대화부터 사용된다. #10·#12의 미구현 인수 기준 및 AGENTS/SRS/ADR/AGENT_SPEC/DATA_MODEL/IA/ROADMAP에 반영했다. 보정 모델은 기존 등록 LLM + 분리된 중립 컨텍스트를 쓰기로 승인받았다. 보정/감정 반영이 완료되었다고 가장하는 API는 추가하지 않았다.

## 구현

- CharacterCreate와 PersonalityProfile에 최대 16000자의 system_prompt를 추가했다. 등록 UI에 textarea, 상세에 줄바꿈을 보존한 조회를 제공한다. 기존 모델명·원작자·라이선스 표기는 유지한다.
- persona_traits의 기존 암호화 키와 persona ID에 결합한 envelope로 저장한다. 일반 원문을 로그/감사에 기록하지 않는다. 서버 응답은 기존 인증과 no-store 정책을 따른다.
- 대화 워커 Claim에 베이스를 고정해 기존 MainAgent/Gateway 요청에 전달한다. 사용자 설정은 표현 데이터이며 서버 권한 정책을 변경할 수 없다. 새 LLM·보정 호출은 추가하지 않았다.
- 빈 베이스는 기존 v12 등록 요청 해시 계산에서 제외해 기존 요청 키의 재시도를 보존한다. 모델 업데이트는 저장된 베이스·character/persona ID·대화를 유지한다.

## Migration / rollback

0013은 persona_traits에 nullable ciphertext/key version 열과 envelope 정합성 제약만 추가한다. 기존 원문·대화·성격을 갱신하거나 삭제하지 않는다. 미설정 값은 빈 문자열로 조회한다. 개발 서버 실행 요청에 따라 대기/실행 대화 0건을 확인한 뒤 워크트리 개발 서버를 재시작하고 개발 DB에 0013을 적용했다. 운영 배포는 수행하지 않았다.

rollback은 확장 열과 저장 데이터를 보존한 호환 빌드 복귀를 기본으로 한다. v13 schema guard를 v12 바이너리로 무조건 되돌리거나 schema_version만 삭제하지 않는다. 파괴적인 down migration은 제공하지 않는다. 암호화 키는 기존 key ring을 유지한다.

## 검증

- 전체 Python: 264 passed, 6 skipped (전용 서비스 환경 미지정).
- 별도 전용 PostgreSQL에서 캐릭터 저장/API·재시작·모델 업데이트 보존·Claim 전달 검증 통과.
- 대화 워커 유닛 테스트에서 실제 Gateway 요청이 입력된 베이스와 사용자 메시지를 포함하는지 검증했다. 테스트 더블은 유닛 테스트 내부에서만 사용했다.
- Python lint/typecheck, 웹 lint/typecheck/build 통과. 웹 단위 테스트 35 passed. 기존 큰 번들 경고 유지.
- 실제 localhost:9444의 live/ready/root 200, DB ok·worker ready와 최신 System prompt 웹 번들 제공을 확인했다. 브라우저/컴퓨터 사용 도구·실제 AI 호출은 수행하지 않았다.

## 남은 단계

사용자가 편집 UI를 확인하고 “좋아. 커밋하고 코드 리뷰 진행해.”로 승인했다. 현재 변경을 커밋한 뒤 구현 기준/명세를 독립적으로 리뷰한다. 실제 Provider/실기기/ARM64 검증은 미실행이다. 베이스 편집·저장 제공이 #10·#12의 중립 보정/감정·성격 엔진 연동 완료를 의미하지 않는다.

## 편집 UI 보완

캐릭터 상세에 성격 말투 수정·System prompt 수정·성격 설정 저장을 추가했다. PATCH /characters/{id}/personality는 expected_version, tone, system_prompt를 검증하고 같은 character/persona ID·대화를 보존한다. 저장 시 묶음/성향 버전을 증가시키며 동일 요청 재시도는 한 번만 적용한다. 버전 충돌·실행 중 대화는 409로 거부한다. 빈 prompt 저장으로 명시적 초기화도 가능하다. 중립 보정과 감정/성격 엔진의 자동 반영은 후속 티켓의 미구현 상태로 유지한다.

편집 추가 후 검증: 전용 PostgreSQL/API·워커 등 대상 테스트 16 passed, 전체 Python 264 passed·6 skipped, 웹 단위 35 passed, Python lint/typecheck 및 웹 lint/typecheck/build 통과. 실제 서버 OpenAPI에 personality PATCH와 최신 편집 폼 번들이 제공되며 ready 정상임을 HTTP로 확인했다. 브라우저 조작·실제 LLM 요청은 수행하지 않았다. 등록된 캐릭터에는 명시적인 수정 버튼을 제공하고 진입 시 활성 캐릭터의 편집 폼을 기본 표시한다.

## 최종 코드 리뷰

사용자 승인 후 `756df06`으로 구현을 커밋하고 독립적인 Standards/Spec 검토를 수행했다. Standards에서 새로고침의 편집 버전 갱신 누락 1건과 중복된 상태 채우기 판단 사항 1건을 발견해 `95ae0c3`에 반영된 수정으로 해결했다. 원격 변경을 읽고 미저장 필드만 보존하며 캐릭터 간 미저장 입력을 옮기지 않는다. 모델/성격 저장은 다른 폼의 미저장 입력을 유지한다. 후속 검토에서 미해결 지적이 없음을 확인했고 Spec 검토는 0건이었다. 상세는 docs/etc/issue-56-review.md.

웹 회귀 테스트 3건을 추가해 38 passed, lint/typecheck/build 통과. Python lint/typecheck도 통과했다. 백엔드 코드는 리뷰 수정에서 변경하지 않았으므로 기존 전체 Python 264 passed/6 skipped 및 격리 대상 검사 16 passed 증거를 유지한다. 새 브랜치를 생성하지 않았고 Git 신원 조회나 개인정보 귀속을 포함하는 생성물을 만들지 않는다. 중립 보정/감정·성격 엔진 연동 및 실제 Provider·실기기·ARM64 검증은 여전히 미구현/미검증 범위다.
