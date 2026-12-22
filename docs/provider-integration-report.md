# Provider 병합 후 통합 확인 보고서

## 결정과 범위

동시에 개발 중인 Personality 및 migration 불일치는 이 Provider PR에서 수정하지 않는다. 사용자 지시에 따라 머지 후 통합 브랜치에서 정합성을 맞춘다. 기존 staged/working 변경과 실제 DB의 데이터·스키마 버전을 보존한다. Provider 수정 커밋은 686ea30, 25ce84b이며, 기존 브라우저 테스트 변경은 7ffe829이다.

## 관측한 불일치

| 항목 | 재현 및 증거 | 영향 |
| --- | --- | --- |
| Personality System prompt | `tests/test_chat_worker.py::test_worker_passes_the_personality_base_to_the_gateway`에서 Gateway 요청에 Claim의 System prompt가 포함된다는 검증 실패. staged 테스트·MainAgent·Claim에는 Personality 베이스 변경이 있으나 working tree의 ChatWorker 호출은 그 전달 변경과 맞지 않았다. | 해당 working tree 조합에서는 저장한 Personality 베이스의 대화 전달을 보장할 수 없다. 실행 중인 별도 서버의 동작을 이 결과만으로 단정하지 않는다. |
| migration 목록 | `tests/test_migrations.py::test_discover_migrations_orders_repository_sql_files`가 1~13을 기대하지만 working tree의 SQL 파일은 1~12였다. `0013_personality_base_prompt.sql`은 index에 추가되어 있으나 working tree에는 없었다. 실제 개발 DB의 적용 버전은 1~13으로 확인됐다. | 이 조합으로 실제 서버를 재시작하면 DB와 migration manifest의 버전 불일치로 기동이 차단될 수 있다. 버전 검사 우회나 DB downgrade로 해결하지 않는다. |

검증 당시 전체 Python 결과: **269 passed, 6 skipped, 2 failed**. 위 두 실패는 Provider 수정 파일 외부의 동시 개발 상태에서 관측했다. 새 checkout에서 같은 결과가 난다고 주장하지 않는다.

재현 명령:

```powershell
uv run --locked pytest tests/test_chat_worker.py::test_worker_passes_the_personality_base_to_the_gateway tests/test_migrations.py::test_discover_migrations_orders_repository_sql_files -q
```

## Provider 변경 검증

- 관련 Python 회귀 31개 통과: 부분 PATCH 보존, strict legacy reader 호환, config repair의 보존·멱등성·실패 rollback, 기존 Gateway 단일 슬롯과 음성 선택 경로.
- 실제 PostgreSQL의 세션 전용 임시 테이블에서 생성·설정 이동·부분 수정·probe·모델 변경·실패 rollback 검증 통과. 연결 종료 시 임시 테이블을 정리했으며 공유 영구 테이블에는 쓰지 않았다.
- Python lint/type 검사 통과. Provider UI는 별도 단계에서 웹 lint/type/build 및 사용자 검증 승인을 받았다.
- Standards/Spec 재리뷰에서 신규 조치 사항 없음.
- 수정 커밋을 실행 중인 9445 프로세스에 재기동으로 반영하지 않았다. 실제 AI 호출, 전용 PostgreSQL 전체 migration fixture, ARM64 실기기 검증은 이번 확인 범위에 포함되지 않는다.

## 저장 형식과 복귀 경계

수동 capability 설정은 기존 `capability_models` JSON envelope의 확장 키로 저장하고 strict v1 probe에서는 제외한다. 중간 버전이 probe에 넣은 설정은 서버 시작 시 행 잠금·트랜잭션 안에서 값을 보존해 이동한다. DB schema migration이나 down migration은 추가하지 않는다. 구버전 reader는 probe와 모델 목록을 읽을 수 있지만 수동 override 기능 자체를 구현하지 않는다. 구버전 writer를 병행 운용하며 설정을 수정하는 경우까지 호환된다고 주장하지 않는다. 실제 적용과 복귀 시 writer 버전을 통일하고 수동 설정 보존을 확인한다.

## 머지 후 통합 작업

- [ ] 통합 브랜치에서 Personality의 Claim → ChatWorker → MainAgent → Gateway 전달 계약을 하나의 버전으로 맞춘다.
- [ ] 적용 DB 버전과 동일한 migration 파일·schema guard·관련 테스트 기대값을 확정한다. 기존 v13 데이터와 암호화 키는 보존한다.
- [ ] 전용 테스트 서비스에서 전체 unit/integration·migration·설정 이전/재시작 검증을 수행한다.
- [ ] 기존 owner·세션·Provider·키·대화·캐릭터와 단일 슬롯을 유지한 채 실제 검증 서버를 재시작한다.
- [ ] 준비 상태·로그인·Personality 전달·capability 설정 유지·동시 1요청을 검증하고, 실제 AI 호출은 사용자가 제공한 테스트 자격 증명·비용 범위에서만 수행한다.

이 목록은 후속 통합 작업이며 이번 Provider PR의 완료된 검증으로 체크하지 않는다.

## develop 충돌 해소 시 추가 확인

최신 develop의 TypeCast 기능과 Provider registry·capability 부분 수정을 함께 보존했다. TypeCast TTS를 registry에 연결하고 기존 캐릭터별 음성 선택을 유지했다. Provider Type 선택란은 하나로 합쳤으며 develop에 존재하는 TypeCast 옵션도 보존했다.

양쪽 브랜치에 각각 `0011_character_bundles.sql`, `0011_provider_adapter_typecast.sql`이 있어 번호 11이 중복된다. 실제 DB의 적용 이력과 대조하지 않고 번호나 이력을 바꾸지 않았다. migration discovery/기동 및 migration 목록 검사는 이 중복이 통합될 때까지 실패할 수 있다. 이 항목도 사용자 결정에 따라 머지 후 통합 범위로 남긴다. 이번 충돌 해소에서 실제 DB를 변경하거나 검증 서버를 재시작하지 않는다.

충돌 해소 후 검증: Python lint/type 통과, 웹 lint/type/단위 테스트/build 통과. 전체 Python은 **340 passed, 7 skipped, 1 failed**이며 실패는 위 번호 11 중복을 감지한 migration 목록 검사다. TypeCast·Provider·캐릭터 음성 및 단일 슬롯 회귀는 통과했다.
