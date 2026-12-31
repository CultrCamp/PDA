# 로깅·감사 보완 작업 이슈

[작업지시서](../../etc/logging-audit-work-order.md)

대상: v1.1.0 / ready-for-agent. 작업 이슈 9건 게시 후 본문 인수 기준·마일스톤·라벨·OPEN 상태·native blocking·부모 미지정을 재조회해 검증했다. 명세는 로컬에만 보관하고 명세/부모 이슈는 생성하지 않았다. 기존 이슈는 수정·종료하지 않았다.

| 번호 | 우선순위 | 작업 | 직접 선행 |
| --- | --- | --- | --- |
| 01 | 최우선 | [사용자 선택 LLM 원문 로그를 유지하고 일반 운영 로그를 보호한다](01-privacy.md) | 없음 |
| 02 | 1순위 | [API·워커 요청을 안전한 구조화 로그와 실행 ID로 연결한다](02-request-context.md) | 01 |
| 03 | 1순위 | [LLM 슬롯의 점유·취소·종료 불명·해제 이력을 추적한다](03-gateway.md) | 02 |
| 04 | 1순위 | [도구 실행의 거부·timeout·취소·결과 불명을 구분한다](04-tool-outcome.md) | 02 |
| 05 | 1순위 | [인증·Provider·캐릭터·설정 변경의 감사 정합성을 보완한다](05-configuration-audit.md) | 02 |
| 06 | 1순위 | [임시 모드와 TTL·삭제 전파의 처리 결과를 관측한다](06-retention.md) | 02 |
| 07 | 2순위 | [음성 합성·첫 재생·중단·폴백을 발화 단위로 계측한다](07-speech.md) | 02 |
| 08 | 2순위 | [검색·색인과 기억·감정·성격 갱신의 결과를 추적한다](08-retrieval-state.md) | 02 |
| 09 | 2순위 | [알림의 억제·중복·전달·확인을 실행 이력으로 연결한다](09-notification.md) | 02 |

기존 #41은 비용·운영 UI·OTel/Grafana 등 포괄 작업을 유지한다. 원격 완료 이슈와 현재 워크트리의 기능 보유 여부를 혼동하지 않는다. 미구현 기능은 로깅을 이유로 선행 구현하지 않는다. 사용자가 LLM 대화 로그를 켜면 사용자 요청 전문과 필터되지 않은 LLM 응답 전문을 저장한다. 기본 OFF·임시 대화 비영속 규칙을 유지한다.

검토할 테스트 경계: 기존 인증 API/TestClient와 대화 워커 → 구조화 로그·감사 DB·diagnostics/metrics·사용량 장부. 저장소/프로세스 일관성은 기존 PostgreSQL/슬롯 프로세스 테스트, 실제 재생 시간은 기존 클라이언트 오디오 클록 테스트로 보완한다.

## 게시 결과

| 로컬 번호 | GitHub 작업 이슈 | native 선행 |
| --- | --- | --- |
| 01 | [#269 사용자 선택 LLM 원문 로그를 유지하고 일반 운영 로그를 보호한다](https://github.com/CultrCamp/PDA/issues/269) | 없음 |
| 02 | [#270 API·워커 요청을 안전한 구조화 로그와 실행 ID로 연결한다](https://github.com/CultrCamp/PDA/issues/270) | #269 |
| 03 | [#271 LLM 슬롯의 점유·취소·종료 불명·해제 이력을 추적한다](https://github.com/CultrCamp/PDA/issues/271) | #270 |
| 04 | [#272 도구 실행의 거부·timeout·취소·결과 불명을 구분한다](https://github.com/CultrCamp/PDA/issues/272) | #270 |
| 05 | [#273 인증·Provider·캐릭터·설정 변경의 감사 정합성을 보완한다](https://github.com/CultrCamp/PDA/issues/273) | #270 |
| 06 | [#274 임시 모드와 TTL·삭제 전파의 처리 결과를 관측한다](https://github.com/CultrCamp/PDA/issues/274) | #270 |
| 07 | [#275 음성 합성·첫 재생·중단·폴백을 발화 단위로 계측한다](https://github.com/CultrCamp/PDA/issues/275) | #270 |
| 08 | [#276 검색·색인과 기억·감정·성격 갱신의 결과를 추적한다](https://github.com/CultrCamp/PDA/issues/276) | #270 |
| 09 | [#277 알림의 억제·중복·전달·확인을 실행 이력으로 연결한다](https://github.com/CultrCamp/PDA/issues/277) | #270 |

모든 인수 기준은 미완료 상태다. 이슈 등록·문서 검증은 런타임 기능 구현 완료를 뜻하지 않는다.
