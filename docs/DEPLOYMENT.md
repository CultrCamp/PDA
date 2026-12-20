# Deployment, Operations & Disaster Recovery
v1.0 / 2026-12-19 KST | FR-07/09/12/14/18/19/20/23/24/25/26/27
이 문서는 목표 토폴로지 및 운영 절차이며 현재 구현된 Compose 파일을 의미하지 않는다. 실제 도메인/주소/비밀/용량/포트는 사용자 환경에 맞춰 설정한다.

## 1. 토폴로지
```text
Internet client --> Cloudflare Access --> Cloudflare Tunnel --> protected external ingress
LAN client --> Split DNS --> internal HTTPS ingress --> API/BFF/Frontend
                                  [dedicated assistant instance]
                         API / Agent / Monitor / Notification / Scheduler
                                  |          |
                                  |     local emergency SQLite
                                  |
                        Existing dedicated PG + pgvector / Redis (homelab)
                                  |
               Prometheus, remote SSH readers, MCP, services, sensors

Dedicated assistant --> authenticated heartbeat --> external VPS watchdog
External VPS watchdog --> independent configured notification channel
```
별도 어시스턴트 인스턴스는 모니터링 대상 전체와 동일 장애 영역을 최소화; 같은 전원/네트워크는 공통 장애로 남을 수 있음. 외부 watchdog은 홈랩 전체 또는 어시스턴트 접근 불능을 감지하되 인터넷·서버 장애 원인을 단정하지 않는다. 인터넷 단절 시 external AI/Push/remote access 불가를 재해로 처리; 실행 가능한 local checks/basic local notifications/journal만 유지. 원격 watchdog은 자기 네트워크가 살아 있을 때 별도 경로로 알림.

## 2. Compose 프로파일 및 서비스
| 서비스 | 책임 | 위치/지속성 |
|---|---|---|
| frontend | static web/PWA assets | assistant |
| api | FastAPI BFF/Auth/WS | assistant |
| agent-worker | orchestrator, specialist steps, single LLM Gateway owner | assistant, singleton per subscribed key |
| monitor-worker | collectors, rules, incidents, low-LM event path | assistant |
| notification-worker | push/SMTP/Webhook/MQTT/inbox/ack | assistant |
| scheduler | due jobs, periodic checks, one active owner | assistant |
| local-store | SQLite snapshot/journal/outbox/single writer interface | assistant local persistent volume |
| postgres | primary PG+pgvector | internal bundle or external |
| redis | queue wakeup/cache/coordination | internal bundle or external |
| watchdog | external heartbeat receiver/detector | external VPS or independent server |
| reverse-proxy / cloudflared | HTTPS/ingress isolation | deployment configuration |
Standalone: all primary services local, local-store still separate data volume. External DB: core services assistant, existing PG+Redis. Distributed: split worker services over approved nodes, external Watchdog; emergency local store & gateway control plane remain on assistant. Same key gateway single active owner, scheduler singleton. Never mount SQLite on NFS/Samba/shared FS; use local actor/service.
ARM64/AMD64 images, platform-compatible dependency pin. RPi5/DietPi, Ubuntu server Compose, Windows 11 Pro clients; development environments need documented prerequisite; do not assume Docker/WSL installed in desktop OS. Base system dependencies are verified; installation user-approved.

## 3. 설치 마법사 / 초기 운영
1. Compose profile, volumes, backups, secret/key material and HTTPS canonical domain/proxy configured by operator. Deploy private services not public PG/Redis. Build/image tags + commit pinned.
2. Service bootstrap creates setup token once; owner receives via secure procedure. Setup restricted, token expiry, no public registration. 
3. Registry owner Passkey; optional OIDC provider discovery and explicit account link; support recovery code. Default enforce. If operator explicitly configures disabled, show warnings and maintain tool restrictions. CF Access external gate independent.
4. Choose LLM/voice/embedding/vision and confirm connectivity/model capabilities; optional fallback. Cloud key server only. Set Unlimited/Soft/Hard. Single subscription account key not shared.
5. Character/prompt, retention (temporary behavior), consent settings, notification channel credentials, monitor targets/credentials, MCP review scopes, schedules, timezone.
6. Test notifications and PWA device subscriptions. Finalize, consume token, disable setup route. Export nonsecret configuration.
7. Verify worker health, migrations, metrics, backup freshness, access paths, actual severe alert mock. Latency/RPO targets set after measurement.
Config schema version, validation, secret refs. Import redacts/excludes secrets by default, preview diff and explicit application. Do not export identity private data by default. Restore encrypted backups only through authenticated admin procedure/host operator.

## 4. Illustrative configuration
```yaml
schema_version: 1
deployment:
  profile: external-db
  canonical_origin: https://assistant.example.test
  timezone: Asia/Seoul
authentication:
  mode: enforce
  passkey:
    enabled: true
  oidc:
    enabled: false
    providers:
      - id: example-idp
        enabled: false
        issuer: https://id.example.test
        client_id: ai-companion
        client_secret_ref: secret://oidc/example-idp
        scopes: [openid, profile, email]
        auto_provision: false
  cloudflare_access:
    external_required: true
    team_name: example-team
    audience_ref: secret://access/audience
storage:
  postgres_dsn_ref: secret://postgres/dsn
  redis_dsn_ref: secret://redis/dsn
  emergency:
    enabled: true
    path: /data/emergency/state.sqlite
    encryption_key_ref: secret://emergency/key
    snapshot_interval_seconds: 60 # proposed, configurable
providers:
  allowed_local_hosts: [] # explicit server-side allowlist for local/private OpenAI-compatible hosts
  sources:
    - provider_key: primary-openai-compatible
      adapter_type: openai_compatible
      endpoint: https://llm.example.test/v1
      api_key_ref: secret://provider/primary-openai-compatible
      capabilities: [llm, stt, tts, embedding, vision]
      capability_models: {} # selected from discovered /models at setup
      max_concurrent_requests: 1
      is_default: true
      allow_fallback: false
      usage_policy:
        mode: unlimited
# Search & Weather are configured as MCP integrations; Firebase/Push notifications via server .env.
memory:
  source_retention_days: 30 # proposed, user-configurable
  temporary_recall_default: false # proposed privacy default
monitoring:
  default_check_interval_seconds: 60 # configurable default
  ai_review_interval_minutes: 15
notifications:
  channels: [webpush]
  backup_channels: [] # optional SMTP, webhook, MQTT
  quiet_hours: {enabled: false}
watchdog:
  enabled: false # enable in Distributed profile
  heartbeat_interval_seconds: 60
  miss_threshold: 3
```
Not executable config; field names and sample defaults subject to schema implementation and validation. User specified Unlimited option, enforce default, no static model ID: honor these. No real credentials. Provider quotas can have cost, tokens, requests, audio length etc with units, time window, Soft or Hard; Unlimited uses nullable threshold, provider limits still enforced.

## 5. Failure modes and continuity
| Failure | Behavior |
|---|---|
| LLM unavailable or limit | rule monitoring and basic alerts continue; queue/backoff; allowed alternate Provider, otherwise explicit degraded chat |
| STT/TTS unavailable | text conversation; display voice degraded; independently retry/config |
| PG unavailable | mark DEGRADED_DB, stop primary writes, local SQLite fallback for core state and emergency journal; full history/vector search unavailable |
| Redis unavailable | local queue coordination/polling, durable store, single gateway remains single owner; no duplicate leases |
| Both PG/Redis unavailable | minimal emergency mode with local store, policy/auth latestness, reduced device/knowledge features |
| External IdP unavailable | existing valid sessions / enrolled passkey as permitted; new OIDC login may fail; no automatic auth disable |
| External connectivity lost | remote AI/Push/IdP/MCP may be unavailable; local checks/journal where possible; watchdog may alarm externally |
| Assistant process/host unavailable | restart from durable state, watchdog triggers external alert; no guarantee of continued chat until host returns |
| Local store full/corrupt | alert, refuse affected durable mutations/invalid auth, do not silently lose journal; operator restore/recovery |
| Web Push delivery fails | record failure, retry/fallback configured emergency channel, inbox; no claim of delivery without receipt |

## 6. Emergency transition protocol
Normal: PostgreSQL authoritative. Transactional outbox versioned snapshots of approved minimal data; SQLite encrypted and permissions restricted, snapshot freshness metadata. Redis not source of truth. Local store actor single writer; local credentials and device/policy data protected and rotated.
Trigger consecutive dependency failures configurable; alert and mark status. Entering:
1. Halt normal primary mutations, stop scheduling new remote LLM calls if ownership ambiguous; reconcile in-flight context/side effect receipts.
2. Atomically claim assistant writer epoch/authority; cease normal-mode workers' write paths. If unable to establish exclusive ownership, fail read-only rather than risk split-brain.
3. Promote minimum local data; validate schema/key/freshness. Security-sensitive actions require current-enough auth/policy snapshots, no bypass. Approval must be unexpired, explicit and durable. OIDC external dependency may fail.
4. Append ordered journal with unique event/op id, expected version, idempotency, encrypted payload; only commit successes; propagate notifications via local outbox. New persistent conversations may exist in journal subject TTL, not full old conversations; temporary interactions never journal.
Recovering:
1. Verify primary PG and Redis health and schema; mark RECOVERING, quiesce writes/checkpoints, freeze journal boundary.
2. Reapply journal in order with transaction/idempotency table and expected version. Suppress already-sent effects; unknown external effects query status or manual resolution, not automatic duplicate.
3. Resolve conflicts under operator control (no arbitrary primary overwrite). Apply deletion tombstones first as appropriate; prevent resurrection. Verify counts/invariants/versions/checksums and auth revocations.
4. Snapshot rebuilt; acquire normal authority, resume workers and release emergency mode. Notify owner, retain only necessary journal until verified backup/TTL. On any failure keep degraded mode with explicit conflict status.
RPO is snapshot freshness plus not-yet-committed transactions; RTO is detection/transition plus dependency recovery. No zero-data-loss guarantee; actual snapshot interval/freshness/backup retention tested and configured.

## 7. Watchdog and monitoring
Heartbeat envelope {instance_id, role status, sequence, timestamp, nonce, schema_version}; signed HMAC/managed service auth, TLS, reject replay/time-window and stale sequence; minimal metadata. VPS independent watchdog tracks last_seen, miss threshold (example 3 x 60 s), sends independent CRITICAL via configured channels and recovery event. Distinguish assistant unavailable vs internet failure unknown. Avoid cyclic dependence on home SMTP/PG for emergency channel. Watchdog secret scope excludes AI, PG, MCP keys.
Monitor mode/state, snapshot age, journal pending/conflict, queue depth, provider 429/errors/TTFT/speed/usage, notification delivered/error, incident count. Prometheus metrics low-cardinality; no user text/URLs/tokens as labels. OTel trace IDs and structured log redaction; Grafana dashboard on existing infra. Emergency local health independent of Grafana.

## 8. Backup and recovery
- Emergency snapshot/journal is not full backup. Periodic PG logical/physical backup according to existing infrastructure and tested version, config encrypted export, asset manifests/permitted assets, credential key custody/recovery material separate. SQLite consistent backup via supported API rather than raw copy active DB. Redis transient state reconstructable from durable jobs/outbox.
- Encrypt at rest/in transit, least privileges, offline/offsite backup chosen by operator, integrity checksum, restore-test schedules. Time based retention/Tombstones deletion reapply. Do not restore user-deleted data into active system.
- Restore into isolated environment; verify schema, auth recovery, identity mappings, secrets rotation, data version, index rebuild, job state and no duplicate external execution before switching ingress. Document RPO/RTO and recovery limitations.
- Configuration export can be redacted; complete encrypted backup only explicit operator action.

## 9. 운영 점검 및 릴리스
Health endpoints: liveness process alive, readiness needed dependencies/mode availability, authenticated diagnostics detailed. Design probes to avoid restart loop on external outage. Container logs rotate; nonroot/rootfs limits, separate networks, secrets mount, no Docker socket. Pin images; CI multi-arch build, tests, SBOM/scan. Upgrade: backup, verify migration, compatibility drain, apply, smoke, rollback plan; destructive changes approval. Public release only anonymized source, no subscription access sharing, AGPL/source offer and asset notices verified.
