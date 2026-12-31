# #11 캐릭터 묶음 — 검증 기록

FR-03/13/21, NFR-12, ADR-013. 사용자는 #11을 최신 요구사항으로 승인하고 문서 정합화 및 구현을 허용했다.

## 호환 확장과 명시적 매핑

0011은 기존 persona/conversation/message를 그대로 보존하고 nullable conversation.character_id와 character_bundle을 추가한다. 기존 persona_singleton 제한만 제거하고 활성 conversation/job/Gateway 단일 슬롯 제한은 유지한다. Live2D·성격·음성은 하나의 aggregate에 속하며 persona는 다른 character에 재사용할 수 없다. Provider는 owner 범위의 외래키 참조이며 비밀은 복제하지 않는다.

기존 데이터가 있으면 UI에서 기존 persona ID와 기존 tone을 명시해 매핑한다. 실행 중/대기 작업이 있거나 기존 tone이 다르면 409로 거부한다. 매핑 전 기존 대화는 그대로 이용할 수 있으며 캐릭터 활성 조회는 409 character_mapping_required다. 등록된 다른 캐릭터는 실행하지 않는다. 새 저장소에서는 첫 등록이 유일한 활성 대화를 생성한다.

## Migration / rollback

운영 migration은 실행하지 않는다. 배포 시 백업과 writer 정지 후 0011을 적용한다. 기존 데이터의 매핑 대상은 등록 요청에서 사용자가 지정한다. 모델 업데이트는 expected_version으로 경합을 거부하며 대기/실행 중 대화는 변경하지 않는다. ID/persona/대화는 유지하고 묶음 버전만 증가한다.

rollback 기본은 확장 스키마와 데이터를 보존한 채 기능을 비활성화하는 것이다. 이전 바이너리는 schema guard가 v11을 거부하므로 무조건 재배포하지 않는다. v10 복귀가 꼭 필요하면 모든 writer를 정지하고 신규 캐릭터 데이터를 별도 보존한 뒤 매핑·대화·persona 목록을 대조한다. 복수 persona가 생긴 DB에는 persona_singleton을 재생성할 수 없으므로 자동 down migration을 제공하지 않는다. 백업 복원 전 신규 대화 손실 가능성을 확인하고 필요한 데이터를 보존한다. schema_version만 삭제하는 rollback은 금지한다.

## 검증

테스트 명령·결과 및 미검증 항목은 구현 검증 후 아래에 기록한다. 실제 Provider·운영 DB·실기기·ARM64는 이번 검증 범위에 포함하지 않는다. UI 검증은 화면 증거와 테스트 결과로 기록한다.

### 자동 검증 결과

- `.venv/Scripts/python.exe -m pytest -q`: 265 passed (53.29s). 전용 임시 PostgreSQL/Redis의 synthetic 데이터와 Mock Provider 사용; 운영 서비스 접근 없음.
- `pytest tests/test_characters.py tests/test_characters_postgres.py -q`: 4 passed. 공유 Provider source 참조, 비밀 입력 거부, owner/성격/DB FK, 미매핑/명시적 매핑, 기존 대화 보존, 재시작 및 버전/처리중 충돌 포함.
- `ty check apps/api apps/worker packages tests deploy`, `ruff check ...`: 통과.
- `ruff format --check ...`: 변경 파일은 통과. 기존 미변경 5개 파일(openai_speech.py, local_chat_preview.py, test_realtime_and_history.py, test_voice_api.py, test_voice_provider_registry.py)의 포맷 차이는 보존했다.
- 웹 `npm test`: 35 passed; adapter `npm test`: 13 passed. 양쪽 typecheck/lint 통과.
- 웹 `npm run build`: 통과 (기존 500 kB 번들 경고 유지).
- `PDA_PLAYWRIGHT_CHANNEL=msedge npm run test:e2e:avatar`: 3 passed (10.2s). synthetic HTTP fixture + 허용된 기존 모델 렌더. 등록·재접속 ID/버전 일치와 모바일 렌더 검증. 실제 Provider 호출 없음. 미사용 API/WS에 대한 preview proxy ECONNREFUSED 로그가 있으나 테스트는 통과했다.

### 남은 검증

사용자가 모델명·원작자·라이선스를 같은 선택 항목에 표시한 결과를 확인하고 “좋아 넘어가”로 UI 검증을 승인했다. implement 스킬에 따른 첫 커밋 후 code-review의 Standards/Spec 병렬 검토와 수정 커밋, 최종 이슈 체크박스 갱신/완료 처리를 진행한다. 컴퓨터 사용 도구는 호출하지 않는다. 실제 Provider·실기기·ARM64·실 운영 migration은 미실행이다. 이번 이슈는 Phase 2/3 전체 exit를 충족했다고 주장하지 않는다.

### 사용자 후속 지시 — 실제 워크트리 서버 (2026-12-21)

브라우저의 테스트 로그인/안내/모드 필드와 reloader marker를 통한 fixture 서버 자동 전환을 제거했다. 실제 런타임은 unit fixture를 불러오지 않는다. 이 제한과 실제 서버 실행 명령을 AGENTS.md에 기록했다.

사용자가 워크트리 서버 실행을 지시하여 기존 개발용 .env의 pda_test DB·기존 키 참조·인증 enforce 설정으로 `python -m pda_api.server`를 실행했다. 개발 DB에 호환 확장 0011을 적용했고, https://localhost:9444 에서 live/ready/root/auth status 200을 확인했다. Redis와 PostgreSQL 정상, worker ready다. 기존 데이터의 캐릭터 매핑이나 AI 메시지 요청은 수행하지 않았다. 이전의 'migration 미실행'은 synthetic 자동 검증 단계의 기록이며, 이번 후속 실행은 사용자의 개발 서버 기동 지시에 따른 것이다. 운영 환경 배포는 수행하지 않았다.

새 런타임 회귀 테스트는 marker가 있어도 fixture 서버를 읽지 않는지, 대화 응답에 테스트 모드 필드가 없는지 검증한다. 관련 15개 테스트 및 웹 typecheck/lint/build, Python lint/typecheck 통과. 브라우저 소스·생성된 JS에서 제거 대상 문자열이 없음을 확인했다. UI 검증은 현재 실행 중인 실제 서버에서 이어간다.

### UI 최종 수정과 승인

등록·모델 업데이트의 드롭다운 항목 자체에 모델명 · 원작자 · 라이선스를 함께 표시하고, 별도 중복 설명 행을 제거했다. 상세 정보에도 같은 표기를 사용한다. 웹 lint/typecheck/build 통과. 변경 결과를 기록하고 커밋과 코드 리뷰로 진행한다. 후속 전체 Python 검사: 261 passed, 6 skipped (전용 PG/Redis 환경 미지정). 웹 단위 테스트 35 passed.

### 코드 리뷰 후 보완

검토 기록: docs/etc/issue-11-review.md. Standards 4건·Spec 2건을 수정하고 각 검토자에게 후속 확인을 받았다. 캐릭터별 유효 음성·Provider 선택 캐시, 등록 재시도 중복 방지, 설정 변경의 트랜잭션 감사, 공통 묶음 변환을 보완했다. 화면 구성은 승인된 상태를 유지한다.

0011은 이미 개발 DB에 적용되었으므로 변경하지 않았다. 0012는 owner별 등록 요청 키/내용 해시/캐릭터 참조만 추가한다. 기존 캐릭터·대화에는 요청 이력을 추측하여 채우지 않는다. 순서대로 0011→0012를 적용한다. v12부터 schema guard는 1~12를 요구하므로 이전 바이너리를 그대로 재배포하지 않는다. rollback 시 확장 테이블과 기존 데이터를 보존하고 호환 빌드로 복귀하는 원칙은 같다. 자동 down migration이나 schema_version 삭제는 제공하지 않는다.

수정 후 개별 검증: 캐릭터 저장/API·마이그레이션·음성 registry 16 passed (전용 임시 PostgreSQL 사용, 외부 AI 호출 없음). 웹 단위 테스트 35 passed, lint/typecheck/build 통과. 음성 합성 테스트의 HTTP 더블은 유닛 테스트 안에서만 사용했다. 브라우저 기반 검사를 다시 실행하지 않았다.

### 최종 검증과 적용

- 전체 Python 회귀: 262 passed, 6 skipped (외부 테스트 서비스 환경 미지정). 추가로 전용 임시 PostgreSQL에서 캐릭터/API/음성 registry/마이그레이션 16 passed.
- Python lint/typecheck 및 수정 파일 format 검사 통과. 웹 단위 테스트 35 passed, lint/typecheck/build 통과. 기존 번들 크기 경고는 유지한다.
- 두 검토자의 후속 코드 확인에서 미해결 차단 문제 없음. Standards 4건·Spec 2건 모두 수정.
- 진행 중/대기 대화 0건을 확인한 뒤 워크트리 개발 서버만 재시작했다. 개발 DB에 0012를 순방향 적용하고 localhost:9444의 live/ready/root 200, database ok·worker ready 및 최신 웹 번들 제공을 확인했다. 실제 AI 테스트·브라우저 조작은 하지 않았다.
- 사용자 UI 승인 완료. 원격 운영 배포·실기기/ARM64·실제 Provider 합성 검증은 미실행이며 이번 완료 범위를 넘어선다. 다음 작업은 별도 이슈의 전환/복제/패키지 또는 감정 엔진이며 자동으로 착수하지 않는다.
