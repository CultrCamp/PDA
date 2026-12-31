# 구현 로드맵 및 완료 기준
v1.1 / 2026-12-21 KST. 단계 번호는 기능 출시 순서이며 상호 의존되는 보안/저장/확장 인터페이스 선행. 일정과 인력은 미확정이므로 예상 기간을 임의 확정하지 않는다.

2026-12-21 사용자 승인으로 [CSI 연구 명세](PDA_CSI_Research_Specification.md)와 ADR-013/014를 반영했다. 이는 계획/요구사항 갱신이며 어느 Phase의 완료도 선언하지 않는다. CSI의 P0~P5는 아래 제품 Phase 및 큐 우선순위 P0~P6와 구별하는 연구 산출물 단계다. 현재 CSI 검증 증거는 공식 문서 조사까지이며 실제 합성·청취·지연·실기기 검증은 pending이다.

| 단계 | 핵심 결과 |
|---|---|
| Phase 1 | 웹 아바타·대화·PWA·인증과 기반 구조 |
| Phase 2 | CSI 음성 표현·감정·행동 |
| Phase 3 | 캐릭터 묶음 관리·장기 기억·인격·지식 |
| Phase 4 | 서버 감시·알림 |
| Phase 5 | 전문 역할·MCP·개인 비서 |
| Phase 6 | 능동적 행동·멀티모달 |
| Phase 7 | 비상 운영·분산·백업·출시 안정화 |

## Phase 1 — Vertical Slice 및 기반
- 저장소, vendor commit 및 에셋 허가 검증, React/Vite 및 FastAPI 초기화. provider/agent/policy/persistence interface, 실제 스키마 version, durable job/event/outbox 기초. config secret ref, mock adapters.
- Live2D adapter 초기 render/idle/표정 테스트, 텍스트 대화 스트리밍, OpenAI-compatible 중앙 slot, 사용자 대화 컨텍스트. 설정/모델 capability.
- Passkey, 최초 token, 세션 관리 및 복구, OIDC RP(연결 허용 계정, 다중 IdP 설정) 및 CF Access 외부 경로 검증. enforce/disabled 서버 명시 구성. 단일 사용자·서버 전체 활성 캐릭터 1개 제한.
- `character_id` 및 구성 버전, Live2D·성격·음성 1:1:1 결합과 공유/캐릭터별 scope 기초. 하나의 초기 캐릭터로 vertical slice를 검증하고 여러 묶음의 생성·전환 UI는 Phase 3에서 완성한다. 동기화된 DATA_MODEL의 계약을 실제 구현 브랜치에 적용할 migration/rollback을 검토한다.
- 기본 PWA install/service worker, 반응형 화면, REST/WS/SSE, Docker Compose 기본, telemetry baseline, Git CI.
**Exit:** 실제 vendor render 또는 사용자 제공 허용 에셋 render; mock + 허용된 OpenAI-compatible 소스 통신, 동시 1요청 테스트, Passkey/OIDC/CF 경로 및 disabled 검증, 기본 PWA 설치·대화 재연결, secrets 없음. 전역 단일 활성 캐릭터와 결합 버전/scope 기초 검증.

## Phase 2 — 음성/감정
- OpenAI STT adapter, 독립 TTS Provider capability/mock, 캐릭터별 음성 선택, VAD/wake-word, PTT/continuous, 문장/자연스러운 구절 스트리밍, barge-in ID, AudioWorklet/lip-sync.
- 감정 상태 VAD·Energy/Affection/Familiarity, 검증·감쇠·영속. 감정 엔진이 모든 상태를 관리하고 Director는 표현만 조정한다. Valence [-1,1], Arousal/Dominance [0,1] 유지. 모드별 오디오/화면 fallback.
- CSI P0~P3: QwenCloud `qwen-audio-3.1-tts-flash` 사양/리전/한국어 음성·기능 조합 확인, Speech IR/스키마, Character Speech Profile, Resolver/Compiler, Qwen 및 Basic Adapter. 고급 표현 활용과 적용/근사/생략 보고. 메타데이터 오류 폴백, 원문 단어 보존, 검증된 지시 템플릿, 상황별 비언어 발성 제한. DSP 기본 OFF. 기존 제공/권한 확보 음성부터 검증하고 복제·음성 설계는 후속 기능으로 둔다.
- CSI P4: 공유 발화 연출 계획과 표현 손실 정보를 사용한 음성/Live2D 재생 클록 동기화. 발화별 캐릭터/설정/매핑 버전 고정, 큐 상한/backpressure, 취소/지연 이벤트 폐기, 일부 재생 후 실패 시 중단·남은 텍스트·중단 표시, 자동 반복 방지.
- CSI P5: 한국어·한영 혼용·숫자·약어에서 같은 음성/문장/감정의 기본 TTS / 캐릭터 기본 표현 / 캐릭터+감정·의도 블라인드 비교. 사용자 본인의 캐릭터성 판단을 핵심으로 정확도·자연스러움·의미 보존 검증. 다른 엔진 1개 이상에 같은 IR/프로파일 적용 및 표현 손실 보고. 응답 전체 첫 음성/TTS 구간/barge-in 정지 지연을 분리 측정하고 파일럿 후 합격 수치 확정.
**Exit:** 세 음성 입력 모드, 발화 중단, late chunk 차단, mic denied, 모바일 활성 상태 및 bg 제한 명시, 감정 delta/범위/재시작 테스트. CSI 스키마/매핑·원문 보존·폴백·취소/장애·중복 재생 방지의 mock/contract 테스트 통과. 실합성/청취 검증에서 SRS NFR-11 충족. 인터페이스만 동작하고 캐릭터성 개선이 없으면 CSI 연구 목표 미달이며, 미실시 실검증은 pending으로 표시한다. 캐릭터 전환의 완전한 검증은 Phase 3에서 수행한다.

## Phase 3 — 기억 및 지식
- 5 기억 계층/6 유형, 복수 캐릭터 묶음 저장·단일 활성, 고정 character ID와 core/성격/Live2D/음성 구성 버전, 원문 TTL/임시, 사용자 CRUD/export/delete, provenance.
- pgvector+FTS hybrid, 영역 ACL, Embedding adapter local/API, 인덱스 버전·증분·충돌.
- 공유 사용자 정보/선호·일정/할 일·개인 지식·인프라 정보와 캐릭터별 성격 변화·감정·관계·자기 기억 분리. 대화·일화의 출처/원래 캐릭터 보존 및 다른 캐릭터 자동 조회 기본 차단. 복제는 설정만 복사하고 경험은 초기화한다. 기존 데이터 소유권을 추측하여 공유/복제하지 않는다.
- 캐릭터 묶음 생성·검증·전환·모든 기기 동기화, 설정 복제와 패키지 가져오기/내보내기, 기억·지식 화면. 전환 대상 사전 로딩/검증 실패 시 기존 묶음 유지, 성공 시 이전 답변·음성·연출 중단 및 지연 이벤트 폐기, 외부 업무 자동 재실행 금지. 일반 설정은 다음 발화부터 적용한다.
- CSI 사용자 설정: 모델 독립 표현 조절/종류별 발성 opt-out, 고급 선언형 매핑·스키마 검증·미리 듣기, 캐릭터별 주/설정된 대체 바인딩 및 미지원 표시. 내보내기에 기억·자격 증명 제외, 권한 확인 자산만 포함하고 나머지는 참조. 설정 가져오기로 임의 코드/플러그인 실행 금지.
**Exit:** TTL 삭제 후 추출 기억 유지, 임시 대화 비지속, cross-area 및 캐릭터별 접근 차단, memory gold-set 조회·충돌·삭제 검증. SRS NFR-12: 1:1:1 결합과 전역 단일 활성, 정상/실패/동시 기기 전환, 설정 버전 고정, 이전 음성/연출 혼입·중복 재생 없음, 전환/모델 업데이트 시 기존 기억 보존, 복제 시 경험 미복사, 패키지 개인정보/자격 증명 제외 검증. NFR-11과 통합하여 CSI 전체 검증.

## Phase 4 — 모니터링 및 알림
- 데이터소스별 독립 MCP(Prometheus/Alertmanager, SSH template restricted·Docker/Podman reader, HTTP(S)/TLS, DNS/TCP/ICMP/MQTT), inventory/deps. 각 MCP는 widget capability로 상태 화면 템플릿/가이드라인 제공.
- rule engine, incident coalescing/dedup/recovery, 즉시 기본 alert without LLM, AI 요약 및 원인 근거. 위젯 엔진 기반 서버 dashboard(ADR-015/016).
- Web Push/VAPID, websocket/inbox, SMTP/Webhook/MQTT 채널, 중요도·quiet/ack/fallback 및 다중 기기.
**Exit:** 오류·복구·연쇄/중복, LLM offline alert, 운영 write deny, SSH escaping/resource scope, ack/retry/deep link 테스트.

## Phase 5 — 전문 에이전트, 개인 비서
- 6 specialist roles + Main, scoped tools/prompt manifests, tool registry, state machine, checkpoints, activation checks/tool audit. 단일 MCP 관리자 + MCP별 widget capability, MCP STDIO/Streamable HTTP + remote auth(ADR-016).
- 데이터소스별 독립 MCP(일정/VTODO, 리마인더, 메일 read-only, 문서/WebDAV, 검색·날씨, 스마트홈, Knowledge Base), 위젯 엔진·structured content parts 응답(ADR-015), execution results & ops UI.
- 우선순위 P0~P6, fairness, quotas and fallback; 필요 시 split job.
**Exit:** 업무·툴 정상 요청, 인수 변조/중복 실행/권한 누락 차단, 메일 read state 불변, L2 검사, MCP 외부 인젝션 방어, 순서·cancel·retry·idempotency 테스트.

## Phase 6 — 능동성 및 멀티모달
- 규칙 + AI proactive decision, briefing/interest/안부/제안, quiet/caps, user opt-out. 실시간 알림 및 `Normal`/`SFW` 화면 모드(ADR-019), Multi-device sync 완성.
- 첨부 문서/PDF/Office/이미지 검증 및 분석, camera/screen explicit activation, client face tracking, frame-only vision.
**Exit:** 알림 제한과 긴급 예외, 불필요한 context 전송 금지, stop and permission revoke, 임시 모드·첨부 TTL, `Normal`/`SFW` 모드/모바일 동작 테스트.

## Phase 7 — 회복력, 운영 및 공개 준비
- PG/Redis 외부 deployment, SQLite encrypted emergency store/actor/journal, mode transition and replay, auth failure handling.
- 외부 VPS heartbeat watchdog/독립 채널, 인터넷 단절 모드, Backup/Restore, config import/export, profile setup, ARM64/AMD64 build/smoke.
- Prometheus/Grafana dashboard, OpenTelemetry, usage/cost soft/hard/unlimited, dead-letter 및 operational UX.
- Private repo 유지 릴리스 검증. 공개 전 source/asset license, source-offer 검토, secret/PII/Git history scan, SBOM, migration/rollback, reproducible setup. 공개 여부는 사용자 결정.
**Exit:** 장애 전환+복구 fault suite, 비상 일치성, no LLM alert, authentication fail-closed, backup restore with tombstone, architecture smoke, provider quotas, documentation, license check.

## 전 단계 공통 DoD
1. 요구사항 IDs/테스트 증거 기록. 실패/미검증 항목을 숨기지 않음.
2. 타입/정적 검사, unit/integration, API/Provider contract, 적용 E2E 통과. 테스트 fixture는 synthetic.
3. 보안 invariant test(권한·secret·인젝션·TTL) 적용. 외부 부작용 없이 테스트.
4. 저장소 변경 및 migration/rollback 검토; 로그와 metric, UX 오류 처리 확인.
5. 버전/라이선스/ARM64 호환 확인. 문서·구현 작업만으로 live deploy를 수행하지 않는다.
6. 실기기/PWA/CF/real API 테스트는 환경 준비 후 별도 수동 검증.

## Epic 검증 매트릭스
| 검증 항목 | 단계 | 관련 FR |
|---|---:|---|
| 단일 사용자, 인증, OIDC, 배포 경계 | 1,7 | 12,26,27 |
| 텍스트 스트림, 구독 slot, 독립 Provider | 1,2,5 | 06,08,09,14 |
| 감정/메모리/지식/외형 | 2,3 | 03,04,10,15,21,22 |
| CSI 캐릭터 표현·교차 엔진·청취/지연 검증 (NFR-11) | 2,3 | 03,04,06,13,15,21,23 |
| 캐릭터 1:1:1 결합·전역 전환·기억 경계 (NFR-12) | 1,2,3 | 03,04,10,13,15,21,22 |
| 서버 L2, 데이터 소스, notification | 4 | 01,07,18 |
| 개인 비서, MCP, 실행 결과 | 5 | 02,11,16 |
| 능동, 화면, 멀티모달 | 6 | 05,13,17 |
| local failover, observability, launch | 7 | 19,20,23,24,25,26 |

## #11 선행 구현 범위
Phase 2/3의 감정·기억 구현과 독립적으로 캐릭터 구성 등록을 제공한다. FR-03/13/21·NFR-12·ADR-013을 따르며 전환·복제·패키지는 별도다. Phase 전체 완료를 의미하지 않는다. 검증/rollback: issue-11-handoff.md.
현재 캐릭터 등록/조회/대화 경로에 캐릭터 카드(저장 필드 `system_prompt`)를 추가하고 성격 말투/캐릭터 카드의 사용자 편집·저장을 제공한다. 캐릭터 카드 내용을 기반으로 기존 등록 LLM의 중립 컨텍스트가 성격 말투 입력을 채우는 기능을 제공하며, 말하기 스타일 채우기는 provider별 적용 방법 연구가 완료될 때까지 비활성화한다(ADR-020, #87). Phase 2/3의 중립 보정·감정/성격 엔진 연동은 #10·#12에 요구사항을 추가하고 이번에는 구현하지 않는다. 기존 등록 LLM의 중립 컨텍스트 사용은 확정되었으며 실제 호출/비용 테스트는 사용자가 지정한 테스트 범위에서 수행한다.

## #56 Personality 베이스 선행 범위

## 2026-12-21 문서 변경 검증 기록

- 변경: CSI 인터뷰 Q1~Q38 및 최종 승인 반영. FR-03/04/06/08/10/13/15/21/22/23, NFR-11/12, ADR-013/014와 연결한다.
- 변경 범위: 연구 명세·SRS·ADR·본 ROADMAP. 다른 분야 문서/코드/DB는 이번 변경에 포함하지 않는다.
- 검증: `git diff --check` 통과. PowerShell here-string을 `node`에 전달한 문서 검사에서 4문서의 상대 링크/앵커 8개, JSON 예제 1개와 VAD 범위, Q1~Q38 누락/중복, 코드 fence·공백·충돌 마커·과거 규범 문구 검사 통과. 네 문서의 결정 정합성을 수동 검토했다. 런타임 테스트 결과를 뜻하지 않는다.
- migration/rollback: 실행된 DB/config migration 없음. 문서 변경은 해당 diff를 되돌려 롤백 가능하며, 신규 데이터 모델 구현 전 별도 migration/rollback 검토가 필요하다.
- 미검증: 실제 제공자 기능 조합·합성 품질·교차 엔진·음성 유사성·청취 개선·지연 수치·실기기/ARM64. 어느 Phase도 완료로 변경하지 않는다.
- 다음 과제(최초 기록): 관련 분야 문서 동기화는 아래 후속 기록에서 완료했다. CSI P0에서 실제 계정·리전별 지원표와 비용을 확인한다. 실제 API 테스트는 제공된 자격 증명과 사용자가 지정한 테스트 범위에서만 수행한다.

### 관련 명세 동기화 후속 기록

- 사용자 추가 승인에 따라 DATA_MODEL/AGENT_SPEC/IA/SECURITY/DEPLOYMENT, AGENTS 및 도메인 지침을 동일한 캐릭터/CSI 계약으로 갱신했다. 기존 다른 승인 결정의 번호와 충돌하지 않도록 신규 ADR은 013/014로 배정했다.
- GitHub 기존 음성(#8)/감정(#10)/기억(#12~14) 기반을 재사용하고 새 기능은 데모/검증 가능한 수직 슬라이스로 분할한다. 기존 #11을 자유 외형 교체 대신 최소 캐릭터 결합 등록/조회로 재작성하고, 그 범위에 불필요한 #10 blocker를 제거하는 안을 준비했다. 기존 #11의 전환/복제/패키지 범위는 신규 티켓으로 분리한다. 부모/자식 없는 독립 이슈임을 확인했으며 #11→#12→#13→#14 및 #37→#38→#40의 실제 관계를 검토해 전이적 blocker 중복을 피한다. 승인 후 ready-for-agent 라벨과 네이티브 blocking 관계로 게시한다. 승인 전 신규 이슈를 발행하거나 기존 이슈를 변경하지 않는다.
- 문서 동기화만으로 실제 구현 계약·정상/비상 schema·롤백을 완료 처리하지 않는다. 다음은 실제 구현 브랜치의 데이터 매핑/호환 이행, CSI P0 근거표·파일럿 및 실검증이다. 어느 Phase의 exit도 변경하지 않는다.
- 검증 결과: `git diff --check` 통과. PowerShell here-string → `node`로 11문서·상대 링크/앵커 37개·JSON 예제 2개/VAD·표 30개·Q1~Q38·ADR ID/과거 규범을 검사해 통과했다. 티켓 초안 12건의 형식/작업 수·의존성 비순환을 검사했으며 GitHub 조회만 수행했다. 런타임/외부 API 테스트·DB/config migration은 없고 문서 diff로 롤백 가능하다.
- 게시 결과(후속 승인): [#11](https://github.com/CultrCamp/PDA/issues/11)을 최소 캐릭터 결합 등록/조회로 갱신하고 기존 #10 blocker를 제거했다. 신규 [#45](https://github.com/CultrCamp/PDA/issues/45)~[#55](https://github.com/CultrCamp/PDA/issues/55) 11건을 생성했다. 12건의 ready-for-agent·네이티브 blocked-by·제목/본문·OPEN 및 독립 이슈 상태를 재조회해 승인안과 대조했다. 전체 번호/직접 의존성은 [CSI 게시 결과](PDA_CSI_Research_Specification.md#214-승인된-티켓-게시-결과)에 기록한다. 기존 부모/다른 이슈는 변경하지 않았고 구현/실검증 완료를 선언하지 않는다. 문서 diff 롤백은 외부 이슈를 자동 롤백하지 않는다.

### 2026-12-22 위젯 엔진·데이터소스 MCP 변경 기록

- 변경: 데이터소스별 독립 MCP, 단일 MCP 관리자 + `widget_enabled` capability, 위젯 엔진(structured content parts, Jinja2 샌드박스 렌더, 가이드라인/모델 생성 경로)을 ADR-015/016으로 추가하고 SRS/AGENT_SPEC/IA/DATA_MODEL/SECURITY/ROADMAP를 동기화했다.
- 이슈: #17~19, #22~29 9건을 ADR-015/016 링크 코멘트와 함께 닫고, [#58](https://github.com/CultrCamp/PDA/issues/58) MCP 관리자·widget capability, [#59](https://github.com/CultrCamp/PDA/issues/59) structured 응답·위젯 엔진, [#60](https://github.com/CultrCamp/PDA/issues/60) 데이터소스별 독립 MCP 어댑터, [#61](https://github.com/CultrCamp/PDA/issues/61) 필요한 MCP 목록 이슈를 생성했다. #15·16은 이미 닫혀 있다.
- 검증 범위: 문서 변경이며 런타임/DB migration과 위젯/보안 테스트 실행은 포함하지 않는다. 실제 구현·검증은 신규 이슈에서 수행한다.
- 롤백: 문서 diff 되돌리기로 가능하며 GitHub 이슈 닫기/생성은 자동 롤백되지 않는다.

## 운영 원칙 동기화 (2026-12-22)

종류를 불문하고 등록·설정·활성화 후 즉시 사용·테스트한다. 사용자 직접 조작과 시스템·모델의 능동 작업에 별도 운영 확인 단계를 두지 않는다. 현행 계약은 ADR-017과 SRS FR-16이며, 과거 기록의 확인 대기 조건은 적용하지 않는다. 코드·DB·API의 기존 차단 경로 이행은 아직 완료되지 않았다.

- 변경 범위: FR-02/06/11/13/16/21, NFR-05, ADR-006/013/014/015/016/017. SRS·보안·화면·에이전트·데이터·배포·CSI·자산 명세와 관련 인계 문서를 동기화했다. 승인 화면·API·이벤트·상태·음성 바인딩 확인 조건을 설계 계약에서 제거했다.
- 검증: `git diff --check` 통과. 변경한 Markdown 21개의 로컬 링크·앵커 신규 오류, 코드 fence, JSON 예제 2개, 충돌 마커와 이전 운영 확인 상태 식별자를 임시 Python 검사로 확인했다. 새 정책 문장은 한국어 윤문 light 경로의 의미·구조 검사도 통과했다. 애플리케이션 코드는 변경하지 않아 실행 테스트는 수행하지 않았다.
- Migration/rollback: DB·설정·프로세스 변경 없음. 문서 diff를 되돌려 롤백할 수 있다.
- 미완료 및 다음 과제: 기존 런타임의 확인 토큰·상태·차단 경로와 정상/비상 schema의 호환 이행, 회귀 검증은 별도 구현이 필요하다. 문서 변경으로 제품 Phase나 관련 기능 이슈를 완료 처리하지 않는다.
- develop 병합 충돌 해결: 공식 명칭 `캐릭터 카드`, 호환 저장 필드 `system_prompt`, 중립 모델의 성격 말투·말하기 스타일 입력 채우기 설명을 보존했다. 새 인계 문서의 확인 대기 조건도 제거했다. 최신 develop 대비 변경은 Markdown 22개이며 애플리케이션 코드는 동일하다. 문서 링크·앵커·fence·JSON 예제·충돌 마커·이전 운영 확인 상태 식별자·개인정보 검사를 통과했다.

## 2026-12-27~29 변경 및 검증 기록

- 범위: ADR-033(서버 전역 IANA 타임존)과 #223(대화 이력 날짜 그룹·기간 필터의 서버 타임존 경계), ADR-038·US-14(WidgetRail 전용 위젯 표시와 placement 제거), US-15(메일 MCP 설정·추가와 다중 활성화), US-16(첨부 동의 체크박스 제거와 파일 선택 즉시 첨부), #371(`server.log_file` 설정과 슬롯 조회 로그·연결 폭주 수정), Alembic 마이그레이션 `0036_chat_submission_receipt`, `0037_chat_submission_tombstone`, `0038_drop_widget_placement`, `0039_chat_outbox_stream_seq`, `0040_memory_encryption`을 기록한다.
- 검증 근거: ADR-038에 기록된 2026-12-28 프론트엔드 단위·타입·린트·빌드·E2E 및 위젯·마이그레이션 Python 테스트 결과, #223의 API 경계·실제 서버 기반 Playwright E2E 검증, `tests/test_migrations.py`의 0036~0040 업그레이드·다운그레이드 왕복을 따른다. 이 기록은 각 Phase의 exit criteria 충족이나 완료 선언을 뜻하지 않는다.
- 보안/리뷰 후속: #385는 POSIX에서 `server.log_file`과 부모 디렉터리를 `0600`/`0700`으로 생성·보정하고 Windows ACL 한계를 테스트에서 제외한다. #404는 `server.log_max_bytes`·`server.log_backup_count` 크기 기반 회전·보존 정책과 운영 문서를 추가한다. 검증은 `uv run --offline pytest tests/test_server_logging.py tests/test_server_env.py -q`(18 passed, Windows에서 POSIX 권한 테스트 2 skipped), `uv run --offline ruff check apps/api/src/pda_api/server.py packages/persistence/src/pda_persistence/env_config.py tests/test_server_logging.py tests/test_server_env.py`, `uv run --offline ty check apps/api/src/pda_api/server.py packages/persistence/src/pda_persistence/env_config.py` 결과를 따른다. 실제 POSIX 권한과 Windows ACL은 별도 환경에서 확인해야 한다.
- 갱신 정책: ROADMAP은 기능·설계·마이그레이션·보안 변경이 통합 브랜치에 반영될 때 변경 범위, 검증 명령·결과, 미검증 항목을 해당 날짜 절에 기록한다. Phase 완료 표시는 exit criteria의 검증 증거가 확보될 때만 갱신한다.

## 2026-12-29~30 변경 및 검증 기록

- 범위: ADR-042(FR-06/11/13, NFR-05/10/13)와 [MCP 스키마 검증과 중립 모델 위젯 매칭 스펙](mcp-schema-widget-spec.md), US-20. MCP 도구 `inputSchema`/`outputSchema` 저장·검증, 모델 호출 인수 검증, `outputSchema` 출력 검증, `outputSchema` 기반 중립 모델 Jinja2 위젯 템플릿 생성·도구 1:1 매칭·검증된 출력의 자동 렌더, 매칭 위젯 없음 시 불신 데이터 처리, `widget_enabled` 옵션·컬럼 제거와 등록·업데이트 시 위젯 지원 자동 판단을 구현하고 FR-06/11, AGENT_SPEC, DATA_MODEL, SECURITY, IA, ADR-015/016/042를 동기화했다.
- 마이그레이션: Alembic `0043_mcp_tool_schema_widget_match`(revision `f2c8b6a4d9e1`)가 `integration_tool.input_schema`·`output_schema`, `widget_registry.tool_name`·`origin`·`schema_fingerprint`와 제약·unique를 추가하고 `integration.widget_enabled` 컬럼을 제거한다. downgrade는 컬럼·제약을 되돌리고 `widget_enabled`를 기본값 `false`로 되살린다. 기준 스키마 fixture를 갱신했다.
- 검증 근거(실행): `uv run --offline pytest -q` → 2654 passed, 10 skipped. `tests/test_tool_schema.py`, `tests/test_tool_widget_generation.py`, `tests/test_mcp_schema_widgets.py` 신규 seam 테스트와 `tests/test_migrations.py`의 0043 업그레이드·다운그레이드 왕복 포함. `ruff`·`ty` 대상 파일 통과. 웹 `npm --prefix apps/web run test` 380 passed, `typecheck`·`lint`·`build` 통과, 실제 서버 기반 브라우저 E2E `npm --prefix apps/web run test:e2e:integrations` 1 passed. 세부 명령·결과는 [작업 기록](work-orders/mcp-schema-widget/README.md)을 따른다.
- 코드리뷰 후속(2026-12-30): `develop` 기반 기능 브랜치로 연결, 중립 위젯 생성 `ToolAudit` 기록, `tool_schema_invalid` 직접 호출 거부, 스키마 지원 키워드 허용 목록, 엄격 JSON 파싱, Provider store·단일 슬롯 테스트, API 계약 필드 검증, 출력 검증 래퍼 통합·`mcp_arguments` 명명 정리, 화면 증거 스크린샷을 작업 기록에 반영했다.
- 미검증·한계: 실제 유료 LLM·실제 외부 MCP 연동 테스트와 ARM64·컨테이너 검증은 실행하지 않았다. 이 기록은 어느 Phase의 exit criteria 충족이나 완료 선언을 뜻하지 않는다.
- 범위(2026-12-30, `@to-spec` 문서 변경): ADR-043(FR-11/16)과 [MCP HTTP 사설·루프백 주소 허용 스펙](mcp-private-network-trust-spec.md), US-23. 소유자가 직접 입력한 MCP HTTP endpoint·OAuth2 토큰 URL의 사설·루프백 주소를 `server.allow_private_network` 설정 없이 허용하고, HTTPS·TLS 인증서 검증·리다이렉트 금지·DNS pinning·metadata/link-local 차단은 유지하는 설계를 기록했다. FR-11, ADR-030/039, SECURITY, IA, DEPLOYMENT, README, US-17, MCP HTTP endpoint allowlist 제거 스펙을 동기화했다. `to-spec` 규칙에 따라 GitHub 이슈는 만들지 않았고 런타임 코드·테스트·마이그레이션은 변경하지 않았다. 구현·검증은 별도 작업에서 수행한다.
- 구현·검증(2026-12-30): MCP HTTP transport·OAuth2 토큰 요청의 목적지 검증을 `validate_mcp_destination` helper로 통합해 HTTPS를 강제하고 `SafeDestinationValidator.validate_url(..., allow_private_network=True)`로 사설·루프백·CGNAT를 허용하되 metadata·link-local·unspecified·multicast·reserved·Teredo 차단과 DNS pinning을 유지했다. `StreamableHttpTransport`, `build_transport`, `MCPManager`, MCP OAuth2 토큰 함수와 API 서버 MCP 배선에서 `allow_private_network` 옵션을 제거했고 Decision Provider·Provider 설정은 유지했다. 기존 transport·manager·API·서버 배선 테스트를 새 정책으로 갱신하고 README-KR·ADR-043·스펙·US-23을 동기화했다. 코드리뷰 후속으로 TLS `verify` 비활성화 없음 단언, `server.allow_private_network` YAML 로더 왕복 테스트, manager 수정·도구 호출 및 API PATCH 테스트, 허용 포트 loopback E2E(`https://127.0.0.2/mcp`), 테스트 helper 중복 정리, 문서 윤문·검증 기록 보강을 반영했다. 검증: 관련 Python 17개 파일 `uv run --offline pytest -q` → 263 passed, 3 skipped, repo-wide `uv run --locked ruff check apps/api apps/worker packages tests deploy` 통과, `uv run --offline ty check packages/mcp/src/pda_mcp apps/api/src/pda_api/server.py` 통과(repo-wide `ty check`는 기존 테스트 기준선 진단 139건), 웹 `npm --prefix apps/web run test` 382 passed·`typecheck`·`lint` 통과, 실제 서버 기반 `npm --prefix apps/web run test:e2e:integrations` 1 passed, 변경 Markdown 20개 상대 링크 누락 0건·ADR 43개·US 21개 일치, OpenGrep 인라인 스캔에서 의도된 helper 1건 외 `follow_redirects=True`·`verify=False` 없음. 실제 사설 LAN MCP·OAuth2 IdP·TLS 인증서 대상, 전체 Python 스위트, ARM64·컨테이너 검증은 미실행이다. 세부 기록과 다음 과제는 [작업 기록](work-orders/mcp-private-network-trust/README.md)을 따른다.
- 범위(2026-12-30, `@to-spec` 문서 변경): ADR-044(FR-11)와 [MCP 2026-07-28 표준 프로토콜 구현 스펙](mcp-protocol-standard-spec.md), US-24. MCP 클라이언트·서버의 2026-07-28 표준(JSON-RPC 2.0, 요청별 `_meta`, `server/discover`, Streamable HTTP 헤더·JSON/SSE, STDIO 줄 구분, `resultType`, 페이지네이션·캐싱, `content`·`structuredContent`·`isError`, `input_required` 비재시도)과 레거시 `initialize` 폴백을 기록했다. FR-11, SECURITY, IA, DEPLOYMENT, README/README-KR, ADR-042/043, MCP 사설·루프백 스펙, MCP 스키마·위젯 스펙, 메일 MCP 설정 스펙을 동기화했다. `to-spec` 규칙에 따라 GitHub 이슈는 만들지 않았고 런타임 코드·테스트·마이그레이션은 변경하지 않았다. 구현·검증은 별도 작업에서 수행한다.
- 구현·검증(2026-12-30, #437·#438~#447): MCP 2026-07-28 표준 클라이언트·서버와 레거시 `initialize` 폴백을 `protocol.py`·`stdio.py`·`transports.py`·`manager.py`·`registry.py`·`catalog.py`·`pda_security`·`specialist/tools.py`·번들·소스 서버·워커에 구현하고, FastMCP 4.2.11 기반 `pda-mail-mcp`의 STDIO·Streamable HTTP 최신/레거시 상호운용을 확인했다(`packages/mail-mcp` 변경 없음). 검증: MCP·번들·소스·메일·채팅·설치·마이그레이션 표적 28개 스위트 `uv run --offline pytest -q` → 578 passed, 3 skipped, repo-wide `ruff check`·대상 `ty check` 통과, 웹 `npm --prefix apps/web run test` 387 passed, OpenGrep 보안 스캔(4개 파일·342개 규칙) 실제 취약점 0건(`0o700` chmod 경고 1건 오탐). 실제 외부 MCP 서비스·ARM64·컨테이너 콜드 설치·`apps/web/e2e/integrations.spec.ts` Playwright E2E는 미실행이다. DB 스키마·Alembic·YAML 변경은 없어 롤백은 코드 되돌리기로 가능하다. 세부 기록과 다음 과제는 [작업 기록](work-orders/mcp-protocol-standard/README.md)을 따른다.

## 2026-12-30 음성 어시스턴트 모드

- 변경 범위: 화면 모드에 `음성 어시스턴트`(`voice`)를 추가해 Companion 레이아웃·Live2D·TTS·PTT를 유지하면서 `ChatComposer`에 PTT만 남기고 텍스트·첨부·카메라·화면 공유·전송 입력을 제거했다. 모드 전환 시 대기 첨부를 비우고 활성 캡처를 중지하며, 이 모드의 요청은 기존 `normal`로 전달한다. [음성 어시스턴트 모드 스펙](voice-assistant-mode-spec.md), [US-21](user_story/US-21.md), [ADR-019](adrs/ADR-019.md) 추가 승인, [FR-13](srs/FR-13.md)·[FR-06](srs/FR-06.md), [IA](IA.md), [채팅 화면 디자인 스펙](design/specs/chat.md), [SRS](SRS.md)·[SRS 목록](srs/README.md)을 갱신했다.
- 구현: `apps/web/src/devicePrefs.ts`(모드 저장·폴백·`isSpeechEnabledMode`/`isVoiceMode`/`toServerChatMode` 헬퍼), `VoiceControls.tsx`(모드별 안내·STT 미지원 안내·서버 `normal` 매핑), `voice.ts`·`speechPerformance.ts`(음성 어시스턴트 모드 실패 안내), `ChatComposer.tsx`(PTT 전용 컴포저), `ui/shell.tsx`(`ChatTopBar` 3모드 전환), `App.tsx`(비-SFW TTS·캡처/첨부 제한·전환 중 첨부 업로드 폐기), `style.css`(PTT 전용 컴포저), 웹 단위·E2E 테스트.
- 검증: `npm test` 387 passed, `npm run typecheck` 통과, `npm run lint` 통과, `npm run build` 통과. 실제 서버 기반 `npx playwright test e2e/sfw-and-viewport.spec.ts` 4 passed(음성 어시스턴트 모드 데스크톱·폴더블·모바일 뷰포트와 전환 중 첨부 업로드 폐기 포함), `npm run test:e2e:voice` 2 passed(기존 PTT/TTS/SFW 흐름과 음성 어시스턴트 PTT 포함). 문서 링크·목록 검사는 603개 링크 0 broken, US 21/21·ADR 42/42 일치. 화면 증거는 `apps/web/test-results/voice-assistant-mode.png`, `apps/web/test-results/voice-assistant-mode-fold.png`, `apps/web/test-results/voice-assistant-mode-mobile.png`.
- Migration/rollback: DB·설정·프로세스 migration 없음. 코드·문서 diff를 되돌려 롤백할 수 있다.
- 미검증: Penpot MCP 세션이 연결되지 않아 `PDA` 정적 시안·컴포넌트 갱신과 디자인 정합성 대조는 수행하지 못했다. 실제 마이크·실기기·실제 TTS Provider 음성 품질은 검증하지 않았고, E2E는 스크립트 Provider와 Playwright 뷰포트 기준이다. 어느 Phase의 exit criteria도 변경하지 않는다.
- 다음 과제: Penpot `ChatTopBar`/`ChatComposer`의 음성 어시스턴트 상태 정적 시안 반영과 실제 기기 마이크 권한·STT 미지원 흐름 수동 확인.

## 2026-12-30 MCP OAuth2 자동 설정과 CIMD

- 변경 범위: `MCP HTTP 인증`을 기본 접힘 아코디언으로 바꾸고 OAuth2 항목(인증 흐름, 인증 URL, 토큰 URL, 클라이언트 ID, 권한 범위, 비밀값)을 선택 입력으로 전환했다. OAuth2 필드가 비어 있으면 서버가 Protected Resource Metadata·Authorization Server Metadata를 자동 검색하고 사전 등록 Client ID → CIMD → Dynamic Client Registration 순으로 클라이언트를 확보한다. Authorization Code는 PKCE·RFC 8707 `resource`·콜백 `iss` 검증을 적용한다. OAuth2 외 인증 방식의 필수 입력 검증과 인증 방식 자동 추론은 변경하지 않았다. [MCP OAuth2 자동 설정과 CIMD 스펙](mcp-oauth-auto-discovery-spec.md), [US-22](user_story/US-22.md), [ADR-030](adrs/ADR-030.md) 후속 결정, [FR-11](srs/FR-11.md), [IA](IA.md), [DATA_MODEL](DATA_MODEL.md), [SECURITY](SECURITY.md)을 갱신했다.
- 구현: `MCPServerAuthFields` 아코디언과 OAuth2 선택 입력 UI, MCP OAuth 검색·CIMD·DCR 모듈, MCP 관리자 자동 설정과 issuer 검증, 공개 CIMD 메타데이터 경로, OAuth2 `resource` 파라미터, 오류 코드와 한국어 안내.
- 검증: `uv run --locked pytest -q` → 2677 passed, 10 skipped. 최종 CIMD 조기 설정 보정 후 `tests/test_mcp_api.py`, `tests/test_mcp_manager.py`, `tests/test_mcp_transports.py`, `tests/test_mcp_oauth_discovery.py` → 104 passed. `uv run --locked ruff check` 변경 파일 통과, `uv run --locked ty check` 변경 프로덕션 파일 통과. 웹 `npm test` 387 passed, `npm run typecheck`·`npm run lint`·`npm run build` 통과. 실제 서버 기반 `npm run test:e2e:integrations` 1 passed. 화면 증거는 `apps/web/test-results/integrations-auth-collapsed.png`, `apps/web/test-results/integrations-auth-expanded.png`. 전체 `ruff format --check`는 이번 변경과 무관한 기존 파일 6개에서 실패한다.
- Migration/rollback: DB 스키마·마이그레이션·설정 파일 변경 없음. 코드·문서 diff를 되돌려 롤백할 수 있다. 기존 통합의 저장된 OAuth2 값은 유지된다.
- 미검증: 실제 외부 MCP 서버·IdP 대상 OAuth2 검색·CIMD·토큰 발급 검증과 ARM64·컨테이너 검증은 실행하지 않았다. 테스트는 합성 HTTP 전송·로컬 API·웹 단위 기준이다.
- 다음 과제: 실제 공개 MCP 서버와 CIMD 지원 Authorization Server 대상 통합 검증.

## 2026-12-31 영속 디바이스 바인딩 세션 인증 (#460)

- 범위: #460의 영속 디바이스 바인딩 세션 인증(FR-12.122, FR-12.128, V1~V30) 전환·전체 흐름 통합 검증(#487)을 기록한다. `tests/test_auth_end_to_end_transition.py`가 PGlite 기반 실제 PostgreSQL에서 0045 `auth_state` → 0046 전환·`auth_state` 삭제·0046 downgrade 거부·Owner/Passkey/복구 코드/감사 보존, 기존 세션 Cookie 즉시 401, 기존 Passkey 로그인·UV Step-up·디바이스 등록, 구클라이언트 Device Proof/연결 티켓 차단, Level 1 유휴·절대 만료와 클라이언트 재시작 후 무로그인 재발급, 연결 티켓 기반 WS/SSE 폐기 전파, 민감 경로 Step-up, 원자적 복구, 백업 매니페스트·restore guard·UV 기반 해제를 검증했다.
- 검증 결과: `uv run --locked pytest -q tests/test_auth_end_to_end_transition.py` → 2 passed. `uv run --locked ruff check tests/test_auth_end_to_end_transition.py` 및 `uv run --locked ty check tests/test_auth_end_to_end_transition.py` 통과. 실제 서버 기반 Playwright 인증 E2E `npm --prefix apps/web run test:e2e:auth`는 2건 모두 실패했다. 관측된 실패는 9444 포트가 사용 중일 때 `pda_api.server exited early with code 3`(`address in use (errno 10048)`), 9444가 비어 있을 때는 `pda_api.server did not become ready: <urlopen error timed out>`이다. 하네스(`tests/capture_e2e_server.py`)는 origin에 랜덤 포트를 배정하지만 현재 `pda_api.server._listen_address`는 origin 포트를 무시하고 9444에 고정 바인딩하므로(커밋 `b0cf2e7`), 이 E2E는 9444 포트가 비어 있어도 origin 불일치로 대기 시간 초과가 된다. 서버/하네스 수정은 이번 #487 작업 범위 밖이다.
- Exit criteria 상태: V1~V30 중 전환·세션 수명·구클라이언트 차단·폐기 전파·복구·백업/restore guard 항목은 `tests/test_auth_end_to_end_transition.py`의 실제 PostgreSQL(PGlite) 통합 테스트 증거를 확보했다. 실제 브라우저/PWA 인증 E2E(현재 서버 고정 포트 회귀), ARM64 실기기, 독립 PostgreSQL·컨테이너 배포 검증은 미확보이므로 #460이나 어느 Phase의 exit criteria 완료를 선언하지 않는다.
- V1~V30 추적표 (`docs/design/specs/auth-architecture.md` §20.4 정의 기준):

| ID | 검증 항목 | 상태 | 검증 증거 / 미검증 사유 |
|---|---|---|---|
| V1 | 최초 Setup Token 등록·동시 등록 하나만 성공, 기존 Credential 보존 | 검증됨 | `test_auth.py`(setup·동시 setup), `test_auth_postgres.py`(연결 간 원자성), `test_auth_store_credentials.py`(setup token 동시 소비), `test_auth_state_migration.py`(Owner·Credential 보존), `test_auth_end_to_end_transition.py`(전환 후 기존 Credential 보존) |
| V2 | Passkey 등록·로그인 UP-only·UV 요구 분리 | 검증됨 | `test_auth.py`(UP-only 로그인·reauth UV), `test_auth_end_to_end_transition.py`(UP-only 로그인 허용·UP-only UV 거부) |
| V3 | 신규 디바이스 로그인은 Level 0, 신뢰 등록은 UV+키 증명 필요 | 검증됨 | `test_auth_device_binding.py`(Level 0 비신뢰·등록 계약), `test_auth_end_to_end_transition.py`(Level 0 로그인→UV Step-up→디바이스 등록→Level 1) |
| V4 | 신뢰 디바이스 재접속·브라우저/PWA 재시작 시 무로그인 | 부분 검증 | 서버: `test_auth_reissue_and_policy.py`(무쿠키 재발급), `test_auth_end_to_end_transition.py`(쿠키 삭제 후 조용한 재발급); 웹: `apps/web/tests/auth-device.test.ts`·`apps/web/tests/device-key.test.ts`. 실제 브라우저/PWA E2E는 `pda_api.server._listen_address`의 `127.0.0.1:9444` 고정으로 미검증 |
| V5 | 만료 세션 소유 증명 재발급, 신뢰 만료·폐기·키 손실 거부 | 검증됨 | `test_auth_reissue_and_policy.py`(만료·폐기 세션·비신뢰·폐기 키 거부), `test_auth_device_lifecycle.py`(신뢰 만료·키 손실), `test_auth_end_to_end_transition.py`(유휴/절대 만료 후 재발급) |
| V6 | 요청 증명 서명·origin·method·URI·iat·jti·did·sid 검증 | 검증됨 | `test_auth_device_proof.py`(서명·헤더·클레임·jti 재전송·iat), `apps/web/tests/device-key.test.ts`(JWS·정규 요청 바인딩) |
| V7 | 쿠키만으로 API·WS·SSE·음성 사용 거부 | 검증됨 | `test_auth_device_binding.py`(증명 없는 요청 거부), `test_auth_connection_tickets.py`(WS/SSE/음성 티켓 강제), `test_auth_end_to_end_transition.py`(쿠키만으로 API 401·SSE/WS 거부) |
| V8 | Challenge 용도·바인딩·TTL·동시 소비 하나만 성공 | 검증됨 | `test_auth_device_proof.py`(바인딩·단일 사용), `test_auth_device_binding.py`(단일 사용·만료), `test_auth_reissue_and_policy.py`(재사용·만료 거부), `test_auth_store_credentials.py`(동시 소비 단일 승자), `test_auth_end_to_end_transition.py` |
| V9 | 회전·Grace·다중 탭·동시 회전 하나만 성공 | 검증됨 | `test_auth.py`(회전·UV 신선도 보존), `test_auth_store_sessions.py`(Grace 경계·동시 회전 단일 승자), `test_auth_connection_tickets.py`(Grace 토큰 거부), `apps/web/tests/auth-device.test.ts`(동시 회전 중복 제거) |
| V10 | 로그아웃·세션 폐기·전체 폐기 후 토큰 패밀리 전체 무효 | 검증됨 | `test_auth.py`(로그아웃·Credential 폐기), `test_auth_store_sessions.py`(토큰 패밀리), `test_auth_end_to_end_transition.py`(복구 시 전체 폐기) |
| V11 | Device·Credential 폐기 후 재발급·연결 차단 | 검증됨 | `test_auth_device_lifecycle.py`(디바이스 폐기·live 연결 종료), `test_auth_connection_tickets.py`(폐기 세션·디바이스 티켓 거부), `test_auth_end_to_end_transition.py`(폐기 후 `device_revoked` 재발급 차단) |
| V12 | 폐기 전파 HTTP 즉시·장기 연결 5초 이내·다중 인스턴스 | 검증됨 | `test_auth_connection_tickets.py`(WS/SSE/음성 즉시 전파·다중 인스턴스·주기적 재증명), `test_auth_end_to_end_transition.py`(WS/SSE 5초 이내 종료). 실제 브라우저 E2E는 미검증 |
| V13 | 민감 작업 UV Step-up, 디바이스 증명만으로 거부, 토큰 회전 | 검증됨 | `test_auth_stepup_and_recovery.py`(증명만으로 거부·동작 바인딩), `test_auth_end_to_end_transition.py`(민감 경로 403 `step_up_required`·UV 후 허용) |
| V14 | UV 신선도 만료·재전송·동작 불일치 거부 | 검증됨 | `test_auth_stepup_and_recovery.py`(challenge 바인딩·회전), `test_auth.py`(UV 신선도), `test_auth_end_to_end_transition.py` |
| V15 | 활동·비활동 분류, heartbeat/polling 유휴 미연장, 쓰기 제한 | 검증됨 | `test_auth_activity_classification.py`(분류·유휴 미연장·음성 프레임·쓰기 제한), `test_auth.py`(활동 쓰기 스로틀) |
| V16 | 보증 수준 Level 0/1/2 정책, WebCrypto≠하드웨어, DBSC 미지원 fallback | 제외 (#461 확정 범위 밖) | #461 확정 범위 밖. Level 0/1 기본 동작은 V3·V4에서 검증되지만 Level 2·DBSC는 구현·검증 범위에서 제외 |
| V17 | 서로 다른 세션 동시 요청 비직렬화·전역 잠금 없음 | 검증됨 | `test_auth_postgres.py`(두 세션 동시 요청), `test_auth_store_sessions.py`(세션 간 전역 잠금 없음) |
| V18 | 요청별 전체 상태 재쓰기·접근 감사 없음, WAL 행 범위 | 검증됨 | `test_auth.py`(일반 요청 감사 미기록·활동 쓰기 스로틀), `test_auth_performance_benchmark.py`(감사 0행·`auth_state` 부재·쓰기 스로틀) |
| V19 | 다중 인스턴스 회전·재발급·폐기·Challenge·연결 티켓 일관성 | 검증됨 | `test_auth_connection_tickets.py`(다중 인스턴스 폐기), `test_auth_store_sessions.py`·`test_auth_store_devices.py`(동시 회전·폐기), `test_auth_device_proof.py`(PostgreSQL jti 저장소), `test_auth_store_credentials.py`(동시 Challenge) |
| V20 | 복구 코드 일회성·만료·Rate Limit·복구 후 전체 폐기·제한 세션 | 검증됨 | `test_auth_stepup_and_recovery.py`(원자적 복구·제한 세션·Rate Limit), `test_auth.py`(복구 코드), `test_auth_store_credentials.py`(동시 복구 코드), `test_auth_end_to_end_transition.py`(보존된 복구 코드로 전체 폐기) |
| V21 | PostgreSQL 장애 Fail-closed, Redis 장애 영향 없음, disabled도 Fail-closed | 검증됨 | `test_auth_fail_closed.py`(PG 장애·Redis 장애·disabled), `test_auth.py`(disabled), `test_auth_store_credentials.py`(Rate Limit fail-closed) |
| V22 | 저장소 유실·백업 복원·restore guard·폐기 부활 방지 | 부분 검증 | `test_auth_restore_guard.py`, `test_auth_fail_closed.py`(세션 저장소 유실), `test_auth_end_to_end_transition.py`(백업 매니페스트·guard·UV 해제). 독립 PostgreSQL·컨테이너 배포 검증은 미검증(PGlite만 사용) |
| V23 | 시계 역행·인스턴스 시차·증명 허용 창 | 검증됨 | `test_auth_fail_closed.py`(시계 역행·증명 iat 허용 창), `test_auth_device_proof.py`(iat 경계) |
| V24 | 서버 재시작 후 영속 상태·Challenge 원자성 | 부분 검증 | `test_auth_fail_closed.py`(재시작 후 영속 세션·Challenge 원자성), `test_auth_postgres.py`(연결 간 원자성). 독립 PostgreSQL 프로세스 재시작은 미검증(PGlite) |
| V25 | 감사 append-only·상태 변경 원자성·비밀 제거·기존 감사 연속성 | 검증됨 | `test_auth.py`(감사 비밀 제거·본문 미기록), `test_auth_device_proof.py`(증명 비밀 미노출), `test_auth_connection_tickets.py`(원문 티켓 미기록), `test_auth_store_devices.py`(폐기 원장 UPDATE/DELETE 부재), `test_auth_state_migration.py`(기존 감사 연속성) |
| V26 | 디바이스 키 회전·이전 키 Grace·폐기, 키 손실·저장소 초기화 | 검증됨 | `test_auth_device_lifecycle.py`(키 회전·Grace·키 손실 재등록·PostgreSQL 동시성), `test_auth_store_devices.py`(키 회전 Grace 계약) |
| V27 | 성능 벤치마크(p95/p99·잠금 대기·동시 100 요청) | 부분 검증 | `test_auth_performance_benchmark.py`(PGlite·Level 1 10세션 기준). ARM64 저사양 실기기·독립 PostgreSQL 부하 측정은 미검증 |
| V28 | 위협 T1~T23 대응 회귀(쿠키 탈취·재전송·CSRF·XSS·확장·OIDC 등) | 부분 검증 | `test_auth.py`, `test_auth_device_proof.py`, `test_auth_device_binding.py`, `test_auth_connection_tickets.py`, `test_auth_stepup_and_recovery.py`, `test_auth_fail_closed.py`, `test_auth_restore_guard.py`, `test_auth_end_to_end_transition.py`. 실제 브라우저/PWA E2E(확장·XSS 등)는 `pda_api.server._listen_address` 고정으로 미검증 |
| V29 | JSONB 마이그레이션 보존·검증·멱등·실패 롤백·기존 세션 폐기 | 검증됨 | `test_auth_state_migration.py`(보존·멱등·롤백·0046 downgrade 거부), `test_auth_schema_migration.py`, `test_auth_end_to_end_transition.py`(0045→0046·기존 세션 401) |
| V30 | 기존 Passkey 재등록 없음·기존 세션 신뢰 승격 없음·API 호환 | 검증됨 | `test_auth_end_to_end_transition.py`(기존 Passkey 로그인·기존 세션 401·Level 0 유지), `test_auth_state_migration.py`(기존 Credential 보존), `test_auth.py`(API 계약) |
