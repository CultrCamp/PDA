# 구현 로드맵 및 완료 기준
v1.0 / 2026-12-19 KST. 단계 번호는 기능 출시 순서이며 상호 의존되는 보안/저장/확장 인터페이스 선행. 일정과 인력은 미확정이므로 예상 기간을 임의 확정하지 않는다.

| 단계 | 핵심 결과 |
|---|---|
| Phase 1 | 웹 아바타·대화·PWA·인증과 기반 구조 |
| Phase 2 | 음성·감정·행동 |
| Phase 3 | 장기 기억·인격·지식 |
| Phase 4 | 서버 감시·알림 |
| Phase 5 | 전문 역할·MCP·개인 비서 |
| Phase 6 | 능동적 행동·멀티모달 |
| Phase 7 | 비상 운영·분산·백업·출시 안정화 |

## Phase 1 — Vertical Slice 및 기반
- 저장소, vendor commit 및 에셋 허가 검증, React/Vite 및 FastAPI 초기화. provider/agent/policy/persistence interface, 실제 스키마 version, durable job/event/outbox 기초. config secret ref, mock adapters.
- Live2D adapter 초기 render/idle/표정 테스트, 텍스트 대화 스트리밍, OpenAI-compatible 중앙 slot, 사용자 대화 컨텍스트. 설정/모델 capability.
- Passkey, 최초 token, 세션 관리 및 복구, OIDC RP(연결 허용 계정, 다중 IdP 설정) 및 CF Access 외부 경로 검증. enforce/disabled 서버 명시 구성. 단일 사용자/인격 제한.
- 기본 PWA install/service worker, 반응형 화면, REST/WS/SSE, Docker Compose 기본, telemetry baseline, Git CI.
**Exit:** 실제 vendor render 또는 사용자 제공 허용 에셋 render; mock + 허용된 OpenAI-compatible 소스 통신, 동시 1요청 테스트, Passkey/OIDC/CF 경로 및 disabled 검증, 기본 PWA 설치·대화 재연결, secrets 없음.

## Phase 2 — 음성/감정
- OpenAI STT/TTS adapters, independent Provider capability and mock, voice selection, VAD/wake-word, PTT/continuous, sentence stream, barge-in ID, AudioWorklet/lip-sync.
- 감정 상태 VAD·Energy/Affection/Familiarity, 검증·감쇠·영속, 캐릭터 표현 mapping, 사용자 강도. 모드별 오디오/화면 fallback.
**Exit:** 세 음성 입력 모드, 발화 중단, late chunk 차단, mic denied, 모바일 활성 상태 및 bg 제한 명시, 감정 delta/범위/재시작 테스트.

## Phase 3 — 기억 및 지식
- 5 기억 계층/6 유형, 캐릭터 1:1:1 묶음 및 단일 활성 실행 (ADR-013), core/persona versions, 원문 TTL/임시, 사용자 CRUD/export/delete, provenance.
- pgvector+FTS hybrid, 영역 ACL, Embedding adapter local/API, 인덱스 버전·증분·충돌.
- 캐릭터 패키지 검증·매핑, 상세 설정, 기억·지식 화면.
**Exit:** TTL 삭제 후 추출 기억 유지, 임시 대화 비지속, cross-area 접근 차단, 캐릭터 고정 ID·기존 경험 보존, memory gold-set 조회·충돌·삭제 검증.

## Phase 4 — 모니터링 및 알림
- Prometheus/Alertmanager, SSH template restricted, Docker/Podman reader, HTTP(S)/TLS/DNS/TCP/ICMP/MQTT, inventory/deps.
- rule engine, incident coalescing/dedup/recovery, 즉시 기본 alert without LLM, AI 요약 및 원인 근거. 서버 dashboard.
- Web Push/VAPID, websocket/inbox, SMTP/Webhook/MQTT 채널, 중요도·quiet/ack/fallback 및 다중 기기.
**Exit:** 오류·복구·연쇄/중복, LLM offline alert, 운영 write deny, SSH escaping/resource scope, ack/retry/deep link 테스트.

## Phase 5 — 전문 에이전트, 개인 비서
- 6 specialist roles + Main, scoped tools/prompt manifests, tool registry, state machine, checkpoints, approval binding/tool audit. MCP STDIO/Streamable HTTP + remote auth.
- CalDAV/VTODO, mail read-only MCP, WebDAV, 웹 검색, weather, MQTT/Matterbridge, schedule/task/reminder, approval & ops UI.
- 우선순위 P0~P6, fairness, quotas and fallback; 필요 시 split job.
**Exit:** 업무·툴 정상 요청, 승인 변조/재사용/권한 누락 차단, 메일 read state 불변, L2 검사, MCP 외부 인젝션 방어, 순서·cancel·retry·idempotency 테스트.

## Phase 6 — 능동성 및 멀티모달
- 규칙 + AI proactive decision, briefing/interest/안부/제안, quiet/caps, user opt-out. 실시간 알림 및 5 UI 모드, Multi-device sync 완성.
- 첨부 문서/PDF/Office/이미지 검증 및 분석, camera/screen explicit activation, client face tracking, frame-only vision.
**Exit:** 알림 제한과 긴급 예외, 불필요한 context 전송 금지, stop and permission revoke, 임시 모드·첨부 TTL, 5 modes/모바일 동작 테스트.

## Phase 7 — 회복력, 운영 및 공개 준비
- PG/Redis 외부 deployment, SQLite encrypted emergency store/actor/journal, mode transition and replay, auth failure handling.
- 외부 VPS heartbeat watchdog/독립 채널, 인터넷 단절 모드, Backup/Restore, config import/export, profile setup, ARM64/AMD64 build/smoke.
- Prometheus/Grafana dashboard, OpenTelemetry, usage/cost soft/hard/unlimited, dead-letter 및 operational UX.
- Private repo 유지 릴리스 검수. 공개 전 source/asset license, source-offer 검토, secret/PII/Git history scan, SBOM, migration/rollback, reproducible setup. 공개 여부는 사용자 결정.
**Exit:** 장애 전환+복구 fault suite, 비상 일치성, no LLM alert, authentication fail-closed, backup restore with tombstone, architecture smoke, provider quotas, documentation, license check.

## 전 단계 공통 DoD
1. 요구사항 IDs/테스트 증거 기록. 실패/미검증 항목을 숨기지 않음.
2. 타입/정적 검사, unit/integration, API/Provider contract, 적용 E2E 통과. 테스트 fixture는 synthetic.
3. 보안 invariant test(권한·secret·인젝션·TTL) 적용. 외부 부작용 없이 테스트.
4. 저장소 변경 및 migration/rollback 검토; 로그와 metric, UX 오류 처리 확인.
5. 버전/라이선스/ARM64 호환 확인. 사용자 승인 없는 live deploy 금지.
6. 실기기/PWA/CF/real API 테스트는 환경 준비 후 별도 수동 검수.

## Epic 검수 매트릭스
| 검수 항목 | 단계 | 관련 FR |
|---|---:|---|
| 단일 사용자, 인증, OIDC, 배포 경계 | 1,7 | 12,26,27 |
| 텍스트 스트림, 구독 slot, 독립 Provider | 1,2,5 | 06,08,09,14 |
| 감정/메모리/지식/외형 | 2,3 | 03,04,10,15,21,22 |
| 서버 L2, 데이터 소스, notification | 4 | 01,07,18 |
| 개인 비서, MCP, approval | 5 | 02,11,16 |
| 능동, 화면, 멀티모달 | 6 | 05,13,17 |
| local failover, observability, launch | 7 | 19,20,23,24,25,26 |

## #11 선행 구현 범위
Phase 2/3의 감정·기억 구현과 독립적으로 캐릭터 구성 등록을 제공한다. FR-03/13/21·NFR-12·ADR-013을 따르며 전환·복제·패키지는 별도다. Phase 전체 완료를 의미하지 않는다. 검증/rollback: issue-11-handoff.md.

## #56 Personality 베이스 선행 범위

현재 캐릭터 등록/조회/대화 경로에 System prompt를 추가하고 성격 말투/System prompt의 사용자 편집·저장을 제공한다. Phase 2/3의 중립 보정·감정/성격 엔진 연동은 #10·#12에 요구사항을 추가하고 이번에는 구현하지 않는다. 기존 등록 LLM의 중립 컨텍스트 사용은 승인되었으나 실제 호출/비용 테스트는 별도 승인 범위에서 수행한다.
