# 09: 알림의 억제·중복·전달·확인을 실행 이력으로 연결한다

대상 마일스톤: v1.1.0
게시 라벨: ready-for-agent
상태: GitHub 게시 및 메타데이터·의존성 검증 완료
이슈: https://github.com/CultrCamp/PDA/issues/277
우선순위: 2순위 (제품 실행 큐의 우선순위와 별개)
근거: FR-18/23 · NFR-09/10 · ADR-004/006/017/021
로컬 근거 명세: 로깅·감사 보완 작업지시서. 기존 #41의 운영 계측 범위를 보완하며 기존 이슈를 수정·종료하지 않는다.

## What to build

알림이 오지 않거나 반복될 때 방해 금지·중복·채널 선택·전달 실패·읽음/ACK 결과를 구분한다.

API/worker 등 기존 최고 수준 경계에서 실행하고 로그·감사 저장소·진단/메트릭 결과로 독립 검증한다. 신규 운영 UI나 제품 기능은 필요하지 않으면 추가하지 않는다. 실제 제공자 비용·외부 발송 없이 합성 자료와 기존 Mock/격리 저장소로 검증한다.

## Acceptance criteria

- [ ] 기존 전달 ledger와 읽음/ACK·Push 구독 상태를 재사용하고 create/dedup/quiet suppression/channel decision/delivery/read/ack/deactivation을 연결한다.
- [ ] 정책 버전·severity·channel·attempt·결과·사유/오류 코드를 남기고 실제 주소·endpoint·payload·summary·device label을 로그에 넣지 않는다.
- [ ] 재시도·재알림·fallback을 신규 알림과 구분하고 동일 요청/전달 결과의 중복 집계·중복 발송을 방지한다.
- [ ] 현재 브랜치에 구현된 채널만 계측하며 없는 SMTP/메일/감시/능동 판단 기능을 만들지 않는다. 독립 시스템 알림과 AI 도구 권한을 혼동하지 않는다.
- [ ] 감사·집계 장애가 기존 전달 상태나 ACK 의미를 바꾸지 않으며 통신 실패를 delivered로 기록하지 않는다.
- [ ] 기존 알림 정책/API/Push Mock·격리 DB 경계에서 억제·중복·timeout·영구 실패·ACK·retry를 검증하고 추적 연결·보존·migration/rollback을 기록한다.

## Blocked by

- #270

명세는 로컬에만 보관하며 부모 이슈를 만들지 않는다. 선행 작업은 실제 이슈 번호의 native blocking 관계로 연결했다. 감사·로깅 실패를 새 승인 대기 상태로 바꾸지 않는다.
