# 이슈 #96 사이드채널 알림용 메일 송신 전용 경로 — 인계

[이슈 #96](https://github.com/CultrCamp/PDA/issues/96) 작업 인계 기록입니다. 부모 #61, [ADR-021](../adrs/ADR-021.md), [메일 MCP 명세](../specs/mail-mcp-spec.md), [FR-16](../srs/FR-16.md), [FR-18](../srs/FR-18.md), [SECURITY §4](../SECURITY.md)에 대응합니다.

**상태: 구현·검증 완료.**

## 구현 범위

- `packages/mail/src/pda_mail/sidechannel.py`:
  - `SidechannelMailDispatcher`: 사이드채널 알림용 송신 전용 경로. `policy_for(owner)`가 `MailAccountService.policy_for(owner, None, MailUsage.SIDECHANNEL)` 정책을 반환하고, `deliver`는 `check_recipients`(SEND + 화이트리스트)를 통과한 경우에만 `MailService.send`를 호출합니다.
  - 사이드채널 정책의 수신·검색·읽음 처리(`SEARCH`/`FETCH`/`MARK_READ`)는 `mail_policy_operation_not_allowed`로 거부되고, 화이트리스트가 비면 발송은 `mail_allowlist_empty`로 거부됩니다.
  - 중복 발송 방지: 같은 알림에 이미 `channel="smtp"`·`status="sent"` 전달 기록이 있으면 재발송하지 않고 `sent` 결과를 반환합니다. 동일 알림의 동시 호출은 in-process 잠금으로 직렬화하고, 실패 후 재시도는 `attempt`를 1씩 증가시켜 기록합니다.
  - `SidechannelMailOutcome`: `status`(sent/failed/timeout/rejected), `error`, `message_id`, `recipient_count`. 자격 증명·메일 원문·수신자 주소를 담지 않습니다.
  - `SidechannelDeliveryRecorder`/`SidechannelDeliveryRecord` Protocol: `NotificationService.record_delivery`/`list_deliveries`와 구조적으로 호환되는 기록 seam. `channel="smtp"`, `destination_ref`는 계정 id, `error`는 안전 코드만 기록합니다.
  - 오류 매핑: 정책·모드·비활성·자격 증명 누락·메시지 오류는 `rejected`, timeout 코드는 `timeout`, 전송 실패는 `failed`, 계정 없음은 `rejected`(`mail_account_not_found`)로 기록합니다.
  - 로그: `sidechannel_mail_delivery`에 status/code/account_id/notification_id/correlation_id/recipient 수만 기록하며 주소·자격 증명·제목·본문은 남기지 않습니다.
- `packages/mail/src/pda_mail/__init__.py`: 사이드채널 공개 심볼 export.
- `apps/api/src/pda_api/server.py`: `MailService`와 `SidechannelMailDispatcher(mail_accounts, mail_service, notification_service)`를 만들어 `app.state.sidechannel_mail`에 주입하고 종료 시 정리합니다.
- `apps/api/src/pda_api/notifications.py`:
  - `NotificationTestInput`에 선택 필드 `mail_account_id`/`mail_to`를 추가하고 두 필드를 함께 보내도록 검증합니다.
  - `NotificationTestResult.mail`로 발송 결과를 반환합니다. 알림 테스트 전달 경로가 `sidechannel_mail.deliver`를 호출하고, 요청 trace id를 correlation_id로 넘기며 결과를 `notification_delivery`(channel=`smtp`)에 기록합니다.
  - 사이드채널 발송 경로가 구성되지 않은 상태에서 메일 발송을 요청하면 `mail_unavailable` 503을 반환합니다.
- `tests/test_mail_sidechannel.py`: 프로토콜 fake(`FakeSender`, `SpyMailService`)와 in-memory/PostgreSQL 저장소 기반 테스트 13건.
  - 송신 성공·전달 기록·`delivered_at` 설정·정규화된 수신자.
  - 화이트리스트 외 수신자·빈 화이트리스트·잘못된 주소 거부(라이브러리/전송 미호출).
  - 잘못된 초안(제목 헤더 주입) 거부.
  - 전송 실패·timeout 기록, 자격 증명·주소·본문 로그 비노출.
  - IMAP 전용·비활성·없는 계정 거부.
  - 사이드채널 정책(`policy_for`)의 수신·검색·읽음 처리 거부와 송신 허용.
  - 이미 발송된 알림의 재호출 idempotent 처리, 동시 호출 직렬화, 실패 후 재시도 `attempt` 증가.
  - 알림 테스트 전달 API 연결·전달 기록 조회·correlation_id 로그·정책 거부·입력 검증(422)·미구성 503.
  - PostgreSQL `PostgresMailStore`/`PostgresNotificationStore` 기반 전달 기록 영속화.
- `apps/web/src/notifications.ts`: `sendTestNotification` 입력에 `mail_account_id`/`mail_to`, 출력에 `mail`(`SidechannelMailOutcome | null`) 타입을 추가했습니다.

## 테스트

- develop 병합 후 최종 검증:
  - `uv run --locked pytest -q tests/test_mail_sidechannel.py tests/test_mail_policy.py tests/test_mail_library.py tests/test_mail_api.py tests/test_notifications_api.py tests/test_notification_service.py tests/test_push_dispatch.py tests/test_tool_policy.py --tb=short` → 147 passed.
  - `uv run --locked pytest -q --tb=short` → 1600 passed (567.68s).
  - `uv run --locked ruff check apps/api apps/worker packages tests deploy` → All checks passed.
  - `uv run --locked ruff format --check apps/api apps/worker packages tests deploy` → 383 files already formatted.
  - `uv run --locked ty check apps/api apps/worker packages tests deploy` → All checks passed.
  - `npm run lint` (apps/web) → 통과(기존 `src/CharacterSettings.tsx` 미사용 `Badge` 경고 1건).
  - `npm run build` (apps/web) → `tsc --noEmit` + `vite build` 통과.
  - `npm test` (apps/web) → 214 passed.
- 전체 테스트 실행 전 `npm.cmd ci --prefix tests`, `npm.cmd ci --prefix apps/web`, `npm.cmd ci --prefix packages/live2d-adapter`로 테스트 의존성을 설치했습니다(저장소 추적 파일 변경 없음).

## 미구현·한계

- 실제 SMTP 서버 통합 테스트는 자격 증명이 없어 실행하지 않았습니다. 프로토콜 fake와 in-memory/PostgreSQL 저장소로 검증했으며, 실제 전송 라이브러리 경로는 #93의 가짜 SMTP 서버 대역 테스트로 확인된 `AiosmtplibMailSender`를 사용합니다.
- 현재 `sidechannel_mail.deliver`를 호출하는 알림 전달 경로는 `POST /api/v1/notifications/test`뿐입니다. 코드베이스에 아직 일반 알림 생성·전달 오케스트레이션 경로가 없으므로, 프로덕션 알림 전달/fallback 연결은 #21에서 이어서 구현해야 합니다.
- 중복 발송 방지는 같은 알림의 `sent` 전달 기록 확인과 in-process 잠금까지입니다. 다중 프로세스 간 원자적 중복 차단, outbox 기반 재시도·backoff·fallback은 #21 범위입니다.
- 별도 설정 UI는 변경하지 않았습니다. 알림 테스트 전달 API의 선택 필드와 도메인 디스패처로 즉시 시험할 수 있습니다.
- 계정별 SMTP timeout 필드는 #92 모델에 없어 #93의 기본 timeout(10초)을 사용합니다.

## migration·rollback

- DB 마이그레이션은 없습니다. 기존 `mail_account`·`mail_recipient_allowlist`·`notification_delivery` 스키마를 그대로 사용합니다.
- 자동 롤백은 없으며, 되돌릴 때 이 변경을 되돌리면 저장된 메일 계정·화이트리스트·알림 데이터에는 영향이 없습니다.
