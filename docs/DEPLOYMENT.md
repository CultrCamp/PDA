# Deployment, Operations & Disaster Recovery
v1.1 / 2026-12-21 KST | FR-03/04/06/07/09/10/12/13/14/15/18/19/20/21/23/24/25/26/27
이 문서는 목표 토폴로지 및 운영 절차이며 현재 구현된 Compose 파일을 의미하지 않는다. 실제 도메인/주소/비밀/용량/포트는 사용자 환경에 맞춰 설정한다.

캐릭터/CSI 운영은 [ADR-013](adrs/ADR-013.md), [ADR-014](adrs/ADR-014.md), [DATA_MODEL](DATA_MODEL.md), [CSI 명세](specs/PDA_CSI_Research_Specification.md)를 따른다. 캐릭터 수만큼 agent-worker/Gateway를 생성하지 않으며 Live2D·성격·음성 1:1:1 묶음 중 하나만 전역 활성화한다. 문서 동기화가 실 운영 배포/마이그레이션을 허용하거나 완료한 것은 아니다.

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
4. Choose LLM/STT/TTS/embedding/vision sources and check model capabilities using the configured test credentials and budget; optional configured fallback. TTS first reference is QwenCloud qwen-audio-3.1-tts-flash; verify the actual account/region/endpoint/voice/language combination. Reuse registered source references in character speech configurations; never copy keys into character packages. Cloud key server only. Set Unlimited/Soft/Hard. Single subscription account key not shared. The bundled tinyasr on-device STT provider is seeded automatically and is not configured in YAML; it does not count as a tested Provider for setup completion.
5. Create initial character bundle: stable character ID + Live2D binding + personality profile + speech configuration, each versioned and owned by that character. Select only one server-wide active bundle. Configure shared vs character-specific memory, retention/temporary behavior, consent, notification channels, monitor targets, MCP scopes, schedules and timezone. Existing/licensed voices first; cloning/design are later features.
6. Test notifications and PWA device subscriptions. Finalize, consume token, disable setup route. Export nonsecret configuration.
7. Verify worker health, migrations, metrics, backup freshness, access paths, actual severe alert mock. Latency/RPO targets set after measurement.
Config schema version, validation, secret refs. Import redacts/excludes secrets by default, preview diff and explicit application. Character package export excludes memories/experience, identity private data and credentials; include only redistributable assets or references/required asset lists. Duplicate settings into a new character ID without copying experience. Validate the complete target bundle before atomically switching; failed validation/loading keeps the old bundle. Normal setting edits apply from the next utterance with fixed versions; switching stops previous output. Restore encrypted personal-data backups only through authenticated admin procedure/host operator, separate from character package import.

### 설치용 YAML 기동 (ADR-026, #120/#121/#122)

초기 설정 마법사가 생성하는 설치용 YAML(`deploy/config.yaml`, 저장소에서는 `.gitignore` 대상)은 `schema_version: 1`과 `server`, `providers`, 선택적 `file_storage` 항목을 담는다. 서버 연결 비밀번호와 Provider API 키가 평문으로 들어가므로 서버 배포 볼륨에 `0600` 권한으로 보관하고 Git·로그·브라우저에 노출하지 않는다. 마법사는 `.env`를 읽거나 쓰지 않으며 캐릭터·음성 설정, 기억·경험·개인 데이터를 포함하지 않는다.

서버와 워커를 포함한 모든 서비스는 이 YAML만 설정 출처로 사용한다. `.env` 파일과 `PDA_CONFIG_FILE` 외의 환경변수는 읽지 않으며 값을 남기거나 바꿔도 서비스 설정에 영향을 주지 않는다. 환경변수 예외는 설정 파일 위치를 지정하는 `PDA_CONFIG_FILE` 하나뿐이다.

**최초 설치:** 아직 YAML이 없으면 서버는 초기 설정 모드로 기동한다. 서버는 일회용 Setup Token을 표준 출력(STDOUT)에 `setup_token=<token>`으로 출력하고(파일로 저장하지 않음) 기본 origin(`https://localhost:9444`)의 `/setup`에서 초기 설정 화면을 제공한다. 소유자는 Setup Token과 최초 기동 설정(PostgreSQL·Redis의 host/port/database/username/password 등 개별 필드, origin, timezone, `file_storage`; DSN/URL 문자열 금지)을 입력하고 연결을 검증한 뒤 저장한다. 초기 설정 1단계 화면의 `파일 저장소` 영역에서는 `system_file_io`(`root_dir`)와 `s3_compatible`(endpoint·region·bucket·prefix·`access_key_id`·`secret_access_key` 등) 중 하나를 선택해 입력할 수 있으며, `secret_access_key`는 쓰기 전용(write-only) 입력으로 다시 표시하지 않는다. 파일 저장소는 선택한 어댑터로 실제 쓰기·읽기·삭제 가능성을 확인(probe)하며, 검증·저장 실패 시 기존 YAML을 보존하고 초기 설정을 완료하지 않는다. 설치용 YAML의 `file_storage`는 `system_file_io`와 `s3_compatible`을 모두 지원한다. 초기 설정의 시간대 기본값은 브라우저가 제공한 시스템 타임존이다. 서버는 같은 경로의 YAML(`schema_version: 1`, `providers: []`)에 서버 연결 설정과 `file_storage`를 함께 검증·원자적으로 저장하고 자동으로 다시 시작해 마이그레이션과 소유자 등록 단계를 연다. 이어서 소유자 Passkey 등록, 활성 Provider 하나 이상의 마지막 테스트를 마치면 서버가 Provider 설정을 포함한 YAML을 다시 저장하고 초기 설정 완료를 DB(`settings` 테이블)에 기록한다. 이 2단계 YAML 저장은 1단계에서 저장한 `file_storage` 설정과 S3 비밀값을 보존하며 비밀값을 화면·응답·로그에 다시 노출하지 않는다. 완료 전에는 YAML 파일이 있어도 초기 설정이 열려 있다. 소유자가 등록되기 전 재시작할 때마다 새 Setup Token이 STDOUT에 출력된다.

**번들 온디바이스 STT(tinyasr):** 서버는 소유자에게 `source=bundled`인 tinyasr STT Provider를 자동 등록하며 설치용 YAML의 `providers`에 기록하지 않는다. 초기 설정의 Provider 연결 검사 통과 조건에도 포함하지 않으므로, 검사를 통과한 사용자 Provider가 하나 이상 있어야 초기 설정을 완료할 수 있다. 컨테이너 이미지에는 업스트림 tinyasr의 전체 언어 모델 팩, `tinylid` 자동 감지 모델, Silero VAD ONNX, WebAssembly 빌드가 포함되며 웹이 같은 출처 정적 자산으로 제공한다. 브라우저는 사용자 인식 언어 설정에 따라 필요한 모델만 로드하고(자동 설정은 영어 초기 모델 + `tinylid` 자동 감지), 로드한 자산을 SHA-256 검증 후 IndexedDB에 버전별로 캐시한다. 외부 CDN·HuggingFace·GitHub 런타임 요청은 없다. 전체 모델 포함으로 컨테이너 이미지 크기가 수백 MiB~1 GiB 규모로 증가한다([ADR-047](adrs/ADR-047.md), [스펙](specs/tinyasr-stt-provider-spec.md)).

**OpenAI 호환 `/realtime` Provider(ADR-048, 설계):** `openai_realtime` Adapter는 OpenAI-compatible `/realtime` 엔드포인트에 **서버에서** 연결한다. Provider 옵션 `realtime_options.transport`로 `websocket`(기본)과 `webrtc`를 선택하며, 브라우저는 Provider에 직접 연결하지 않고 기존 인증된 음성 WebSocket·SSE만 사용한다. WebRTC는 서버가 오디오 트랙·`oai-events` 데이터 채널로 RTCPeerConnection을 만들어 SDP를 교환하므로 서버 WebRTC 라이브러리 의존성이 필요하다. 의존성은 라이선스·Python 3.15·linux/amd64·linux/arm64 지원을 확인한 뒤 도입하며, 도입하지 못하면 `webrtc` 전송은 `realtime_transport_unavailable` 명시적 오류로 실패한다. 설치용 YAML의 Provider 항목은 선택적으로 `realtime_options`를 가질 수 있고 기존 Provider는 기본값 `websocket`으로 하위 호환한다([ADR-048](adrs/ADR-048.md), [스펙](specs/openai-realtime-provider-spec.md)).

**시간대 변경:** 초기 설정이 완료된 뒤에는 운영 중 `서버 설정`에서 서버 전역 IANA 타임존을 바꿀 수 있다. 변경은 설치용 YAML의 `server.timezone`과 DB `settings`(`scope=server`, `key=timezone`)에 함께 저장하고 서버를 재시작하지 않고 적용한다. 서버 기동 시 YAML의 `server.timezone`을 기준으로 DB 설정을 맞추며, 이 값은 화면 표시·날짜 경계·번들 MCP·알림 방해 금지 시간 등 서비스의 모든 시간 계산에 적용된다([ADR-033](adrs/ADR-033.md)).

최소 YAML 예시:

```yaml
schema_version: 1
server:
  origin: https://localhost:9444
  timezone: Asia/Seoul
  postgres_host: 127.0.0.1
  postgres_port: 5432
  postgres_database: pda
  postgres_username: owner
  postgres_password: change-me
  redis_host: 127.0.0.1
  redis_port: 6379
  redis_db: 0
  # mcp_schedule_data_dir: ./deploy/.smoke-secrets/schedule
  # logging:
  #   level: info
  #   file: ./deploy/logs/server.log
  #   max_bytes: 10485760
  #   backup_count: 5
  #   chat_logging: false
  #   content_file: ./deploy/logs/content.log
  # allow_private_network: false  # Decision Provider 등 서버 발 요청용 (MCP HTTP는 이 설정과 무관)
providers: []
file_storage:
  adapter_type: system_file_io
  root_dir: ./deploy/.smoke-secrets/files
```

S3 호환 저장소 선택 시 합성 예시(자리표시자만 사용):

```yaml
file_storage:
  adapter_type: s3_compatible
  endpoint: https://s3.example.test
  region: us-east-1
  bucket: example-bucket
  prefix: pda
  access_key_id: example-access-key-id
  secret_access_key: example-secret-access-key
  path_style: true
```

**파일 저장소(`file_storage`):** 선택적 최상위 `file_storage` 섹션은 서버 전체에 하나만 활성화하는 영속 Blob 저장소 `FileStorageProvider`를 정합니다. 기본값은 `adapter_type: system_file_io`, `root_dir: ./deploy/.smoke-secrets/files`입니다. `file_storage`가 없는 기존 YAML은 `system_file_io`와 기본 루트로 동작하며 `schema_version`은 1을 유지하고, 다음 YAML 저장 시 기본값을 명시적으로 기록합니다. `root_dir`은 서버 작업 디렉터리 기준 상대 경로 또는 절대 경로이며, 루트가 없으면 만들고 쓸 수 없으면 `root_unwritable`로 실패합니다. POSIX에서는 서버가 새로 만드는 디렉터리를 `0700`, 파일을 `0600`으로 제한하고 기존 부모 디렉터리의 권한은 바꾸지 않으며, Windows에서는 POSIX 권한 비트를 적용하지 않고 상속된 NTFS ACL을 따릅니다. 스키마는 `adapter_type: system_file_io`와 `adapter_type: s3_compatible`을 모두 허용하며, 선택한 어댑터의 필드만 받고 다른 어댑터 필드는 거부합니다(구현된 필드 계약은 아래 `s3_compatible` 필드 표와 [ADR-041](adrs/ADR-041.md), [스펙](specs/file-storage-provider-spec.md) 참고). `root_dir`은 영속 볼륨에 마운트해 재기동·재배포 후에도 남도록 하고, `s3_compatible`은 설정한 버킷·`prefix`를 사용하며, 두 경우 모두 다른 서버 데이터와 함께 백업·복원 대상에 포함합니다.

**S3 호환 파일 저장소(`adapter_type: s3_compatible`):** S3 호환 오브젝트 API와 AWS Signature V4를 사용합니다. 필드는 다음과 같습니다.

| 필드 | 기본값 | 필수 | 설명 |
|---|---|---|---|
| `endpoint` | — | 예 | HTTP/HTTPS endpoint URL. 스킴·호스트·포트만 검증하고 사용자 정보·쿼리·프래그먼트는 허용하지 않으며 path는 비어 있거나 `/`만 허용합니다 |
| `region` | `us-east-1` | 아니오 | S3 리전(영문·숫자·하이픈) |
| `bucket` | — | 예 | 버킷 이름 |
| `prefix` | `pda` | 아니오 | 모든 객체 키 앞에 붙는 접두사. 앞뒤 `/`는 제거하며 빈 값이면 접두사 없음 |
| `access_key_id` | — | 예 | 액세스 키 ID |
| `secret_access_key` | — | 예 | 시크릿 액세스 키. 설치 YAML에만 저장하고 API·화면·로그에 다시 노출하지 않습니다 |
| `path_style` | `false` | 아니오 | `false`는 virtual-hosted-style(`https://<bucket>.<host>/<key>`), `true`는 path-style(`<endpoint>/<bucket>/<key>`) |
| `timeout_seconds` | `30` | 아니오 | 요청 타임아웃(초, 양수) |
| `connect_timeout_seconds` | `5` | 아니오 | 연결 타임아웃(초, 양수) |

`endpoint`는 사용자가 입력한 HTTP/HTTPS 주소를 별도 차단·허용 목록이나 `allow_private_network` 설정 없이 무조건 신뢰합니다. loopback·사설·링크 로컬 주소와 HTTP 주소도 입력만으로 사용합니다. HTTPS endpoint는 유효한 인증서가 필요하며 만료·호스트 불일치·신뢰 체인 오류를 거부하고 TLS 인증서 검증을 끄는 설정은 두지 않습니다. 초기 설정 1단계 bootstrap 화면에서도 `system_file_io`와 `s3_compatible`을 선택할 수 있으며, S3 입력 UI에는 별도 허용 목록이나 사설 네트워크 허용 설정을 두지 않습니다.

**대용량 객체 multipart 스트리밍 업로드:** 5 MiB 이하 객체는 단일 PUT으로 쓰고, 5 MiB를 초과하는 객체는 5 MiB 파트 크기의 multipart upload로 스트리밍합니다. multipart 업로드 중인 객체는 완료 전까지 버킷에 보이지 않으며, 업로드 실패·취소 시 서버가 multipart upload를 자동으로 abort하고 abort가 실패하면 재시도합니다. 남은 미완료 파트가 누적되지 않도록 S3 버킷 수명 주기(lifecycle) 규칙에서 미완료 multipart upload를 만료하도록 설정하는 것을 운영 보강책으로 권장합니다.

**첨부 저장 전환과 `0049_attachment_file_storage`:** 첨부 원문은 활성 `FileStorageProvider`에 애플리케이션 암호문으로 저장하고 메타데이터는 DB에 유지하며, 기존 PostgreSQL `attachment_blob` 암호문은 호환 기간 동안 이중 읽기로 계속 읽습니다. 임시 대화 첨부는 메모리 기반 임시 저장소에만 두고 프로바이더에 쓰지 않습니다. 서버 기동 시 Alembic이 head까지 자동 적용하므로 새 버전으로 재기동할 때 `0049_attachment_file_storage`가 적용됩니다(기존 행은 DB 암호문 기반 `stored`로 해석). 호환 기간 동안 서버 정리 루프의 자동 백그라운드 백필이 `content_cipher`만 있는 레거시 행을 활성 프로바이더의 `attachments/{owner_id}/{ref}`로 멱등·유한 배치 복사해 `storage_adapter`·`storage_key`·`storage_fingerprint`·`storage_state='stored'`를 기록하며, `content_cipher`는 호환·롤백을 위해 유지합니다. 레거시 행이 없으면 아무 작업도 하지 않고, 일시적인 프로바이더 장애 시 다음 주기에 재시도하며 채팅 처리를 차단하지 않습니다. `0049` downgrade 전에는 프로바이더에만 있는 신규 첨부를 역방향 복사로 DB `content_cipher`에 되돌려야 합니다. 그렇지 않으면 이전 버전에서 해당 첨부를 읽을 수 없습니다. 삭제·만료된 첨부의 프로바이더 객체 삭제는 비동기로 재시도하며, 일시적인 저장소 장애 중에는 DB 삭제가 먼저 완료되어 프로바이더 객체가 잠시 뒤처질 수 있고 이후 정리 주기에서 제거되며 채팅 처리를 차단하지 않습니다.

**첨부 마이그레이션 CLI(`pda_persistence.attachment_migration`):** `0049_attachment_file_storage` 전환과 롤백을 위해 운영자는 다음 명령으로 기존 첨부 암호문을 활성 `file_storage` 프로바이더로 일괄 이전하거나 되돌립니다.

```bash
uv run --locked python -m pda_persistence.attachment_migration --mode forward
uv run --locked python -m pda_persistence.attachment_migration --mode reverse
```

- 설정 파일은 `--config` > `PDA_CONFIG_FILE` > 기본값 `deploy/config.yaml` 순서로 결정하며 `system_file_io`와 `s3_compatible`을 모두 지원합니다.
- `system_file_io`(특히 상대 `root_dir`)에서는 CLI를 서버의 작업 디렉터리에서 실행하거나 서버 컨테이너 안에서 동일한 마운트 볼륨과 설정으로 실행해야 `storage_fingerprint`가 서버와 일치합니다. 지문이 다른 환경에서 실행하면 `storage_fingerprint_mismatch`로 중단됩니다.
- `--mode forward`(기본값)는 PostgreSQL `attachment_blob.content_cipher`만 있는 레거시 행을 활성 프로바이더로 복사하고 호환 기간 동안 `content_cipher`를 유지합니다. 서버 자동 백필과 같은 백필 경계를 사용하므로 서버 자동 백필과 함께 실행해도 안전합니다.
- `--mode reverse`는 프로바이더에만 있고 `storage_state='stored'`인 첨부를 DB `content_cipher`로 되돌립니다. `0049_attachment_file_storage`를 downgrade하기 전에 유지보수 창에서 신규 업로드를 중지한 뒤 실행해야 하며, 그래야 이전 버전에서도 해당 첨부를 읽을 수 있습니다.
- 옵션: `--dry-run`(쓰기 없이 대상 수만 확인), `--batch-size`, `--max-retries`, `--retry-delay-seconds`. 실행은 멱등·재개 가능하며 중단 후 다시 실행하면 남은 대상을 이어서 처리합니다. 결과는 개수만 담은 JSON 요약으로 출력합니다.
- 종료 코드: `0` 정상 완료, `1` 미완료 또는 일부 실패, `2` 설정·CLI 인자 오류, `130` 중단(인터럽트).
- `0049` downgrade 전에 `pending`과 `pending_delete` 행이 남아 있지 않도록 정리해야 합니다. downgrade는 `content_cipher`가 NULL인 행이 하나라도 있으면 거부됩니다.
- `0049_attachment_file_storage` downgrade가 성공한 뒤 이전 서버 버전을 재개하기 전에, 마이그레이션된 `attachments/` 객체를 파일 저장소 프로바이더에서 퍼지·정리해야 삭제·만료된 첨부가 외부 저장소에 관리되지 않은 채 남지 않습니다.
- 출력과 로그에는 비밀값, 서명 URL, 파일 이름, 평문, 개인 경로를 포함하지 않습니다.

**번들 일정 MCP 저장 경로:** 선택적 `server.mcp_schedule_data_dir`는 번들 일정 MCP의 로컬 저장 디렉터리입니다. 기본값은 `./deploy/.smoke-secrets/schedule`이며, 서버 작업 디렉터리 기준 상대 경로는 번들 시딩 시 절대 경로로 해석되어 일정 MCP의 `--data-dir` 인수로 전달됩니다. 일정·할 일(VTODO)·리마인더는 리소스별 `<resource>.json` 파일(`version: 1`)에 저장되고, 현재 번들 시딩은 `default` 리소스를 사용합니다. 이 디렉터리는 서버 프로세스가 쓸 수 있는 영속 볼륨이어야 합니다. 읽기 전용 루트 파일시스템이나 Compose 프로필에서는 쓰기 가능한 볼륨(예: `/state/schedule`)을 마운트하고 경로를 설정합니다. 파일에는 개인 일정 내용이 애플리케이션 암호화 없이 저장되므로 디렉터리 권한을 제한하고 백업·복원 대상에 포함합니다. 값을 바꾸면 다음 기동 또는 초기 설정 완료 시 번들 일정 통합의 인수가 갱신되며 기존 활성·위젯 토글은 유지됩니다. 필드가 없는 기존 YAML은 기본값을 사용합니다.

**로그 파일·회전·보존(`server.logging.file`):** 선택적 `server.logging.file`을 설정하면 서버는 콘솔과 같은 이벤트를 해당 파일에 추가(append)합니다. 상대 경로는 서버 작업 디렉터리 기준으로 해석됩니다. POSIX에서는 서버가 새로 생성한 부모 디렉터리만 `0700`으로 설정하고, 이미 존재하던 부모 디렉터리의 권한은 변경하지 않습니다. 로그 파일은 새로 생성하거나 기존 권한을 `0600`으로 보정하고, 회전된 파일(`<file>.1` … `<file>.N`)도 `0600`을 유지합니다. Windows에서는 POSIX 권한 비트를 적용하지 않으며 대상 디렉터리의 상속된 NTFS ACL을 따릅니다. 서비스 사용자 소유의 전용 로그 디렉터리 사용을 권장하며 `/tmp` 같은 공유 디렉터리는 피합니다. 기존 부모 디렉터리의 권한은 서버가 바꾸지 않으므로 운영자가 별도로 제한해야 합니다. 운영 로그는 `server.logging.max_bytes`(기본 `10485760` = 10 MiB, 허용 범위 1024–1073741824)에 도달하면 크기 기준으로 회전하고, `server.logging.backup_count`(기본 `5`, 허용 범위 0–100)개의 이전 파일을 보존한 뒤 가장 오래된 파일을 삭제합니다. 따라서 보존 로그 용량은 대략 `(backup_count + 1) × max_bytes`로 제한됩니다. 운영 로그에는 `retention_days`를 적용하지 않습니다. 파일 sink를 열 수 없으면 예외를 요청 처리 경로로 전파하지 않고 파일 로그 없이 콘솔 로그로 계속 기동합니다. sink 쓰기 실패는 `SafeSink`가 격리해 `logging_sink_failed` 대체 기록과 실패 집계만 남깁니다. `server.logging.file`이 `null`이면 운영 로그는 콘솔에만 출력합니다. 대화 원문은 운영 로그 파일이 아니라 아래의 격리 content sink에만 기록됩니다.

**통합 로깅 설정(`server.logging.*`, ADR-046 구현됨):** 2026-12-31 승인된 [ADR-046](adrs/ADR-046.md)과 [로깅 시스템 전면 개선 스펙](specs/logging-system-overhaul-spec.md)에 따라 로깅 설정은 `server.logging` 아래 중첩 구조를 사용합니다. `schema_version`은 1을 유지하며, 설치 YAML의 `server`는 `extra="forbid"`로 검증합니다. 키와 기본값은 다음과 같습니다.

| 키 | 기본값 | 허용 값·비고 |
|---|---|---|
| `level` | `info` | `trace` \| `debug` \| `info` \| `warning` \| `error` |
| `component_levels` | `{}` | 허용된 컴포넌트 로거 이름 또는 `pda_*` 하위 로거 패턴과 레벨 |
| `third_party_levels` | `{}` | 알려진 서드파티 로거(`aiosqlite`, `httpx`, `uvicorn` 등)와 레벨 |
| `format` | `console` | `console` \| `json` |
| `timestamp_format` | `iso8601` | `iso8601`만 허용(봉투 시각은 항상 UTC) |
| `timezone` | `null` | 콘솔 표시용 IANA 시간대, `null`이면 `server.timezone` |
| `file` | `null` | 운영 로그 파일 경로(비어 있지 않고 제어 문자 없음, 최대 4096자) |
| `max_bytes` | `10485760` | 1024–1073741824 |
| `backup_count` | `5` | 0–100 |
| `retention_days` | `null` | 1–3650, content sink 회전 백업에만 적용 |
| `max_field_length` | `2048` | 64–65536 |
| `max_line_bytes` | `16384` | 256–1048576 |
| `sampling` | `off` | `off` 또는 0.0–1.0(감사·terminal·오류 제외) |
| `chat_logging` | `false` | FR-23 사용자 선택 LLM 대화 원문 기록 |
| `log_user_messages` | `false` | content sink 전용 |
| `log_assistant_responses` | `false` | content sink 전용 |
| `log_tool_io` | `false` | content sink 전용 |
| `tool_io_scope` | `off` | `off` \| `args` \| `result` \| `both` |
| `log_raw_model_jsonc` | `false` | content sink 전용 |
| `log_stream_frames` | `false` | content sink 전용 |
| `log_network_metadata` | `false` | content sink 전용 |
| `content_file` | `null` | 격리 content sink 경로(미설정 시 아래 규칙) |

내용 토글은 모두 서로 독립적이며 기본 `false`/`off`입니다. `chat_logging: true`는 세부 토글과 무관하게 사용자 요청 전문과 필터되지 않은 LLM 응답 전문을 content sink에 보존합니다. `server.debug: true`는 명시적 `server.logging.level`이 없을 때만 `debug`로 해석하며, 레거시 설정 마이그레이션에서는 기본값을 기록하기 전에 `server.logging.level: debug`를 도출합니다. 기존 `server.chat_logging`·`server.log_file`·`server.log_max_bytes`·`server.log_backup_count`는 각각 `server.logging.chat_logging`·`server.logging.file`·`server.logging.max_bytes`·`server.logging.backup_count`로 부팅 시 자동 마이그레이션되고 레거시 키는 제거됩니다. 새 키와 레거시 키가 충돌하면 새 키를 우선하며 빈 문자열 `server.log_file`은 `null`로 해석합니다. 환경변수는 설정 파일 위치를 지정하는 `PDA_CONFIG_FILE`만 사용하며 `--config` 인자가 우선합니다.

**기본값 백필과 롤백(ADR-046 구현됨):** `pda_persistence.install_config.load_install_config_for_boot`가 `python -m pda_api.server`와 `python -m pda_worker.notify` 기동 시 설치 YAML을 읽어 `server.logging.*` 누락 기본값을 보완하고 레거시 키를 정규화합니다. 보완은 같은 디렉터리의 `<설정 파일>.lock` advisory lock 안에서 YAML을 다시 읽은 뒤 검증·정규화하고, 같은 디렉터리의 임시 파일에 flush·fsync 후 원자적으로 교체하며 `0600` 권한을 적용합니다. 요청 처리·설정 조회(`load_install_config`)는 YAML을 다시 쓰지 않습니다. 설정 파일이 읽기 전용이거나 잠금·쓰기가 불가능하면 보완 쓰기를 건너뛰고 정규화된 설정을 메모리에서만 사용하며 서버는 계속 기동합니다. 이때 `logging_config_backfill_skipped reason=<사유> filename=<파일 이름>` 안전 경고만 남기며 사유 코드는 `read_only_fs`, `permission_denied`, `write_failed`, `lock_failed` 중 하나이고 절대 경로·원시 예외 문자열은 기록하지 않습니다. YAML 손상·미지원 스키마·잘못된 값은 기존 `config_corrupt`·`unsupported_schema_version`·`invalid_config` 오류로 거부합니다. 새 구조로 저장한 뒤 이전 바이너리로 롤백하면 이전 바이너리가 `server.logging.*`를 해석하지 못해 기동에 실패합니다(`ServerEnvConfig`의 `extra="forbid"`). 따라서 롤백 전에 마이그레이션 이전 YAML 백업을 복원하거나 레거시 키 형태로 되돌려야 합니다. 보완 쓰기는 자동 백업 파일을 만들지 않으므로 운영자가 마이그레이션 전 YAML을 별도로 보관합니다. YAML 주석 보존 tradeoff: 표준 라이브러리 `PyYAML`은 주석과 일부 서식을 보존하지 못하므로 부팅 보완·마이그레이션·설정 저장 시 주석이 사라질 수 있습니다. 이는 제3자 YAML 의존성(`ruamel.yaml` 등)을 추가하지 않는 결정의 대가이며, 주석이 중요한 운영 메모는 별도 문서에 둡니다.

**격리 원문 로그 파일(`server.logging.content_file`, ADR-046 모듈 구현·부팅 배선 미완료):** 내용 토글이 켜져 있어도 대화 원문은 일반 운영·감사 로그와 물리적으로 분리된 전용 content sink에만 기록합니다. 경로는 `server.logging.content_file`이 우선하고, `null`이면 `server.logging.file`이 설정된 경우 `<server.logging.file>.content`, 운영 로그 파일도 없으면 `./deploy/logs/content.log`를 사용합니다. 기록은 JSON Lines이며 이 파일은 새로 생성하거나 기존 권한을 `0600`으로 보정하고 회전된 파일도 `0600`을 유지합니다. 상대 경로는 서버 작업 디렉터리 기준으로 해석되며 부모 디렉터리 권한 규칙은 `server.logging.file`과 같습니다. 접근은 소유자로 제한하고, 크기 기반 회전(`server.logging.max_bytes`, `server.logging.backup_count`)과 보존 기간(`server.logging.retention_days`)에 따라 보존 한도를 넘은 회전 파일과 보존 기간이 지난 회전 백업(`<content file>.<digits>`)을 삭제합니다. 운영 로그 파일은 이 보존 정리 대상이 아닙니다. 쓰기는 유계 비동기 큐를 사용하며 큐 포화·쓰기 실패는 드롭·실패 건수로 집계합니다. 백업 사본의 삭제는 운영자 백업 정책을 따릅니다. 임시 대화 원문은 이 파일에도 기록하지 않습니다. 경로를 열 수 없으면 서버는 `logging_content_sink_unavailable` 안전 경고(사유 코드와 파일 이름만)를 남기고 원문 파일 기록 없이 계속 기동합니다. 콘텐츠 sink 쓰기 실패는 원문을 운영 로그로 대체하지 않고 `logging.content_sink_failed` 안전 이벤트와 드롭 집계만 남깁니다.

**콘텐츠 sink 부팅 배선 격차(2026-12-31):** `ContentCapturePolicy`, `ContentFileSink`, `open_content_file_sink`, 격리 라우팅과 설정 검증은 구현·단위 테스트되었으나, 현재 운영 부팅 경로(`pda_api.server`·`DynamicAgentWorker`)는 `server.logging.chat_logging` 불리언만 전달하고 `open_content_file_sink`, 나머지 콘텐츠 토글(`log_user_messages`, `log_assistant_responses`, `log_tool_io`, `tool_io_scope`, `log_raw_model_jsonc`, `log_stream_frames`, `log_network_metadata`), `content_file`, `retention_days`를 정책에 주입하지 않습니다. 따라서 운영 부팅에서 `chat_logging: true`의 콘텐츠 sink 저장은 미배선·미검증이며, 기본 OFF 경로와 정책·sink 단위 테스트만 검증되었습니다.

**로깅 정합성 검증 상태(2026-12-31):** `uv run pytest tests/test_logging_*.py -q` → `489 passed, 1 skipped`(Windows 호스트에서 POSIX 권한 비트 검사 1건 skip, 크로스 플랫폼 프록시 테스트로 권한 호출 검증), `uv run pytest tests/test_install_config.py -q` → `88 passed, 1 skipped`(POSIX mode bit 1건 skip), `uv run ruff check apps packages tests` → `All checks passed!`, `uv run ty check packages/logging` → `All checks passed!`. 미검증 항목은 POSIX 호스트의 실제 `0600`/`0700` 권한 비트, PGlite/실제 PostgreSQL 기반 스위트(`tests/node_modules/@electric-sql/pglite` 미설치), 실제 외부 LLM·STT·TTS·Notification Provider, ARM64 이미지·런타임, 실기기·실브라우저, 실제 음성 청취·운영 배포입니다. 상세 기록은 [ADR-046 검증 기록](adrs/ADR-046.md#검증-기록)을 따른다.

**사설 네트워크 허용(`server.allow_private_network`):** 기본값은 `false`이며, 이 경우 Decision Provider 엔드포인트(설치용 YAML로 적용하는 Decision Provider 포함) 등 다른 서버 발 요청은 loopback·사설·링크 로컬 등 비공개 네트워크 주소를 SSRF 방지 정책으로 차단합니다. 운영자가 신뢰하는 사설 엔드포인트를 명시적으로 사용할 때만 `true`로 설정합니다. 이 값을 켜면 해당 서버 발 요청의 사설 주소 차단이 해제되어 SSRF 보호가 약화되므로 신뢰할 수 있는 엔드포인트만 등록하고 외부에 노출하지 않아야 합니다. MCP HTTP endpoint·OAuth2 토큰 URL은 이 설정과 무관하게 소유자가 입력한 사설·루프백 주소를 허용합니다([ADR-043](adrs/ADR-043.md)). Web Push와 알림 채널의 대상 검증은 채널별 `allow_private_network` 설정을 따릅니다.

**MCP HTTP endpoint allowlist 제거와 사설·루프백 주소 신뢰(ADR-039, ADR-043):** MCP HTTP endpoint와 OAuth2 토큰 URL에는 별도 hostname allowlist를 두지 않습니다. HTTPS 형식과 SSRF 목적지 검증을 통과하면 공인 HTTPS 주소는 등록 후 즉시 사용할 수 있고, 사설·루프백 주소는 `server.allow_private_network` 설정 없이 허용됩니다. metadata·link-local·unspecified·multicast·reserved 주소는 계속 차단하고 TLS 인증서 검증·리다이렉트 금지·DNS pinning을 유지합니다. 이전 설치 YAML에 남아 있는 `server.mcp_http_allowlist`는 하위 호환을 위해 읽을 때 무시되고 다음 저장 시 제거됩니다. STDIO `server.mcp_command_allowlist`·`server.mcp_cwd_allowlist`는 유지됩니다.

**MCP 프로토콜 표준과 역프록시 요구사항(ADR-044):** PDA의 MCP 클라이언트·서버는 MCP 2026-07-28 표준을 사용하고 레거시 `initialize` 핸드셰이크 서버와 자동으로 호환합니다. MCP HTTP를 중계하는 역프록시·게이트웨이는 POST 본문과 함께 `MCP-Protocol-Version`, `Mcp-Method`, `Mcp-Name`, `Mcp-Param-*` 헤더와 레거시 `Mcp-Session-Id` 헤더를 전달해야 하며, `Accept` 헤더를 `application/json`과 `text/event-stream` 모두 유지해야 합니다. SSE 응답을 버퍼링하지 않도록 `X-Accel-Buffering: no` 같은 프록시 설정을 적용합니다. 설치 YAML·DB 스키마·마이그레이션 변경은 없습니다.

1. 서버를 지정한 파일로 시작한다. 우선순위는 `--config` 인자 > `PDA_CONFIG_FILE` 환경변수 > 기본값 `deploy/config.yaml`이다.
   ```bash
   uv run --locked python -m pda_api.server --config deploy/config.yaml
   PDA_CONFIG_FILE=/path/to/config.yaml uv run --locked python -m pda_api.server
   ```
2. YAML이 없으면 초기 설정 모드로 기동해 `/setup`에서 서버 연결 정보(PostgreSQL·Redis 개별 필드, origin, timezone)와 파일 저장소(`file_storage`의 `system_file_io` `root_dir` 또는 `s3_compatible`; 선택한 어댑터로 쓰기·읽기·삭제 검증)를 입력받는다. S3 호환 설정은 선택 시에만 해당 필드를 표시하고 `secret_access_key`는 쓰기 전용으로 입력받는다. YAML이 있으면 시작 시 스키마 버전과 필수 항목(`server.postgres_host`, `server.postgres_database`, `server.postgres_username`, canonical HTTPS `origin`, IANA `timezone`, Provider 필수 값)을 검증한다. 소유자가 이미 등록되어 있으면 YAML의 `providers` 항목을 `provider_key` 기준으로 생성·갱신해 런타임 Provider 저장소에 적용한다. Provider 비밀값은 응답·화면·로그에 표시하지 않는다.
3. YAML이 있으나 검증에 실패하면 성공으로 기동하지 않고 0이 아닌 종료 코드와 원인 코드를 남긴다: `config_corrupt`(YAML 손상), `unsupported_schema_version`(지원하지 않는 `schema_version`), `invalid_config`(필수 항목·값 오류), `provider_apply_failed`(Provider 적용 실패). 파일이 없는 경우는 오류로 종료하지 않고 초기 설정 모드로 기동한다.

**전환(기존 `.env` 기동에서 YAML 기동으로):** 전환 전에 현재 설정(특히 PostgreSQL·Redis 연결 필드, `origin`, `timezone`, key ring 경로, Provider 목록)을 확인해 YAML로 준비하거나 마법사로 생성한다. 기존 YAML에 `postgres_dsn`/`redis_url` 문자열이 있으면 `postgres_host` 등 개별 필드로 바꿔야 한다. 서버를 멈추고 위 명령으로 재기동한 뒤 소유자 Passkey 로그인, Provider 설정, 합성 Provider 대화를 검증한다. DB 스키마와 데이터 변환은 없으며 기존 `.env` 파일은 남아 있어도 무시된다.

**롤백:** 서버를 멈추고 직전에 백업한 YAML(또는 이전 버전 설정 파일)을 `--config`/`PDA_CONFIG_FILE`/기본 경로로 지정해 다시 기동한다. DB 스키마 변경이나 데이터 변환은 없다. 재기동 시 YAML의 Provider 값이 저장소의 기존 Provider 항목을 덮어쓰므로, 롤백 전 UI에서 수정한 Provider 설정을 유지하려면 대상 YAML 값을 먼저 갱신한다.

## 4. Illustrative configuration
아래 예시는 장기 목표 구성 예시이며 현재 실행 가능한 설치용 YAML 스키마가 아니다. 현재 스키마(`schema_version`, `server`, `providers`, 선택적 `file_storage`)와 기동 방법은 위 §3과 README를 따른다.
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
# Search & Weather are configured as MCP integrations; Firebase/Push notifications via server configuration YAML.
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
  # Web Push VAPID (RFC 8292): server.vapid_keys_ref / server.vapid_subject in the install YAML
  # vapid_keys_ref: ./deploy/.smoke-secrets/vapid-keys.json (0600, git-excluded; auto-created)
  # vapid_subject: mailto:owner@example.invalid (mailto: or https: only)
watchdog:
  enabled: false # enable in Distributed profile
  heartbeat_interval_seconds: 60
  miss_threshold: 3
```
Not executable config; field names, symbolic IDs/references and sample defaults are subject to schema implementation and validation. User specified Unlimited option and enforce default. LLM model remains selected from supported models; the TTS reference model is the selected research reference, not proof of voice/region availability. No real credentials. Provider quotas can have cost, tokens, requests, audio length etc with units, time window, Soft or Hard; Unlimited uses nullable threshold, provider limits still enforced. Character fallbacks belong to that character's exact versioned voice configuration. Unknown capability is not support; DSP defaults OFF and declarative imports never execute code/plugins.

## 5. Failure modes and continuity
| Failure | Behavior |
|---|---|
| LLM unavailable or limit | rule monitoring and basic alerts continue; queue/backoff; allowed alternate Provider, otherwise explicit degraded chat |
| STT/TTS unavailable | text conversation and explicit degraded state; TTS uses only the character's configured fallback satisfying required features, otherwise text-only; no automatic full-utterance replay after partial audio |
| Character target invalid/unavailable | validate/load before activation; keep previous complete bundle, display failure; never mix old/new appearance/personality/voice |
| PG unavailable | mark DEGRADED_DB, stop primary writes, local SQLite fallback for core state and emergency journal; full history/vector search unavailable. 브라우저 인증·세션 검증·민감 작업은 Fail-closed(503)이며 캐시·인메모리 허용으로 대체하지 않는다([ADR-035](adrs/ADR-035.md), [ADR-036](adrs/ADR-036.md)) |
| Redis unavailable | local queue coordination/polling, durable store, single gateway remains single owner; no duplicate leases. Redis는 인증 권위·필수 캐시가 아니므로 인증 가용성에 영향을 주지 않는다 |
| Both PG/Redis unavailable | minimal emergency mode with local store, policy/auth latestness, reduced device/knowledge features. 자동 인증 해제·브라우저 인증 우회 없음 |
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

Set an AI provider source's queue through `POST /api/v1/providers` or `PATCH /api/v1/providers/{id}` with `{"queue":{"concurrency":2,"buffer_size":10}}`. Omitted settings default to one active request and 20 waiting requests. A partial patch preserves omitted values. Saved limits apply to the API process immediately and to other processes as they read the updated provider. The Gateway still allows one active LLM execution per durable slot.

For a decision provider, set the same `queue` object in its `decision_providers` JSON entry. `DecisionClient.reload_config(path)` updates the registered adapter and keeps its waiting requests.

The authenticated `/api/v1/ops/metrics` endpoint reports AI provider `ai_provider_queue_depth`, `ai_provider_queue_rejected_total`, and `ai_provider_inflight_slots` alongside the decision adapter metrics collected in the API process.
CSI diagnostics distinguish end-to-end first playback, TTS-to-first-playable-audio, playback wait and barge-in-to-stop latency. Track feature application/approximation/omission, fallback, terminal outcomes and usage without text/audio in logs or high-cardinality character IDs as metric labels. Attach character/version/generation to authorized diagnostics/traces only as necessary. A healthy adapter does not establish character quality.

## 8. Backup and recovery
- Emergency snapshot/journal is not full backup. Periodic PG logical/physical backup according to existing infrastructure and tested version, config encrypted export, asset manifests/permitted assets, credential key custody/recovery material separate. SQLite consistent backup via supported API rather than raw copy active DB. Redis transient state reconstructable from durable jobs/outbox. Persistent file storage is also a backup/restore target: the `root_dir` volume for `system_file_io` or the configured S3 bucket and `prefix` for `s3_compatible`.
- Encrypt at rest/in transit, least privileges, offline/offsite backup chosen by operator, integrity checksum, restore-test schedules. Time based retention/Tombstones deletion reapply. Do not restore user-deleted data into active system.
- Restore into isolated environment; verify schema, auth recovery, identity mappings, secrets rotation, data version, index rebuild, job state and no duplicate external execution before switching ingress. Document RPO/RTO and recovery limitations.
- 인증 상태 복원: [ADR-036](adrs/ADR-036.md)의 정규화 인증 저장소와 append-only 폐기 원장을 함께 백업·대조한다. 복원된 폐기 원장의 순번이 알려진 최신 값보다 낮거나 대조할 수 없으면 모든 세션·디바이스 신뢰를 무효화하는 복구 상태(`restore_guard`)로 진입하고, Owner는 기존 Passkey의 최근 UV 인증과 디바이스 재등록을 거쳐야 한다. 이전에 폐기한 세션·디바이스·Credential을 부활시키거나 인증을 우회하지 않는다. 정규화 인증 테이블이 유일 권위이며 기존 `auth_state` JSONB는 `0047` 마이그레이션에서 삭제된다. 삭제 이후 복원은 마이그레이션 전 PostgreSQL 백업으로만 수행한다.
- Configuration export can be redacted; complete encrypted backup only explicit operator action.
- Character configuration packages and full personal-data backups are separate artifacts under the existing backup process. A full backup preserves multiple character IDs/versions, single active selection, shared/character memory scope, provenance, execution records and tombstones. Restore validates 1:1:1 ownership and prevents experience copying or deleted-item resurrection. Default packages contain neither personal memories nor secrets. Validate asset redistribution rights and reference-audio consent separately.

**인증 저장소 0047 마이그레이션(#463, #470):** 기존 `auth_state` JSONB를 정규화 인증 테이블로 옮기는 `0047_migrate_auth_state`(revision `e3a7c9d1f4b6`)를 적용하기 전에 PostgreSQL 전체 백업을 의무적으로 수행한다. 이 마이그레이션은 인증 쓰기를 중지한 유지보수 창에서 실행한다. `upgrade()`는 `migrate_auth_state_to_normalized(op.get_bind(), revision="0047")`로 Owner·Credential·유효 복구 코드·Setup Token을 이관하고, 검증이 끝나면 같은 트랜잭션에서 `auth_state`를 삭제한다. Owner ID, Credential 수·ID·공개키·counter·flags·label·폐기 상태, 복구 코드 해시·만료, Setup Token, 감사 행 수가 이관 전후 일치하지 않으면 트랜잭션이 전체 롤백되고 기존 상태가 보존된다. `0047`의 `downgrade()`는 `RuntimeError`를 발생시키며 `auth_state`를 다시 만들지 않는다. 롤백은 마이그레이션 전 백업 복원으로만 수행하고, 복원 후에는 모든 세션 폐기와 재인증 절차를 따른다. 정규화 인증 테이블이 인증 상태의 유일 권위이며 `auth_state` 호환 기간은 두지 않는다.

### 인증 백업 매니페스트·복원 대조·restore guard 운영 절차 (#485)

1. **백업 전 매니페스트 기록:** PostgreSQL 백업과 같은 시점의 `auth_meta.revocation_high_water`, `schema_version`, `auth_audit` 전체 행 수, `auth_revocation` 원장 전체 행을 백업 산출물과 함께 보관한다. `capture_auth_backup_manifest(tx)`가 같은 스냅샷을 반환한다.
   ```sql
   SELECT schema_version, revocation_high_water, restore_guard_at FROM auth_meta;
   SELECT count(*) FROM auth_audit;
   SELECT id, entity_type, entity_id, revoked_at, reason, actor, trace_id
   FROM auth_revocation ORDER BY id;
   ```
2. **격리 환경 복원 및 대조:** 백업을 격리 환경에 복원하고 스키마 마이그레이션을 맞춘 뒤, 백업 이후의 폐기 원장 항목을 `external_revocations`로 준비해 같은 트랜잭션에서 `verify_and_apply_auth_restore(tx, known_high_water=..., external_revocations=..., expected_audit_count=..., now=..., trace_id=..., actor="operator")`를 실행한다. 원장 완전성이 확인되면 폐기 항목을 멱등 재적용하고 누락된 외부 원장을 `auth_revocation`에 추가하며 `auth_meta.revocation_high_water`를 전진시키고 `auth.restore_verified`를 감사한다.
3. **restore guard 진입 시:** 복원된 `revocation_high_water`가 알려진 값보다 낮고 외부 원장이 이를 보완하지 못하거나, `known_high_water`·원장 완전성을 증명할 수 없거나, `auth_audit` 행 수가 회귀한 경우 함수는 `restore_guard`를 활성화한다. 모든 세션·디바이스·디바이스 키·Challenge·미소비 Setup Token이 무효화되고 `auth.restore_guard_activated`가 감사된다. 기존 Owner와 `passkey_credential` 행은 보존되며 새 Setup Token 발급과 Owner 재생성은 허용되지 않는다.
4. **restore guard 해제:** Owner가 기존 Passkey로 최근 UV 인증을 완료한 뒤에만 `clear_restore_guard_after_uv(tx, owner_id=..., session_id=..., now=..., trace_id=...)`를 호출한다. `session_id`는 필수이며 최근 UV가 신선한(기본 300초) 살아 있는 비복구 Owner 세션이어야 한다. 기존 Owner와 활성 Passkey Credential이 확인되어야 하며 `restore_guard_at`이 지워지고 `auth.restore_guard_cleared`가 감사된다. 이후 Owner는 각 디바이스와 디바이스 키를 정상 UV 등록 절차로 재등록한다.
5. **트래픽 전환 전 확인:** `auth_meta.restore_guard_at`이 NULL인지, `revocation_high_water`가 매니페스트 이상인지, `auth_revocation` 누락 항목과 `auth.restore_verified`·`auth.restore_guard_cleared` 감사 기록을 확인한다. 활성 세션이나 신뢰 디바이스가 예상 밖으로 남아 있지 않은지 점검한 뒤 ingress를 전환한다.

### 영속 디바이스 바인딩 세션 전환 배포 체크리스트 (#487, FR-12.122/FR-12.128)

1. **사전 백업:** PostgreSQL 전체 백업과 같은 시점의 인증 백업 매니페스트(`capture_auth_backup_manifest`: `auth_meta`, `auth_audit` 행 수, `auth_revocation` 원장)를 보관한다. 백업 없이 `0047`을 적용하지 않는다.
2. **유지보수 창:** 인증 쓰기를 중지하고 구버전 API·클라이언트 트래픽을 차단한 상태에서 `0047_migrate_auth_state`(revision `e3a7c9d1f4b6`)를 포함한 마이그레이션을 적용한다. `upgrade`는 `auth_state` 이관·검증·삭제를 같은 트랜잭션으로 수행하고 검증 불일치 시 전체 롤백한다.
3. **마이그레이션 확인:** `auth_state` 테이블이 없고 `alembic_version`이 head이며 Owner·Passkey Credential·유효 복구 코드·Setup Token·기존 `auth_audit`가 보존됐는지 확인한다. `downgrade()`는 실패하므로 실행하지 않는다.
4. **롤백:** 문제가 있으면 `0047` downgrade 대신 마이그레이션 전 PostgreSQL 백업으로 복원한다. 복원 후에는 `verify_and_apply_auth_restore`로 폐기 원장을 대조하고 필요 시 위 restore guard 절차를 따른다.
5. **기존 세션 폐기:** 마이그레이션은 기존 `auth_state` 세션·Challenge·시도 기록을 이관하지 않고 폐기한다. 이전 세션 Cookie는 첫 요청부터 401이며 신뢰 디바이스로 승격되지 않는다.
6. **재로그인·디바이스 등록:** 각 기기에서 기존 Passkey로 한 번 로그인(Level 0)하고 최근 UV Step-up 후 명시적으로 `device-register-options`/`device-register`를 수행해 Level 1 디바이스 바인딩 세션과 Device Key를 등록한다. 기존 Passkey 재등록은 요구하지 않는다.
7. **구클라이언트 차단:** API·도구는 새 클라이언트 계약과 함께 배포한다. Level 1 세션은 `X-PDA-Device-Proof`가 없으면 401 `device_proof_required`로 차단된다. 장기 연결은 단일 사용 `connection-ticket`을 지원하며, 2026-12-31 [ADR-049](adrs/ADR-049.md)에 따라 등록된 신뢰 기기의 쿠키 인증 스트림 연결은 연결 티켓 없이 허용된다(세션 없음·복구·폐기 세션, 폐기·만료 기기는 거부).
8. **전환 후 확인:** Passkey 로그인·UV Step-up·디바이스 등록·Device Proof API 호출·신뢰 기기 쿠키 스트림과 장기 연결 티켓·폐기 전파·복구 코드 복구·민감 경로 Step-up을 실제 서버에서 확인한 뒤 트래픽을 전환한다.

### 감사 기록 보존·무결성·백업 (#41, FR-12.94)

- **보존:** `auth_audit`·`provider_audit`·`tool_audit`·`notification_audit`은 설치 수명 동안 보존하며 자동 삭제·회전하지 않는다. 로그 파일 회전(`server.logging.retention_days`)과 감사 테이블은 별개이며, 감사 행 삭제는 운영 정책상 허용되지 않는다.
- **append-only:** `PUBLIC` 역할에서 UPDATE·DELETE·TRUNCATE 권한을 회수한 상태를 유지한다(`0048_notification_audit_append_only`와 기존 auth/provider/tool audit REVOKE 마이그레이션). 애플리케이션 코드는 감사 테이블에 INSERT와 SELECT만 수행한다.
- **무결성 점검:** 인증된 소유자는 `/settings/operations`의 감사 무결성 카드 또는 `GET /api/v1/ops/audit/integrity`로 네 감사 테이블의 append-only 권한(`can_update`·`can_delete`·`can_truncate`)과 행 수를 확인한다. `append_only`가 `false`이거나 `unavailable`이면 권한 회귀·저장소 장애를 조사한다. 감사 조회·점검 응답은 `Cache-Control: no-store`이며 비밀·원문을 포함하지 않는다.
- **백업:** 감사 테이블은 PostgreSQL 백업에 함께 포함한다. 인증 감사는 기존 `capture_auth_backup_manifest`(같은 시점의 `auth_meta`, `auth_audit` 행 수, `auth_revocation` 원장)와 `verify_and_apply_auth_restore` 대조 절차를 따른다(위 인증 백업 매니페스트 절).

## 9. 운영 점검 및 릴리스
Health endpoints: liveness process alive, readiness needed dependencies/mode availability, authenticated diagnostics detailed. Design probes to avoid restart loop on external outage. Container logs rotate; nonroot/rootfs limits, separate networks, secrets mount, no Docker socket. Pin images; CI multi-arch build, tests, SBOM/scan. Upgrade: backup, verify migration, compatibility drain, apply, smoke, rollback plan; destructive changes require backup and a recovery plan. Public release only anonymized source, no subscription access sharing, AGPL/source offer and asset notices verified.

Before implementing schema changes, map existing persona/avatar/voice and memory scope from the actual implementation branch. Use compatible expansion/backfill/caller migration/contraction as needed; do not infer ambiguous ownership or silently share/copy/delete experience. Normal DB and emergency schema/config versions require separate migration/rollback checks. No migration is run by this documentation change.

Release verification includes NFR-11/12: Korean/mixed-language character improvement in the user's blind listening, a second real engine with the same IR/profile and explicit losses, pilot-confirmed latency thresholds, global character switch/resync and memory isolation, cancellation/failure without old audio/expression or duplicate replay. Mock CI, real provider listening and real-device/ARM64 verification are separate evidence; absent live evidence remains pending. Existing voice-path tickets are reused rather than claimed completed by CSI planning.

## 10. 설정 참조 점검 (#122)

- 서비스 런타임 코드(`apps/api`, `apps/worker`, `packages/*`)는 `.env`를 읽지 않으며, 설정 파일 위치를 지정하는 `PDA_CONFIG_FILE` 외의 환경변수로 설정·비밀값을 조회하거나 덮어쓰지 않는다. 서버는 `--config`/`PDA_CONFIG_FILE`/기본 `deploy/config.yaml`의 YAML만 읽고, Provider 설정은 YAML에서 적용한다.
- `PDA_CHAT_LOGGING`과 `PDA_AUTH_CONFIG` 환경변수 경로는 제거했다. 채팅 로그 설정은 YAML `server.logging.chat_logging`이며 레거시 `server.chat_logging`은 부팅 시 자동 마이그레이션된다. 인증 프로세스 설정 파일은 `--config` 인자로 전달한다.
- 남은 참조는 다음으로 한정한다: 테스트 하네스(Playwright/preview 포트·옵션), 테스트 픽스처(`tests/auth_preview.py`, `tests/chat_fixture.py`의 설정 파일 위치 `PDA_CONFIG_FILE`), 자식 프로세스 실행을 위한 OS 환경(`PATH`, `SystemRoot` 등 `packages/mcp`), 과거 핸드오프·ADR 작업 기록 문서.
- 배포 예제 `deploy/chat-smoke.compose.yml`과 `deploy/wslc_chat_smoke.py`는 `PDA_CONFIG_FILE`로 설정 파일 위치만 지정한다.
