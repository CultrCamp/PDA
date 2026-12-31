# 04: 도구 실행의 거부·timeout·취소·결과 불명을 구분한다

대상 마일스톤: v1.1.0
게시 라벨: ready-for-agent
상태: GitHub 게시 및 메타데이터·의존성 검증 완료
이슈: https://github.com/CultrCamp/PDA/issues/272
우선순위: 1순위 (제품 실행 큐의 우선순위와 별개)
근거: FR-11/16/23 · NFR-05/10 · ADR-006/016/017/021
로컬 근거 명세: 로깅·감사 보완 작업지시서. 기존 #41의 운영 계측 범위를 보완하며 기존 이슈를 수정·종료하지 않는다.

## What to build

기존 도구 wrapper를 통해 실행한 작업이 거부되거나 결과 불명일 때 어느 검증/실행 단계에서 끝났는지 확인한다.

API/worker 등 기존 최고 수준 경계에서 실행하고 로그·감사 저장소·진단/메트릭 결과로 독립 검증한다. 신규 운영 UI나 제품 기능은 필요하지 않으면 추가하지 않는다. 실제 제공자 비용·외부 발송 없이 합성 자료와 기존 Mock/격리 저장소로 검증한다.

## Acceptance criteria

- [ ] 기존 proposed/claimed/succeeded/unknown/denied 감사와 trace/correlation/request/job 연결을 보존한다.
- [ ] 검증·실행 시간을 구분하고 unknown 사유를 timeout/cancelled/adapter_error/invalid_result 등 제한된 코드로 기록한다.
- [ ] 실행 직전 인증·scope·활성 상태·정책 버전·도구 정의 재검증의 실패 사유를 감사하고 인수/결과 원문과 자유 예외를 넣지 않는다.
- [ ] claim·결과·감사 저장 실패를 구분하며 실패·재시작·감사 복구에서 동일 외부 효과가 중복 실행되지 않는다.
- [ ] 기존 MCP·native 도구가 있다면 같은 wrapper 경계로 검증한다. 없는 MCP·메일·위젯 기능을 선행 구현하거나 가짜 성공을 만들지 않는다.
- [ ] 정상·거부·timeout·취소·invalid result·중복·race·DB 감사 장애를 기존 정책/DB 테스트에서 검증하고 schema 호환·rollback을 기록한다.

## Blocked by

- #270

명세는 로컬에만 보관하며 부모 이슈를 만들지 않는다. 선행 작업은 실제 이슈 번호의 native blocking 관계로 연결했다. 감사·로깅 실패를 새 승인 대기 상태로 바꾸지 않는다.
