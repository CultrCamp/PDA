# #3 도구 정책 연동 기록

이 문서는 Phase 1 인증과 도구 정책을 연결한 과거 구현 기록이다. FR-01/12/16/26/27, ADR-002/006/010과 관련된다. 기준 커밋은 `029c9a6`이다. 현재 운영 계약은 [ADR-017](ADR.md#adr-017-사용자-책임즉시-사용활성비활성-제어-fr-0102061116-nfr-05)과 [SRS FR-16](SRS.md#fr-16--업무-권한)을 따른다.

## 현재 운영 계약

등록·설정·활성화한 항목은 즉시 사용·테스트한다. 사용자 직접 실행, 스케줄러와 시스템·모델의 능동 작업에 별도 운영 확인 단계를 두지 않는다. 인증, 인수·리소스 범위·활성 상태 검증, 상위 DENY, 감사와 중복 실행 방지는 유지한다. disabled 모드가 상위 DENY나 도구 범위를 해제하지 않는다.

서버 변경·메일 변경(발송/삭제/이동/read-state 변경 포함)·결제/구매·임의 셸·Docker 소켓은 상위 DENY다. 외부 도구의 자기 선언이 권한을 부여하지 않는다. 실제 connector·adapter의 미지원 기능에 성공을 반환하지 않는다.

## 기존 구현과 이행 한계

`install_auth`는 도구 API와 registry를 설치하고, `configured_app`은 PostgreSQL `PostgresToolStore`를 연결한다. 실제 effect dispatch는 `ToolService.execute`를 지난다. HTTPS/Origin/CSRF(enforce mutation)/rate limit/감사를 적용하며 role/source/session/owner는 서버 인증 결과로 만든다.

기존 코드·DB·API에는 이전 운영 확인 상태와 서명 토큰을 요구하는 경로가 남아 있다. 해당 경로는 현행 요구사항이 아니며 이 문서 변경으로 제거되지 않는다. 코드와 정상·비상 schema의 호환 이행, 기존 실행 상태와 idempotency 보존, 회귀 검증이 필요하다. 기존 테이블 삭제나 schema_version 조작으로 상태를 초기화하지 않는다.

## 당시 검증 결과

정책·시간차 테스트 **39 passed**, 전체 네이티브 suite **109 passed**, 인증 E2E **2 passed**를 기록했다. 실제 외부 서비스는 사용하지 않았다. 인증 대기·DB claim 중 상태가 바뀌는 시간차를 재현하고 실행 직전 재검증으로 수정했다. Standards 1건(P1), Spec 1건(P2)을 수정했으며 당시 미해결 지적은 0건이었다.

이 결과는 과거 구현에 대한 증거이며 현행 운영 계약의 런타임 적용 완료를 뜻하지 않는다. 실제 장치·ARM64·ingress·MCP와 외부 connector 검증은 미실행이다.

## Migration / rollback

이번 변경은 문서만 수정하며 DB·프로세스·설정은 변경하지 않는다. 문서 diff를 되돌려 롤백할 수 있다. 런타임 이행 시 기존 호출·감사·소유권·중복 실행 방지 상태를 보존한다.
