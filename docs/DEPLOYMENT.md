# Deployment, Operations & Disaster Recovery
v1.1 / 2026-12-21 KST | FR-03/04/06/07/09/10/12/13/14/15/18/19/20/21/23/24/25/26/27
이 문서는 목표 토폴로지 및 운영 절차이며 현재 구현된 Compose 파일을 의미하지 않는다. 실제 도메인/주소/비밀/용량/포트는 사용자 환경에 맞춰 설정한다.

캐릭터/CSI 운영은 [ADR-013](adrs/ADR-013.md), [ADR-014](adrs/ADR-014.md), [DATA_MODEL](DATA_MODEL.md), [CSI 명세](PDA_CSI_Research_Specification.md)를 따른다. 캐릭터 수만큼 agent-worker/Gateway를 생성하지 않으며 Live2D·성격·음성 1:1:1 묶음 중 하나만 전역 활성화한다. 문서 동기화가 실 운영 배포/마이그레이션을 허용하거나 완료한 것은 아니다.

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
Standalone: all primary services local, local-store still separate data volume. External DB: core services assistant, existing PG+Redis. Distributed: split worker services over configured nodes, external Watchdog; emergency local store & gateway control plane remain on assistant. Same key gateway single active owner, scheduler singleton. Never mount SQLite on NFS/Samba/shared FS; use local actor/service.
ARM64/AMD64 images, platform-compatible dependency pin. RPi5/DietPi, Ubuntu server Compose, Windows 11 Pro clients; development environments need documented prerequisite; do not assume Docker/WSL installed in desktop OS. Base system dependencies are verified; installation follows the user-selected environment configuration.

## 3. 설치 마법사 / 초기 운영
1. Compose profile, volumes, backups, secret/key material and HTTPS canonical domain/proxy configured by operator. Deploy private services not public PG/Redis. Build/image tags + commit pinned.
2. Service bootstrap creates setup token once; owner receives via secure procedure. Setup restricted, token expiry, no public registration.
3. Registry owner Passkey; optional OIDC provider discovery and explicit account link; support recovery code. Default enforce. If operator explicitly configures disabled, show warnings and maintain tool restrictions. CF Access external gate independent.
4. Choose LLM/STT/TTS/embedding/vision sources and check model capabilities using the configured test credentials and budget; optional configured fallback. TTS first reference is QwenCloud qwen-audio-3.1-tts-flash; verify the actual account/region/endpoint/voice/language combination. Reuse registered source references in character speech configurations; never copy keys into character packages. Cloud key server only. Set Unlimited/Soft/Hard. Single subscription account key not shared.
5. Create initial character bundle: stable character ID + Live2D binding + personality profile + speech configuration, each versioned and owned by that character. Select only one server-wide active bundle. Configure shared vs character-specific memory, retention/temporary behavior, consent, notification channels, monitor targets, MCP scopes, schedules and timezone. Existing/licensed voices first; cloning/design are later features.
6. Test notifications and PWA device subscriptions. Finalize, consume token, disable setup route. Export nonsecret configuration.
7. Verify worker health, migrations, metrics, backup freshness, access paths, actual severe alert mock. Latency/RPO targets set after measurement.
Config schema version, validation, secret refs. Import redacts/excludes secrets by default, preview diff and explicit application. Character package export excludes memories/experience, identity private data and credentials; include only redistributable assets or references/required asset lists. Duplicate settings into a new character ID without copying experience. Validate the complete target bundle before atomically switching; failed validation/loading keeps the old bundle. Normal setting edits apply from the next utterance with fixed versions; switching stops previous output. Restore encrypted personal-data backups only through authenticated admin procedure/host operator, separate from character package import.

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
  tts:
    sources:
      - id: qwen-reference
        type: qwencloud
        api_key_ref: secret://tts/qwen-reference
        region: null # select from verified account-specific support
        endpoint: null # no inferred endpoint or cross-service credential reuse
# Search & Weather are configured as MCP integrations; Firebase/Push notifications via server .env.
characters:
  active_character_id: example-character-id
  bundles:
    - character_id: example-character-id
      version: 1
      live2d_binding_ref: asset://character/live2d
      personality_profile_ref: profile://example-personality
      speech_configuration:
        profile_ref: profile://example-speech
        mapping_ref: mapping://verified-qwen-reference
        dsp_allowed: false
        primary:
          source_ref: qwen-reference
          model: qwen-audio-3.1-tts-flash
          voice_id: null # choose after verifying voice/language/region support
        fallbacks: []
        on_unavailable: text_only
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
  # Web Push VAPID (RFC 8292): server .env
  # PDA_VAPID_KEYS_REF=./deploy/.smoke-secrets/vapid-keys.json (0600, git-excluded; auto-created)
  # PDA_VAPID_SUBJECT=mailto:owner@example.invalid (mailto: or https: only)
watchdog:
  enabled: false # enable in Distributed profile
  heartbeat_interval_seconds: 60
  miss_threshold: 3
```
Not executable config; field names, symbolic IDs/references and sample defaults are subject to schema implementation and validation. User specified Unlimited option and enforce default. LLM model remains selected from supported models; the TTS reference model is the selected research reference, not proof of voice/region availability. No real credentials. Provider quotas can have cost, tokens, requests, audio length etc with units, time window, Soft or Hard; Unlimited uses nullable threshold, provider limits still enforced. Character fallbacks belong to that character's exact versioned voice configuration. Unknown capability is not support; DSP defaults OFF and declarative imports never execute code/plugins.

### 설치용 YAML (ADR-026)

`/setup` 완료 시 서버가 마운트된 볼륨 경로(기본 `deploy/config.yaml`, `PDA_CONFIG_PATH`로 변경)에 `0o600`으로 원자적으로 생성하는 파일이다. 이 파일이 `.env`의 역할을 대체하며 `.env`는 이후 이슈에서 제거된다. 아래는 형식 예시이며 실제 값·비밀은 생성 시 채워진다.

```yaml
schema_version: 1
server:
  origin: https://assistant.example.test
  timezone: Asia/Seoul
  auth_mode: enforce
  auth:
    idle_seconds: 1800
    absolute_seconds: 86400
    challenge_seconds: 120
    reauth_seconds: 300
    recovery_seconds: 2592000
database:
  postgres:
    host: postgres.example.test
    port: 5432
    database: app
    username: app
    password: change-me
  redis:
    host: redis.example.test
    port: 6379
    db: 0
    username: null
    password: null
  chat_keys_ref: ./deploy/.smoke-secrets/chat-keys.json
  active_key_version: 1
  provider_keys_ref: ./deploy/.smoke-secrets/provider-keys.json
  provider_active_key_version: 1
  provider_slot_root: ./deploy/.smoke-secrets/provider-slots
  vapid_keys_ref: ./deploy/.smoke-secrets/vapid-keys.json
  vapid_subject: mailto:owner@example.invalid
runtime:
  llm:
    timeout_seconds: 60
    connect_timeout_seconds: 10
    include_stream_usage: true
  tool:
    call_ttl: 300
    timeout_seconds: 10
  ephemeral_ttl_seconds: 1800
providers:
  - provider_key: primary-openai-compatible
    adapter_type: openai_compatible
    endpoint: https://llm.example.test/v1
    capabilities: [llm, stt, tts, embedding]
    capability_models:
      llm: example-model
    api_key: change-me
    timeout_seconds: 60
    is_default: true
    enabled: true
    allow_fallback: false
    fallback_order: 0
    capability_settings:
      supports_streaming: true
      supports_usage_reporting: true
      supports_remote_cancel: false
    usage_policy:
      mode: unlimited
      metric: requests
      window: day
      threshold: null
    speech_options:
      schema_version: 1
      stt: null
```

- 연결 문자열(DSN/URL)은 쓰지 않는다. PostgreSQL·Redis는 개별 필드로 기록한다.
- Provider의 `api_key`는 평문 `api_key` 필드로 기록한다. `policy_version`, `created_at`, `updated_at`, `last_test_*` 등 이력·파생 필드는 기록하지 않는다.
- 캐릭터·음성(`character`, `speech`)은 이 단계에서 생성하지 않으므로 이 파일에 없다.
- 기억·경험·개인 데이터는 포함하지 않는다.
- 생성 시 `ServerEnvConfig`와 같은 수준의 pydantic 모델로 검증하고, 쓰기 후 파일을 다시 읽어 스키마를 검증한다. 실패하면 기존 파일을 유지한다.
- 이 파일은 아직 서버 런타임이 읽지 않는다(Spring 형식 config loader는 별도 작업).
- `/setup` 완료는 `POST /api/v1/setup/complete`가 처리하며, 요청 본문에 `server`/`database`/`runtime` 연결값 전체를 담고 응답은 `{status: "ok", config_path, schema_version}`만 반환한다. 입력 초안은 `app.state.setup_draft`에 소유자 세션 TTL 동안 보관한다.
- 직렬화·파싱에는 `PyYAML`(`yaml.safe_dump`/`safe_load`)을 사용한다.
- 완료 후 `/setup`은 프론트에서 `/app`으로 리다이렉트되고, 완료 여부는 `auth/status` 응답의 `setup_completed` 필드로 확인한다.
- `/setup` API는 `GET /api/v1/setup/status`, `PUT /api/v1/setup/draft`, `POST /api/v1/setup/complete`이며, 완료 시 `enabled == true`이고 `capability.last_test_status == "ok"`인 Provider가 1개 이상이어야 한다.
- YAML 출력 경로는 `ServerEnvConfig.config_path`(환경 변수 `PDA_CONFIG_PATH`, 기본 `deploy/config.yaml`)로 정한다.

## 5. Failure modes and continuity
| Failure | Behavior |
|---|---|
| LLM unavailable or limit | rule monitoring and basic alerts continue; queue/backoff; allowed alternate Provider, otherwise explicit degraded chat |
| STT/TTS unavailable | text conversation and explicit degraded state; TTS uses only the character's configured fallback satisfying required features, otherwise text-only; no automatic full-utterance replay after partial audio |
| Character target invalid/unavailable | validate/load before activation; keep previous complete bundle, display failure; never mix old/new appearance/personality/voice |
| PG unavailable | mark DEGRADED_DB, stop primary writes, local SQLite fallback for core state and emergency journal; full history/vector search unavailable |
| Redis unavailable | local queue coordination/polling, durable store, single gateway remains single owner; no duplicate leases |
| Both PG/Redis unavailable | minimal emergency mode with local store, policy/auth latestness, reduced device/knowledge features |
| External IdP unavailable | existing valid sessions / enrolled passkey as permitted; new OIDC login may fail; no automatic auth disable |
| External connectivity lost | remote AI/Push/IdP/MCP may be unavailable; local checks/journal where possible; watchdog may alarm externally |
| Assistant process/host unavailable | restart from durable state, watchdog triggers external alert; no guarantee of continued chat until host returns |
| Local store full/corrupt | alert, refuse affected durable mutations/invalid auth, do not silently lose journal; operator restore/recovery |
| Web Push delivery fails | record failure, retry/fallback configured emergency channel, inbox; no claim of delivery without receipt |

## 6. Emergency transition protocol
Normal: PostgreSQL authoritative. Transactional outbox versioned snapshots of configured minimal data; SQLite encrypted and permissions restricted, snapshot freshness metadata. Redis not source of truth. Local store actor single writer; local credentials and device/policy data protected and rotated.
Minimum character data includes bundle/version and active generation/epoch, character-specific core/traits/emotion/relationships, scoped selected shared/character memories, and speech binding/mapping/secret references within the configured snapshot budget. Full avatars/reference audio, full IR and transient playback/audio are not implicitly included. Missing assets/capabilities produce explicit degraded/text output; never select another character or unconfigured voice silently. Stale configuration/ownership prevents switching or affected mutations.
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
Character switching during recovery uses the same single-writer/expected-version rules. Reconcile active bundle/epoch and each memory's scope without relabelling old jobs or experience. Reconnected devices resync durable active/configuration state; transient speech/timing/expression is never replayed. Stopping local playback does not prove remote LLM termination or release its single slot.

## 7. Watchdog and monitoring
Heartbeat envelope {instance_id, role status, sequence, timestamp, nonce, schema_version}; signed HMAC/managed service auth, TLS, reject replay/time-window and stale sequence; minimal metadata. VPS independent watchdog tracks last_seen, miss threshold (example 3 x 60 s), sends independent CRITICAL via configured channels and recovery event. Distinguish assistant unavailable vs internet failure unknown. Avoid cyclic dependence on home SMTP/PG for emergency channel. Watchdog secret scope excludes AI, PG, MCP keys.
Monitor mode/state, snapshot age, journal pending/conflict, queue depth, provider 429/errors/TTFT/speed/usage, notification delivered/error, incident count. Prometheus metrics low-cardinality; no user text/URLs/tokens as labels. OTel trace IDs and structured log redaction; Grafana dashboard on existing infra. Emergency local health independent of Grafana.

Set an OpenAI-compatible source's queue through `POST /api/v1/providers` or `PATCH /api/v1/providers/{id}` with `{"queue":{"concurrency":2,"buffer_size":10}}`. Omitted settings default to one active request and 20 waiting requests. A partial patch preserves omitted values. Saved limits apply to the API process immediately and to other processes as they read the updated provider. The Gateway still allows one active LLM execution per durable slot.

For a decision provider, set the same `queue` object in its `decision_providers` JSON entry. `DecisionClient.reload_config(path)` updates the registered adapter and keeps its waiting requests.

The authenticated `/api/v1/ops/metrics` endpoint reports AI provider `ai_provider_queue_depth`, `ai_provider_queue_rejected_total`, and `ai_provider_inflight_slots` alongside the decision adapter metrics collected in the API process.
CSI diagnostics distinguish end-to-end first playback, TTS-to-first-playable-audio, playback wait and barge-in-to-stop latency. Track feature application/approximation/omission, fallback, terminal outcomes and usage without text/audio in logs or high-cardinality character IDs as metric labels. Attach character/version/generation to authorized diagnostics/traces only as necessary. A healthy adapter does not establish character quality.

## 8. Backup and recovery
- Emergency snapshot/journal is not full backup. Periodic PG logical/physical backup according to existing infrastructure and tested version, config encrypted export, asset manifests/permitted assets, credential key custody/recovery material separate. SQLite consistent backup via supported API rather than raw copy active DB. Redis transient state reconstructable from durable jobs/outbox.
- Encrypt at rest/in transit, least privileges, offline/offsite backup chosen by operator, integrity checksum, restore-test schedules. Time based retention/Tombstones deletion reapply. Do not restore user-deleted data into active system.
- Restore into isolated environment; verify schema, auth recovery, identity mappings, secrets rotation, data version, index rebuild, job state and no duplicate external execution before switching ingress. Document RPO/RTO and recovery limitations.
- Configuration export can be redacted; complete encrypted backup only explicit operator action.
- Character configuration packages and full personal-data backups are separate artifacts under the existing backup process. A full backup preserves multiple character IDs/versions, single active selection, shared/character memory scope, provenance, execution records and tombstones. Restore validates 1:1:1 ownership and prevents experience copying or deleted-item resurrection. Default packages contain neither personal memories nor secrets. Validate asset redistribution rights and reference-audio consent separately.

## 9. 운영 점검 및 릴리스
Health endpoints: liveness process alive, readiness needed dependencies/mode availability, authenticated diagnostics detailed. Design probes to avoid restart loop on external outage. Container logs rotate; nonroot/rootfs limits, separate networks, secrets mount, no Docker socket. Pin images; CI multi-arch build, tests, SBOM/scan. Upgrade: backup, verify migration, compatibility drain, apply, smoke, rollback plan; destructive changes require backup and a recovery plan. Public release only anonymized source, no subscription access sharing, AGPL/source offer and asset notices verified.

Before implementing schema changes, map existing persona/avatar/voice and memory scope from the actual implementation branch. Use compatible expansion/backfill/caller migration/contraction as needed; do not infer ambiguous ownership or silently share/copy/delete experience. Normal DB and emergency schema/config versions require separate migration/rollback checks. No migration is run by this documentation change.

Release verification includes NFR-11/12: Korean/mixed-language character improvement in the user's blind listening, a second real engine with the same IR/profile and explicit losses, pilot-confirmed latency thresholds, global character switch/resync and memory isolation, cancellation/failure without old audio/expression or duplicate replay. Mock CI, real provider listening and real-device/ARM64 verification are separate evidence; absent live evidence remains pending. Existing voice-path tickets are reused rather than claimed completed by CSI planning.
