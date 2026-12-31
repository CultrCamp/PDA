# 이슈 #20 Web Push와 인박스에서 등급별 알림을 확인한다 — 중간 인계

[Web Push와 인박스에서 등급별 알림을 확인한다](https://github.com/CultrCamp/PDA/issues/20) 작업의 중간 인계 기록입니다. Phase 4의 FR-09/13/18, NFR-02/04/09, ADR-004/007, DATA_MODEL §2.6·§4, SECURITY §6, IA §1·2·4–6, ROADMAP Phase 4에 대응합니다.

**상태: 도메인 계층까지만 구현·검증 완료. API·Persistence·Web·E2E는 미구현.**

## 구현 범위 (완료)

새 도메인 패키지 `packages/notifications` (`pda_notifications`) — 외부 의존성 추가 없음(`cryptography`는 기존 의존성).

- `packages/notifications/pyproject.toml`
  - 워크스페이스 멤버로 등록. 루트 `pyproject.toml`의 `dependencies`, `[tool.uv.sources]`, `[tool.uv.workspace].members`, pytest `pythonpath`, ruff `src`, ty `root`에 `pda-notifications` 추가. `uv.lock` 갱신됨.
- `packages/notifications/src/pda_notifications/policy.py`
  - 등급별 라우팅 매트릭스(FR-18): CRITICAL=inbox+push·`require_ack=True`·재통지(기본 300초), HIGH=inbox+push, NORMAL=inbox+push, LOW=inbox, SILENT=inbox만(`push_silent=True`).
  - `QuietHours`(자정 wrap-around 지원, 기본 22:00–07:00), `NotificationPolicy`(`quiet_exempt` 기본 `{CRITICAL, HIGH}`, `push_opt_in`, `renotify_seconds`, `renotify_limit`), `decide_routing()`.
  - 라우팅 결정은 계획이며 전달 성공이 아님(`generic_payload=True` 고정).
- `packages/notifications/src/pda_notifications/webpush.py`
  - RFC 8291 `aes128gcm` 암호화(ECDH P-256 + HKDF-SHA256 + AESGCM, 단일 레코드, 0x02 구분자, 86옥텟 헤더).
  - RFC 8292 VAPID ES256 JWT: `Authorization: vapid t=<jwt>, k=<pub>`, `aud`=endpoint origin(scheme+host[:port]), `exp` 최대 24시간(초과 시 ValueError), `sub`는 `mailto:` 또는 `https:`만 허용, `TTL` 헤더.
  - `generate_vapid_keys()`, `VapidKeys.from_private_bytes()`, `build_vapid_headers()`, `encrypt_payload()`, 테스트용 `decrypt_payload_for_test()`.
- `packages/notifications/src/pda_notifications/model.py`
  - `Severity`(CRITICAL/HIGH/NORMAL/LOW/SILENT), `NotificationCreate`(severity/type/source_ref/summary/dedup_key/deep_link), `Notification`(status: unread/read/acked, read_at, ack_at, delivered_at, renotify_count), `DeliveryRecord`, `PushSubscriptionInput`(device_id, endpoint HTTPS 검증, p256dh, auth), `PushSubscription`, `NotificationPage`.
  - `validate_deep_link()`: same-origin 절대경로만 허용. `//`, `javascript:`, 백슬래시, 제어문자, scheme/netloc 포함 값 거부.
- `packages/notifications/src/pda_notifications/store.py`
  - `NotificationStore` Protocol + `InMemoryNotificationStore`(소유자 격리, dedup, read/ack 멱등, 구독 upsert·회전 — 같은 device_id의 이전 구독을 새 endpoint로 교체, 영구/일시 실패 갱신).
  - `NotificationMissing` 예외.
- `packages/notifications/src/pda_notifications/service.py`
  - `NotificationService`: dedup 생성, 목록 필터(status/severity), `mark_read`, `ack`(ack는 read 포함), `due_renotifications`(미확인 CRITICAL만, `renotify_limit` 상한), `record_delivery`(status가 `sent`일 때만 `sent_at`/`delivered_at` 설정), `list_deliveries`.
  - `record_subscription_failure`: 404/410만 `active=False`(영구 실패), 503 등 일시 실패는 유지. `record_subscription_success`.
  - `build_push_payload()`: `notification_id`, `severity`, `deep_link`, `created_at`만 포함. **요약 텍스트·title 미포함(generic payload, ADR-007)**.
  - `endpoint_hash()`(sha256), `PERMANENT_PUSH_STATUSES = {404, 410}`.
- `packages/notifications/src/pda_notifications/push.py`
  - `PushDispatcher`: `httpx2.AsyncClient`(주입 가능한 transport, timeout), VAPID 서명 + `aes128gcm` 암호화 POST, 활성 구독 없거나 라우팅이 push 불허면 전송 안 함.
  - 상태 매핑: 2xx→`sent`, 410→`rejected`+`gone`(비활성화), 404→`rejected`+`not_found`(비활성화), 그 외 HTTP→`failed`, timeout→`timeout`, 네트워크 오류→`failed`. **timeout/실패는 `sent`/`delivered_at`로 기록하지 않음.**
  - `build_subscription_keys()`: base64url p256dh(65옥텟 0x04)/auth(16옥텟) 검증.

## 테스트 (모두 통과)

- `tests/test_notification_policy.py` (6): 등급 매트릭스, 방해금지 기본 예외(CRITICAL/HIGH), 자정 wrap, 사용자 등급 예외, 결정은 전달 영수증 아님, 잘못된 예외 등급 거부.
- `tests/test_web_push_crypto.py` (7): VAPID 키 왕복, ES256 JWT 클레임·서명 검증, `aud`=origin만, `exp` 24시간 상한, `sub` 검증, 암호화 왕복, 잘못된 수신자 키 거부.
- `tests/test_web_push_rfc8291_vector.py` (1): **RFC 8291 Appendix A 공식 테스트 벡터와 바이트 단위 일치**.
- `tests/test_notification_service.py` (10): dedup, read/ack 멱등·소유자 격리, CRITICAL 재통지 스케줄·ack 시 중단, timeout/실패 비성공 처리, 410 영구 비활성화 vs 503 유지, 구독 회전, deep-link allowlist, generic payload 요약 미포함, severity 검증.
- `tests/test_push_dispatch.py` (5): VAPID+암호화 전송·성공 기록, 410 비활성화, timeout 비성공, 활성 구독 없음, subscription key 검증.

마지막 실행 명령과 결과: `uv run --locked pytest tests/test_push_dispatch.py -q` → `5 passed` (누적 29 passed).

## 설계 결정 메모

- **의존성 최소화**: `pywebpush`/`py-vapid`를 추가하지 않고 `cryptography`로 RFC 8291/8292를 직접 구현하고 공식 벡터로 검증함.
- **generic payload**: Push 본문에는 알림 ID·등급·deep link만. 요약·제목 등 민감 내용은 인증 fetch(`GET /api/v1/notifications`)로만 조회(ADR-007, DATA_MODEL §2.6).
- **전달 성공 판정**: push 서비스가 2xx를 반환한 경우에만 `sent`. timeout·네트워크 오류·비2xx는 성공으로 처리하지 않음(수용 기준 3, DEPLOYMENT 실패 모드 표).
- **방해금지**: CRITICAL/HIGH는 기본 예외. NORMAL/LOW/SILENT는 방해금지 중 push 억제(인박스는 유지). 사용자가 `quiet_exempt`로 등급별 예외 추가 가능.
- **구독 회전**: 같은 `device_id`의 기존 구독을 새 endpoint/키로 교체(활성화, 실패 카운트 초기화). endpoint 해시로 중복 방지.
- **인박스 대체**: push 불가/거부/미지원/오프라인에서도 `inbox` 채널은 항상 포함.

## 미구현 및 다음 단계

1. **Persistence**
   - `migrations/0018_notifications.sql`: `push_subscription`(owner_id, device_id, endpoint_cipher, key_cipher, active, last_error, failure_count, rotation, created_at/updated_at, endpoint_hash unique per owner), `notification`(owner_id, severity, type, source_ref, redacted_summary, dedup_key unique per owner, deep_link, status, created_at, read_at, ack_at, delivered_at, renotify_count), `notification_delivery`(notification_id, channel, destination_ref, attempt, status, provider_id, sent_at, retry_at, error_redacted). 알림 설정은 기존 `settings` 테이블(scope=`notification`, key=`policy`) 또는 전용 테이블.
   - `packages/persistence/src/pda_persistence/notifications.py`: Postgres `NotificationStore`(endpoint/p256dh/auth 암호화는 `ChatCipher` 패턴 재사용), `outbox`에 `notification.created/read/ack` 기록.
   - **주의**: 마이그레이션 번호를 18로 추가하면 `packages/persistence/src/pda_persistence/resources.py:69`의 `range(1, 18)`와 `tests/test_emotion_postgres.py:24`, `tests/test_memory_postgres.py:27,253`, `tests/test_retention_postgres.py:27`, `tests/test_knowledge_postgres.py:130`의 `list(range(1, 18))`, `tests/test_migrations.py`의 목록을 18까지 갱신해야 함.
2. **API** (`apps/api/src/pda_api/notifications.py`, `create_app`에서 `install_notifications(app, owner)` 호출, `server.py`/`env_config.py` 배선)
   - `GET /api/v1/notifications`(cursor/status/severity 필터), `POST /api/v1/notifications/{id}/read`, `POST /api/v1/notifications/{id}/ack`.
   - `GET/PUT /api/v1/settings/notifications`(quiet hours, `quiet_exempt`, `renotify_seconds/limit`, `push_opt_in`, expected_version).
   - `GET /api/v1/push/vapid`(공개키만), `POST /api/v1/push/subscriptions`, `DELETE /api/v1/push/subscriptions/{id}`, `POST /api/v1/push/subscriptions/rotate`, `POST /api/v1/notifications/test`(ADR-017 즉시 테스트).
   - WS/SSE `notification.created/read/ack` 이벤트: `SpeechEventHub`처럼 in-process hub로 전달 힌트 발행(durable 인박스가 진실 원천, 재연결 시 REST catch-up). `main.py`의 WS/SSE 루프에 연결.
   - `server.py`: Postgres store, VAPID 키(env 또는 키 파일), `PushDispatcher` 주입. `env_config.py`에 `PDA_VAPID_*` 설정 추가, DEPLOYMENT.md 반영.
3. **Web** (`apps/web/src/`)
   - `notifications.ts`: API 헬퍼, `Notification`/정책 타입, Push 구독(서비스워커 `pushManager.subscribe`), 권한 상태 판별(허용/거부/미지원), 오프라인·인박스 대체 안내.
   - `InboxView.tsx`: 등급·읽음·확인·필터, 상세 deep link, 전달 이력 표시. `navigation.ts`에 `/app/inbox`·`/app/inbox/notifications/:id` 라우트, `App.tsx` nav에 "인박스" 추가.
   - `sw-plugin.ts`: `push` 핸들러(generic payload로 `showNotification`), `notificationclick` 핸들러(allowlisted same-origin deep link만 열고 `openWindow`), 알림 거부 시 인박스 안내. `apps/web/tests/realtime-and-pwa.test.ts` 스타일 단위 테스트 추가.
   - `PwaStatusPanel.tsx`: 현재 권한 상태 표시를 구독 상태·오프라인·인박스 대체까지 확장.
4. **테스트/검증**
   - API 테스트(인증/CSRF·origin, 소유자 격리, dedup, read/ack, 등급 정책, 영구 실패 비활성화, 회전, generic payload, deep-link allowlist, timeout 비성공, 방해금지).
   - 웹 `npm run typecheck`, `npm run lint`, `npm run build`, `npm test`; E2E(가능하면 Playwright, 화면 증거 스크린샷).
   - Python 전체 `uv run --locked pytest -q`, `uv run ruff check`, `uv run ruff format --check`, `uv run ty check`.
5. **마무리**
   - 이슈 #20 인수 기준 체크박스 갱신(검증된 항목만 `- [x]`), 작업 요약(FR/ADR 대응, migration/rollback, 미검증/한계) 기록.
   - 현재 브랜치는 detached HEAD 상태(`git status` 기준). 커밋 전 브랜치 확인 필요.
   - `code-review` 스킬로 리뷰 후 보완 커밋.

## migration / rollback (예정)

- 0018은 추가형(새 테이블)이며 기존 대화·기억·설정 데이터를 변경하지 않음.
- 자동 down migration 없음. 롤백 기본은 확장 스키마·데이터를 보존한 호환 빌드 복귀.
- VAPID 키·구독 endpoint는 비밀이므로 git 제외·암호화 저장.
