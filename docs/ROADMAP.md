# 구현 로드맵 및 완료 기준

v1.2 / 2026-12-31 KST. 이 문서는 프로젝트의 개발 방향과 기능별 개발 계획을 나타내며 요구사항·설계의 정본이 아니다. [SRS](SRS.md), [ADR](ADR.md), [IA](IA.md), [DATA_MODEL](DATA_MODEL.md), [AGENT_SPEC](specs/AGENT_SPEC.md), [SECURITY](SECURITY.md), [DEPLOYMENT](DEPLOYMENT.md), [User Story](USER_STORY.md) 등 다른 프로젝트 문서와 상충하면 다른 프로젝트 문서를 정본으로 삼는다. 일정과 인력은 미확정이므로 예상 기간을 임의 확정하지 않는다.

Phase는 GitHub 마일스톤 기준으로 구분한다. 마일스톤이 지정된 개발 범위는 해당 Phase에, 별도 마일스톤 없이 현재 구현이 완료된 기능은 phase-2에 배치한다. 프로젝트 기초 세팅 및 설계는 phase-1에 배치한다. 어느 Phase에도 해당하지 않는 내용은 T.B.D로 둔다. CSI의 P0~P5는 연구 산출물 단계이며 이 문서의 Phase 및 큐 우선순위 P0~P6와 구별한다. Phase 완료 표시는 해당 Phase의 기능적 범위에 한정하며 제품 릴리스나 다른 Phase의 완료를 뜻하지 않는다. 이 문서의 Phase 번호는 마일스톤 기준으로 재정의되었으며 과거 문서의 제품 Phase 번호 참조와 다를 수 있다.

진행 상태는 `Completed`(해당 Phase의 기능적 범위 달성), `In Progress`(기능의 일부 구현 또는 작업 진행 중), `Planned`(개발 범위 확정, 작업 미착수), `Blocked`(선행 조건·외부 요인으로 진행 불가), `T.B.D`(범위·계획 미확정)로 구분한다. 개별 이슈 종료 여부만이 아니라 관련 이슈 전체와 실제 구현 상태를 함께 검토해 판단한다.

| Phase | 마일스톤 | 핵심 결과 |
|---|---|---|
| phase-1 | — | 프로젝트 기초 세팅 및 설계 |
| phase-2 | [v1.0.0](https://github.com/CultrCamp/PDA/milestone/1) | 현재 구현된 기능과 v1.0.0 안정화 |
| phase-3 | [v1.1.0](https://github.com/CultrCamp/PDA/milestone/2) | 운영 회복력·표현 검증·사용자 경험 확장 |
| phase-4 | [v1.2.0](https://github.com/CultrCamp/PDA/milestone/3) | 자율 작업과 모델 활용 최적화 |
| T.B.D | — | 미배정·미확정·범위 제외 항목 |

## phase-1 — 프로젝트 기초 세팅 및 설계

**목표:** 저장소·개발 도구·설계 기준과 공통 아키텍처 기반을 확립해 이후 기능 개발이 일관된 계약과 검증 기반 위에서 진행되게 한다.

**주요 기능 및 역량**

| 기능 및 역량 | 달성 결과 | 관련 요구사항·결정 | 진행 상태 |
|---|---|---|---|
| 모노레포·개발 기반 | React/TypeScript/Vite 웹, FastAPI API·워커·패키지 구조, Python/Node 도구 체인, 정적 검사·테스트 실행 기반, 컨테이너 이미지 빌드, 에이전트 지침·Live2D 업스트림 서브모듈 고정 | FR-09, FR-24/25/26, NFR-01, ADR-002/023 | Completed |
| 설계·요구사항 기록 체계 | SRS·NFR, ADR, IA, DATA_MODEL, AGENT_SPEC, SECURITY, DEPLOYMENT, User Story와 에이전트 작업 지침의 분리·색인·추적 규칙 확립 | FR-24/25/26, ADR-001~012 | Completed |
| 공통 아키텍처 계약 | Provider·Agent·Policy·Persistence 경계, 단일 LLM Gateway·단일 슬롯 불변식, 프롬프트 매니페스트, 비밀 참조·설정 스키마, 비동기 스키마 마이그레이션, Mock 기반 테스트 seam | FR-01/08/09/11/14/16, ADR-001/003/006/023/024, NFR-03/05 | Completed |
| Live2D·자산·라이선스 기반 | 업스트림 서브모듈 고정, 번들 모델·에셋 허가 검증, Live2D adapter 기반 | FR-21, ADR-009/013, NFR-12 | Completed |
| 디자인 기반 | Penpot `PDA` 디자인과 인증·채팅·설정 등 주요 화면 디자인 스펙의 초기 정립 | FR-13, ADR-018/019 | Completed |
| CI·릴리스 기반 | 다중 아키텍처 컨테이너 이미지 빌드·게시 파이프라인과 릴리스 태그 체계 | FR-24/25/26, NFR-01 | Completed |

**진행 상태:** Completed. 남은 화면 디자인 정합성은 phase-2의 Design TODO에서 추적한다.

**완료 조건**
- 저장소 구조·개발 도구·서브모듈 고정·컨테이너 빌드가 재현 가능하고, SRS·ADR·분야 문서·User Story·에이전트 지침의 색인과 추적 규칙이 확립되어 있다.
- 공통 아키텍처 계약과 Mock 기반 테스트 seam이 문서화되고 기본 검증이 존재한다.
- 초기 디자인 시스템과 주요 화면 스펙이 존재하며, 남은 화면 디자인은 phase-2에서 추적한다.

## phase-2 — v1.0.0: 현재 구현과 안정화

**목표:** 단일 사용자·단일 활성 캐릭터 제품의 핵심 수직 슬라이스를 완성하고, v1.0.0 마일스톤의 남은 안정화·인증·로깅·디자인 작업을 마쳐 비공개 릴리스 기준선을 확보한다.

**주요 기능 및 역량**

| 기능 및 역량 | 달성 결과 | 관련 요구사항·결정 | 진행 상태 |
|---|---|---|---|
| 대화·에이전트 런타임 | OpenAI-compatible 소스 등록·모델 capability, 단일 슬롯 Gateway와 요청 큐, 스트리밍·취소·사용량, 대화 이력·재연결, 구조화 응답·도구 호출 루프, 위젯 엔진·WidgetRail, 디시전 모델 필터링 | FR-06/09/14/23, ADR-003/015/024, NFR-03/10 | Completed |
| 전문 역할·오케스트레이션 | Main과 6개 bounded specialist 역할, 역할별 프롬프트 매니페스트·도구 범위·스키마, 우선순위 양보·재개, 정책 재검증·감사 | FR-08, ADR-001/006, NFR-03/04 | Completed |
| Live2D 아바타·캐릭터 결합 | Live2D 렌더·표정·동작·립싱크, 고정 character ID의 Live2D·성격·음성 1:1:1 결합·버전, 서버 전역 단일 활성, 원자적 전환, 캐릭터 카드·성격 말투·중립 보정 | FR-03/21, ADR-013, NFR-12 | Completed |
| 감정·성격·CSI 음성 표현 기반 | 감정 상태(VAD·Energy·Affection·Familiarity) 검증·감쇠·영속, Speech Director·IR·Compiler·Resolver, Qwen 참조·Basic Adapter, 표현 손실·폴백, 발화 단위 음성/Live2D 동기화·중단 | FR-03/04/15/06, ADR-014, NFR-11/12 | Completed |
| 음성 입력·출력·화면 모드 | Push-to-Talk·STT·TTS, barge-in, 보이스 출력 토글, Normal/SFW/음성 어시스턴트 모드, 오디오 비영속, PWA 설치·재연결 | FR-06/13/17, ADR-019, NFR-02 | Completed |
| 기억·지식 | 5계층·6유형 기억, 원문 TTL·임시 대화, 공유/캐릭터별 scope·provenance, 암호화, pgvector+FTS 하이브리드 검색·지식 관리 | FR-10/22/03, ADR-005, NFR-07/12 | Completed |
| MCP·도구·연동 | 단일 MCP 관리자, 데이터소스별 독립 MCP, 번들 시계·달력·일정 MCP, STDIO/Streamable HTTP, MCP 2026-07-28 표준·레거시 폴백, OAuth2 자동 설정·CIMD, 사설·루프백 신뢰, 스키마 검증·자동 위젯 매칭, 프롬프트·리소스 | FR-11/16, ADR-006/016/030/042/043/044/045, NFR-05/13 | Completed |
| 개인 비서·데이터소스 | 일정·할 일·리마인더, 메일 계정·읽기/발송 정책·MCP, 문서·WebDAV, 검색·날씨, 스마트홈, 지식 베이스 MCP | FR-02/11/16, ADR-021/025 | Completed |
| 모니터링·인시던트 | HTTP(S)·TLS, DNS·TCP·ICMP·MQTT, Prometheus·Alertmanager, 제한 SSH·컨테이너 읽기, 규칙·인시던트 병합·복구·AI 진단, 대시보드 위젯 | FR-01/07/18, ADR-016, NFR-04/05 | Completed |
| 알림·인박스·능동 메시지 | Web Push·VAPID, 인박스·확인·딥링크, SMTP·Webhook·MQTT 채널, 등급·방해 금지·대체 경로, 브리핑·관심 정보·안부·제안 | FR-05/18, ADR-004, NFR-09 | Completed |
| 첨부·멀티모달 | 이미지·PDF·텍스트·Office 첨부 검증·분석, 명시적 카메라·화면 공유, 로컬 얼굴 추적·프레임 분석, 첨부 TTL·삭제 | FR-17, NFR-05/07 | Completed |
| 설치·설정·진단·운영 기반 | 초기 설정 마법사·설치용 YAML, 비밀 참조, 서버 전역 타임존·서버 설정, 콘텍스트 캡처·진단 내보내기, health·metrics, 기본 로그 권한·회전 | FR-13/23/24/25/26, ADR-026/032/033, NFR-10 | Completed |
| 인증·보안·정책 기반 | Passkey·Setup Token·세션·복구, enforce/disabled, CSRF·origin·rate limit, PDP/PEP·상위 DENY·L2, SSRF·인젝션 방어, v1.0.0 보안 감사와 지적사항 수정 | FR-12/16/26/27, ADR-006/017, NFR-05 | Completed |
| 다중 기기 상태 동기화 | 대화·알림·감정 이벤트의 order/replay/resync와 기기 간 동일 상태 확인 (대표 이슈 #32) | FR-04/06/13/18, NFR-02 | In Progress |
| 지속적 디바이스 바인딩 세션 인증 | 정규화 인증 저장소, 디바이스 등록·Device Proof·무로그인 재발급·회전·Step-up·복구·백업 복원 보호 (대표 이슈 #460) | FR-12/26/27, ADR-035/036/037, NFR-15 | In Progress |
| 통합 로깅 아키텍처 | 표준 로깅 패키지, 구조화 이벤트·요청 컨텍스트, 중첩 로깅 설정·기본값 보완, 격리 콘텐츠 싱크, 운영 로그·감사 양방향 연계 (대표 이슈 #492) | FR-23, ADR-046, NFR-10 | In Progress |
| 화면 디자인 정합성 | Penpot `PDA` 디자인과 구현 화면의 정합성 확보, 미디자인 화면·상태 정리 (대표 이슈 #185) | FR-13, IA, 디자인 스펙 | In Progress |

**진행 상태:** Completed 13개, In Progress 4개(다중 기기 상태 동기화, 지속적 디바이스 바인딩 세션 인증, 통합 로깅 아키텍처, 화면 디자인 정합성).

**완료 조건**
- v1.0.0 마일스톤의 모든 열린 작업이 완료·검증되어 통합 브랜치에 반영된다.
- 현재 구현된 대화·캐릭터·음성·기억·지식·MCP·개인 비서·모니터링·알림·멀티모달·설치·인증·보안 기능이 실제 서버와 PWA에서 동작하고, v1.0.0 보안 감사 지적사항이 모두 해소·회귀 검증된다.
- 관련 SRS/ADR MUST와 NFR-05/10/13/15의 검증 증거, 마이그레이션/롤백 검증이 확보된다. 실기기·실제 제공자 등 환경 의존 검증은 pending으로 표시한다.

## phase-3 — v1.1.0: 운영 회복력·표현 검증·사용자 경험 확장

**목표:** 배포·장애·백업·운영 기반과 CSI·캐릭터 검증을 완성하고, 테마·라이선스·다국어·파일 저장소·메일 설정 등 사용자 경험과 운영 역량을 확장한다.

**주요 기능 및 역량**

| 기능 및 역량 | 달성 결과 | 관련 요구사항·결정 | 진행 상태 |
|---|---|---|---|
| 연속 대화·호출어 | 로컬 VAD·호출어, 연속 음성 모드, 모바일 백그라운드·권한 제한 표시 | FR-06/13, ADR-007/019, NFR-02 | Planned |
| 배포 프로파일·설치·설정 이동 | Standalone·External DB·Distributed cold install, 비밀·신원 제외 설정 내보내기/가져오기·차이 미리보기 | FR-19/20/24/25/26, ADR-008/026, NFR-01 | Planned |
| 장애 대응·비상 운영·복구 | Redis·외부 연결 장애 로컬 운영, PG 장애 암호화 SQLite 비상 저장소·단일 writer·저널, idempotent 복귀, 외부 Watchdog, 암호화 백업·복원·tombstone, 비상/복원 캐릭터·기억 경계 | FR-19/20/21, ADR-008, NFR-06/07/12 | Planned |
| 사용량·비용·운영 화면 | Provider별 사용량 원장·가격표 버전, Unlimited/Soft/Hard, 대체 경로, OTel·Prometheus·Grafana, dead-letter·운영 화면 | FR-14/23, ADR-024, NFR-10 | Planned |
| 설치·아키텍처·비공개 릴리스 검증 | ARM64·AMD64 cold install·실기기 smoke, SBOM·라이선스·비밀/PII 검사, migration/rollback, 비공개 릴리스 재현성 (대표 이슈 #42) | FR-24/25/26, ADR-009, NFR-01/10 | In Progress |
| 캐릭터 설정 복제·패키지 | 경험 없이 설정 복제, 패키지 import/export·preview·검증, 자산 재배포 권한·비밀 제외, 불신 패키지 방어 | FR-21/10, ADR-013, NFR-12 | Planned |
| CSI 표현 고도화·교차 엔진·청취 검증 | 모델 독립 표현 조절·종류별 발성 OFF·고급 선언형 매핑·미리 듣기, 두 번째 실엔진 적용·손실 보고, 블라인드 청취·구간별 지연·합격 수치 확정 | FR-03/04/06/13/15/21/23, ADR-014, NFR-11/12 | Planned |
| 테마 시스템 의미론적 토큰 전환 | 의미론적 토큰 스키마·resolver, Catppuccin 마이그레이션, Rosé Pine·Flexoki·Tokyo Night·Kanagawa 프리셋, 사용자 스킨 편집, WCAG 2.2 AA·회귀 검증 | FR-13, ADR-027, NFR-14 | Planned |
| 라이선스·출처 고지 | 인증 없이 열리는 라이선스 페이지, 프로젝트·프론트엔드·서버 런타임·내장 스킴·번들 자산·업스트림 고지 | FR-13/24/25/26, ADR-028 | Planned |
| 다국어 UI·서버 언어 | 한국어·일본어·중국어 간체·번체·영어 UI와 서버 응답, 운영 중 서버 언어 전환, 브라우저 로케일 기본값 | FR-13, ADR-034 | Planned |
| 로깅·감사 관측성 | 사용자 선택 LLM 원문 로그, 구조화 요청·실행 ID, 슬롯·도구·인증·Provider·캐릭터·설정·TTL·음성·검색·알림 관측. 일부 요구사항은 phase-2 통합 로깅 스펙과 중복 | FR-23, ADR-003/046, NFR-10 | Planned |
| 메일 MCP 설정·다중 활성화 | 메일 계정·화이트리스트·메일 MCP 추가·수정 UI, 계정 범위 제한, 서버 실행 경로 해석, 다중 활성화 | FR-11/16, ADR-021/030 | Planned |
| 영속 파일 저장소 | SystemFileIO·S3 호환 저장소, 초기 설정 연동, 첨부 이중 읽기·자동 백필·마이그레이션, 삭제 재시도, 대용량 스트리밍 | FR-17/24/25/26, ADR-041 | Planned |

**진행 상태:** Planned 12개, In Progress 1개(설치·아키텍처·비공개 릴리스 검증 — 네이티브 Linux CI 검증 일부 완료).

**완료 조건**
- v1.1.0 마일스톤의 모든 기능이 완료·검증된다: 세 배포 프로파일 cold install, 장애 전환·복구·백업/복원 fault suite, Watchdog, 사용량·운영 화면, ARM64/AMD64 비공개 릴리스 검증, 캐릭터 복제·패키지, CSI NFR-11 실검증, 테마 NFR-14, 라이선스 고지, 5개 언어 UI, 로깅·감사 관측성, 메일 MCP 다중 활성화, 영속 파일 저장소.
- NFR-01/06/07/10/11/12/14와 관련 FR의 검증 증거가 확보되고, 실제 외부 서비스·실기기·ARM64 검증은 사용자 허용 범위에서 수행하거나 pending으로 표시한다.
- 정상/비상 스키마와 설정의 마이그레이션·롤백·호환성 검증이 통과한다.

## phase-4 — v1.2.0: 자율 작업과 모델 활용 최적화

**목표:** 사용자 정의 자율 작업과 범용 Preflight·Reasoning Effort 제어를 도입해 지속적 자동화와 응답 품질·비용 최적화를 제공한다.

**주요 기능 및 역량**

| 기능 및 역량 | 달성 결과 | 관련 요구사항·결정 | 진행 상태 |
|---|---|---|---|
| 자율 작업(Agentic Task) | durable 우선순위 scheduler 기반, 작업 정의·버전·관리 화면, 수동 실행·읽기 도구 루프, 체크포인트·재개·재시도, 보고 정책·알림 등급, auto-permission tier 3·ESCALATE/backstop, 일회성 승인, 채팅 생성·상태 조회, 템플릿, 스케줄·이벤트 트리거, 예산·자동 일시정지, 작업 공간·마일스톤·장기기억, 실행 콘텍스트 내보내기 (대표 이슈 #151) | FR-28/14, ADR-029/004, NFR-03/10 | Planned |
| 범용 Preflight Request·Reasoning Effort | 모델별 지원 Reasoning Effort·기본값 설정, 대화 제목 생성·매 턴 판단 Preflight, 제목 영속화·이력 표시, 병렬 전처리, Chat Completion 연동·Fallback 호환, 사용자 명시 값, 관측성 메트릭, A/B 비교·E2E 검증 (대표 이슈 #408) | FR-06/10/11/13/14/23, ADR-040, NFR-03/10 | Planned |

**진행 상태:** Planned 2개.

**완료 조건**
- FR-28 자율 작업과 ADR-029의 요구사항(정의·트리거·실행·예산·작업 공간·기억·auto-permission·보고·UI)이 구현·검증된다.
- ADR-040의 범용 Preflight·모델별 Reasoning Effort 요구사항과 대화 제목 영속화·이력 표시가 구현·검증된다.
- 단일 LLM Gateway·단일 슬롯 불변식, P1 대화 우선·자율 작업 P3, 정책·감사·예산·일시정지, 관측성·A/B·E2E 검증 증거와 마이그레이션/롤백이 확보된다.

## T.B.D

상기 Phase에 해당하지 않거나 개발 범위·계획이 아직 확정되지 않은 항목이다.

| 항목 | 내용 | 관련 근거 | 진행 상태 |
|---|---|---|---|
| v2.0.0 마일스톤 | 마일스톤은 존재하나 배정된 이슈·개발 범위 없음 | GitHub 마일스톤 v2.0.0 | T.B.D |
| 말하기 스타일 적용 연구·캐릭터 카드 채우기 재활성화 | Provider별 말하기 스타일 적용 방식 조사 후 성격 말투 외 말하기 스타일 채우기 재활성화 | FR-03/21, ADR-020, 대표 이슈 #87 | T.B.D |
| 모바일 설정 화면 레이아웃 결함 | 화면 설정·AI Provider·연동·MCP 화면의 모바일 가로 배치·텍스트 넘침 수정 | FR-13, IA, 대표 이슈 #453 | T.B.D |
| 음성 복제·음성 설계 | 기존 제공·허용 음성 이후의 후속 기능 | FR-06/21 | T.B.D |
| OIDC RP | 2026-12-31 사용자 승인으로 요구사항 범위에서 제외 | FR-12/26/27, ADR-035~037 | T.B.D |
| Cloudflare Access | 기본 설치·릴리스 검증에서 제외, 채택 시에만 선택 구현 | FR-12/26/27, FR-24/25/26 | T.B.D |

**진행 상태:** T.B.D. 범위·계획이 확정되면 해당 Phase로 이동한다.

## 전 단계 공통 완료 조건
1. 요구사항 IDs/ADR/이슈와 테스트 증거를 연결하고 실패·미검증 항목을 숨기지 않는다.
2. 타입·정적 검사, unit/integration, API/Provider contract, 적용 E2E를 통과한다. 테스트 fixture는 synthetic을 사용한다.
3. 권한·secret·인젝션·TTL 등 보안 invariant test를 적용하고 외부 부작용 없이 테스트한다.
4. 저장소 변경과 migration/rollback을 검토하고 로그·metric·UX 오류 처리를 확인한다.
5. 버전·라이선스·ARM64 호환을 확인한다. 문서·구현 작업만으로 live deploy를 수행하지 않는다.
6. 실기기/PWA/실제 API 테스트는 환경 준비 후 별도 수동 검증으로 수행한다.

## 참고 문서
- [SRS](SRS.md) · [ADR](ADR.md) · [IA](IA.md) · [DATA_MODEL](DATA_MODEL.md) · [AGENT_SPEC](specs/AGENT_SPEC.md) · [SECURITY](SECURITY.md) · [DEPLOYMENT](DEPLOYMENT.md) · [USER_STORY](USER_STORY.md) · [CSI 연구 명세](specs/PDA_CSI_Research_Specification.md)

## 2026-12-31 영속 디바이스 바인딩 세션 인증 (#460)

- 범위: #460의 영속 디바이스 바인딩 세션 인증(FR-12.122, FR-12.128, V1~V30) 전환·전체 흐름 통합 검증(#487)을 기록한다. `tests/test_auth_end_to_end_transition.py`가 PGlite 기반 실제 PostgreSQL에서 0046 `auth_state` → 0047 전환·`auth_state` 삭제·0047 downgrade 거부·Owner/Passkey/복구 코드/감사 보존, 기존 세션 Cookie 즉시 401, 기존 Passkey 로그인·UV Step-up·디바이스 등록, 구클라이언트 Device Proof/연결 티켓 차단, Level 1 유휴·절대 만료와 클라이언트 재시작 후 무로그인 재발급, 연결 티켓 기반 WS/SSE 폐기 전파, 민감 경로 Step-up, 원자적 복구, 백업 매니페스트·restore guard·UV 기반 해제를 검증했다.
- 검증 결과: `uv run --locked pytest -q tests/test_auth_end_to_end_transition.py` → 2 passed. `uv run --locked ruff check tests/test_auth_end_to_end_transition.py` 및 `uv run --locked ty check tests/test_auth_end_to_end_transition.py` 통과. 실제 서버 기반 Playwright 인증 E2E `npm --prefix apps/web run test:e2e:auth`는 2건 모두 실패했다. 관측된 실패는 9444 포트가 사용 중일 때 `pda_api.server exited early with code 3`(`address in use (errno 10048)`), 9444가 비어 있을 때는 `pda_api.server did not become ready: <urlopen error timed out>`이다. 하네스(`tests/capture_e2e_server.py`)는 origin에 랜덤 포트를 배정하지만 현재 `pda_api.server._listen_address`는 origin 포트를 무시하고 9444에 고정 바인딩하므로(커밋 `b0cf2e7`), 이 E2E는 9444 포트가 비어 있어도 origin 불일치로 대기 시간 초과가 된다. 서버/하네스 수정은 이번 #487 작업 범위 밖이다.
- Exit criteria 상태: V1~V30 중 전환·세션 수명·구클라이언트 차단·폐기 전파·복구·백업/restore guard 항목은 `tests/test_auth_end_to_end_transition.py`의 실제 PostgreSQL(PGlite) 통합 테스트 증거를 확보했다. 실제 브라우저/PWA 인증 E2E(현재 서버 고정 포트 회귀), ARM64 실기기, 독립 PostgreSQL·컨테이너 배포 검증은 미확보이므로 #460이나 어느 Phase의 exit criteria 완료를 선언하지 않는다.
- V1~V30 추적표 ([인증 아키텍처 재설계](design/specs/auth-architecture.md) §20.4 정의 기준):

| ID | 검증 항목 | 상태 | 검증 증거 / 미검증 사유 |
|---|---|---|---|
| V1 | 최초 Setup Token 등록·동시 등록 하나만 성공, 기존 Credential 보존 | 검증됨 | `test_auth.py`(setup·동시 setup), `test_auth_postgres.py`(연결 간 원자성), `test_auth_store_credentials.py`(setup token 동시 소비), `test_auth_state_migration.py`(Owner·Credential 보존), `test_auth_end_to_end_transition.py`(전환 후 기존 Credential 보존) |
| V2 | Passkey 등록·로그인 UP-only·UV 요구 분리 | 검증됨 | `test_auth.py`(UP-only 로그인·reauth UV), `test_auth_end_to_end_transition.py`(UP-only 로그인 허용·UP-only UV 거부) |
| V3 | 신규 디바이스 로그인은 Level 0, 신뢰 등록은 UV+키 증명 필요 | 검증됨 | `test_auth_device_binding.py`(Level 0 비신뢰·등록 계약), `test_auth_end_to_end_transition.py`(Level 0 로그인→UV Step-up→디바이스 등록→Level 1) |
| V4 | 신뢰 디바이스 재접속·브라우저/PWA 재시작 시 무로그인 | 부분 검증 | 서버: `test_auth_reissue_and_policy.py`(무쿠키 재발급), `test_auth_end_to_end_transition.py`(쿠키 삭제 후 조용한 재발급); 웹: `apps/web/tests/auth-device.test.ts`·`apps/web/tests/device-key.test.ts`. 실제 브라우저/PWA E2E는 `pda_api.server._listen_address`의 `127.0.0.1:9444` 고정으로 미검증 |
| V5 | 만료 세션 소유 증명 재발급, 신뢰 만료·폐기·키 손실 거부 | 검증됨 | `test_auth_reissue_and_policy.py`(만료·폐기 세션·비신뢰·폐기 키 거부), `test_auth_device_lifecycle.py`(신뢰 만료·키 손실), `test_auth_end_to_end_transition.py`(유휴/절대 만료 후 재발급) |
| V6 | 요청 증명 서명·origin·method·URI·iat·jti·did·sid 검증 | 검증됨 | `test_auth_device_proof.py`(서명·헤더·클레임·jti 재전송·iat), `apps/web/tests/device-key.test.ts`(JWS·정규 요청 바인딩) |
| V7 | 쿠키만으로 API 사용 거부, 신뢰 기기 쿠키 스트림 허용(2026-12-31 ADR-049) | 검증됨 | `test_auth_device_binding.py`(증명 없는 API 요청 거부), `test_auth_connection_tickets.py`(티켓 없는 신뢰 기기 SSE/WS/음성 허용·폐기 세션/기기 거부·티켓 단일 사용 검증), `test_auth_end_to_end_transition.py`(쿠키만으로 API 401, 신뢰 기기 SSE/WS 허용) |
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
| V29 | JSONB 마이그레이션 보존·검증·멱등·실패 롤백·기존 세션 폐기 | 검증됨 | `test_auth_state_migration.py`(보존·멱등·롤백·0047 downgrade 거부), `test_auth_schema_migration.py`, `test_auth_end_to_end_transition.py`(0046→0047·기존 세션 401) |
| V30 | 기존 Passkey 재등록 없음·기존 세션 신뢰 승격 없음·API 호환 | 검증됨 | `test_auth_end_to_end_transition.py`(기존 Passkey 로그인·기존 세션 401·Level 0 유지), `test_auth_state_migration.py`(기존 Credential 보존), `test_auth.py`(API 계약) |

## 2026-12-31 신뢰 기기 스트림 연결과 요청 식별 로깅 (ADR-049)

- 범위: 웹 앱의 실시간 연결 "다시 연결 중" 고정 문제를 해결하기 위해 사용자 지시로 스트림 연결 인증을 완화하고, 인증된 프론트엔드 HTTP 요청 로그에 세션·기기 행 UUID를 추가했다. 상세 스펙은 [신뢰 기기 스트림 연결과 요청 세션·기기 식별 로깅 스펙](specs/trusted-device-stream-auth-spec.md), 결정은 [ADR-049](adrs/ADR-049.md), 사용자 스토리는 [US-29](user_story/US-29.md)을 따른다.
- 변경: `AuthService.authorize_connection`은 연결 티켓이 없어도 쿠키로 인증된 등록 신뢰 기기 세션(Level 1 포함)의 SSE·이벤트 WS·음성 WS 연결을 허용하고, 세션 없음·복구·폐기 세션, 폐기·신뢰 만료 기기를 거부한다. 연결 티켓을 제시하면 기존 단일 사용·purpose·origin 검증을 유지한다. 주기 `auth.reproof`는 `ConnectionBinding.via_ticket` 연결에만 요구하고 DB 재검증·폐기 통지는 모든 스트림에 유지한다. `api.http.request`에 `auth_session_id`·`device_id`(UUID)를 조건부로 추가하고, `pda_logging` 키 필터는 정확히 `auth_session_id`·`auth_device_id`만 예외 허용한다.
- 검증 결과: `uv run --locked ruff check apps/api apps/worker packages tests deploy` 통과, 변경 파일 관련 `ty check` 진단 없음. `tests/test_auth_connection_tickets.py` 12 passed, `tests/test_auth_end_to_end_transition.py`·`tests/test_logging_api_middleware.py` 23 passed, logging 계열 437 passed(1 skipped), auth 저장소·마이그레이션 59 passed, `test_auth*`·`test_realtime*`·`test_voice_api`·`test_text_tts` 포함 424 passed. 전체 스위트 분할 실행에서 이번 변경과 무관한 기존 baseline 실패(`test_mcp_transports.py::test_stdio_transport_stops_child_on_unexpected_read_error`, `test_server_bind.py` 4건, `test_raw_sql_guard.py::test_application_code_has_no_raw_sql`)만 확인했다.
- 미검증: 실제 서버(`python -m pda_api.server`) + 로그인 브라우저에서 "다시 연결 중" 해소와 음성 WS 실동작은 미검증이다. 웹 클라이언트의 연결 티켓·재증명 구현과 엄격 정책 복원은 후속 작업이다.
- Exit criteria 상태: V7의 "쿠키만으로 WS·SSE·음성 사용 거부" 항목은 2026-12-31 ADR-049로 신뢰 기기 쿠키 스트림 허용으로 변경되었고, HTTP API의 Device Proof 거부는 유지된다. 어느 Phase의 exit criteria 완료도 이 변경으로 선언하지 않는다.

## 2027-01-01 사용자 등록 MCP 도구 허용과 Permission filter (ADR-050)

- 범위: 사용자 등록 MCP 도구가 `SERVER_WRITE` fail closed로 전부 차단되어 채팅에서 사용할 수 없는 문제를 해결하기 위한 2027-01-01 사용자 지시(`@to-spec`) — "모델의 MCP 호출은 전면적으로 허용한다. 단, 사용자 등록 MCP를 호출할때 중립 LLM 모델에 호출하는 MCP에 대한 정보와 인자를 넘기고, 위험성을 판단하는 Permission filter를 도입한다." 상세 스펙은 [사용자 등록 MCP 도구 허용과 Permission filter 스펙](specs/mcp-permission-filter-spec.md), 결정은 [ADR-050](adrs/ADR-050.md), 사용자 스토리는 [US-30](user_story/US-30.md)을 따른다.
- 변경(문서만): FR-11·FR-16에 `Effect.USER_MCP` 분류·호출별 중립 LLM Permission filter·fail closed MUST 추가, SECURITY.md·DATA_MODEL.md·AGENT_SPEC.md 계약 갱신, ADR-050·US-30 추가와 ADR/US 목록 갱신. 코드·테스트·DB 마이그레이션 변경은 없다.
- 갱신(2027-01-01 추가 사용자 지시): Permission filter 입력에 대화 컨텍스트를 데이터로만 포함(대화 맥락이 없으면 과도하게 보수적으로 판단), 입력 템플릿(`conversation_context`, `tool{name, description, inputSchema}`, `arguments`)과 시스템 프롬프트(버전 1)·출력 `{approved, reason}` 계약을 스펙·ADR-050·FR-11·FR-16·SECURITY·DATA_MODEL·AGENT_SPEC·US-30에 반영.
- 검증 결과: 문서 링크·목록 행 수 정합성 확인만 수행했다. 코드·테스트·실제 LLM/MCP 검증은 미착수다.
- 미검증: Permission filter 구현·단위·통합 검증, 실제 등록 LLM·외부 MCP 대상 검증.
- Exit criteria 상태: 어느 Phase의 exit criteria 완료도 이 변경으로 선언하지 않는다.

## 2027-01-01·2027-01-02 MCP 스키마 소비와 사용자 MCP 결과 전달 (ADR-042·ADR-046·ADR-050 추가 승인)

- 범위: 2027-01-01 사용자 지시 — "허용 목록 밖 키워드가 있으면 schema_unsupported로 거부 -> ADR-017 직접 위반", "스키마대로 안오는게 문제지 … 스키마 자체를 검사하는건 … OpenAPI spec도 안쓸거냐?" / 2027-01-02 사용자 지시 — "아직도 안되는데? 그리고 로깅을 이지랄을 쳐 놓으면 씨발 디버깅을 어떻게 하라는거지?" 상세 스펙은 [MCP 스키마 소비와 사용자 MCP 결과 전달 스펙](specs/mcp-schema-consume-result-delivery-spec.md), 사용자 스토리는 [US-31](user_story/US-31.md)을 따른다.
- 변경(구현): MCP 스키마 문서 검사·거부(`schema_unsupported`) 제거, 스키마는 받은 그대로 저장하고 이해하는 제약만 인스턴스 검증(모르는 키워드·깨진 제약·원격/미해결 `$ref` 무시, 한도 초과 시 검증 중단, `inputSchema` 없으면 `{"type":"object"}` 기본값). USER_MCP 결과에 서버 소유 고정 필드 allowlist 적용 제거(민감 키 제거·`untrusted_data` 래핑 유지), 모델 전달 상한 16KB→64KB·서비스 하드 상한 32KB→128KB. 로그 마스킹 오탐 수정(케밥/스네이크 식별자 Base64 오인 방지, `result_sha256=-` 플레이스홀더 유지).
- 변경(문서만): FR-11 스키마 MUST 갱신·USER_MCP 결과 전달 MUST 추가, SECURITY.md·AGENT_SPEC.md·mcp-schema-widget-spec·mcp-permission-filter-spec·mcp-prompts-resources-spec 갱신, ADR-042·ADR-046·ADR-050 추가 승인 섹션 추가, US-20.36·US-30.27·US-30.29 대체 표시와 US-31 추가, SRS 버전 1.19.
- 구현 PR: #587(스키마 문서 게이트 제거) · #588(사용자 MCP 결과 전달·로그 마스킹) — 둘 다 `develop` 머지.
- 검증 결과: PR #587 관련 Python 테스트 248 passed·212 passed(2 skipped, PGlite 환경 오류 3)·60 passed(PGlite 환경 오류 4), ruff·ty 통과. PR #588 329 passed·398 passed·213 passed, ruff·ty 통과. PGlite 기반 테스트는 이 환경에 Node/npm ci가 없어 실행하지 못했다.
- 미검증: 실제 Bifrost 연동에서 `podman_ps` 등 22개 도구 결과가 전체 필드로 모델에 도착하는지 서버 재시작·Refresh 후 수동 확인 필요.
- Exit criteria 상태: 어느 Phase의 exit criteria 완료도 이 변경으로 선언하지 않는다.

## 2027-01-02 WidgetRail 위젯 수동 닫기 (ADR-051)

- 범위: 2027-01-02 사용자 지시(`@to-spec`) — "위젯 하나씩/전부 수동으로 닫는 기능 추가해 줘". 상세 스펙은 [WidgetRail 위젯 수동 닫기 스펙](specs/widget-rail-manual-close-spec.md), 결정은 [ADR-051](adrs/ADR-051.md), 사용자 스토리는 [US-32](user_story/US-32.md)을 따른다.
- 변경: WidgetRail과 대화 이력 위젯 영역에 개별 `닫기`와 보이는 위젯이 2개 이상일 때 `모두 닫기` 컨트롤을 추가했다. 닫힘 상태는 현재 위젯 세트(턴)에만 적용하고 텍스트만 있는 후속 턴에서는 유지하며, 새 위젯 세트·새로고침·대화 전환·다른 기기에서는 초기화한다. 위젯 읽기 전용·저장·재생·placement 계약과 서버 API·DB·실시간 이벤트는 변경하지 않았다. FR-13.57·FR-06 참조, IA §2·§6, ADR-051, US-32, 스펙을 갱신했다.
- 검증 결과: `npm --prefix apps/web run typecheck` 통과, `npm --prefix apps/web run lint` 통과(기존 경고 3건만 존재), `npm --prefix apps/web test` 584 passed(develop 병합 후), `npm --prefix apps/web run build` 통과, `npm --prefix apps/web run test:e2e -- e2e/chat.spec.ts -g "widget"` 5 passed. E2E는 현재 서버 고정 포트 9444와 하네스 origin 랜덤 포트 불일치 때문에 하네스 origin 포트를 임시로 9444에 맞춰 실행한 뒤 원복했다.
- 미검증: 전체 E2E 스위트, `responsive-layout` 전용 E2E, 실제 모바일·다른 기기 수동 검증. `tests/capture_e2e_server.py`는 서버 고정 포트와 origin 포트 불일치가 남아 있어 기본 상태에서 실제 서버 E2E 실행이 불가하다(기존 문제).
- Exit criteria 상태: 어느 Phase의 exit criteria 완료도 이 변경으로 선언하지 않는다.

## 2027-01-02 MCP OAuth2 콜백 리디렉트 처리 (ADR-030 추가 승인)

- 범위: 2027-01-02 사용자 지시(`@to-spec`) — "MCP Oauth 인증 redirect 어떻게 잡아야해"로 확인한 MCP OAuth2 Authorization Code 콜백의 인증 경계 문제를 "코드 수정하고 @to-spec 문서 수정해" 지시로 수정했다. 상세 스펙은 [MCP OAuth2 콜백 리디렉트 처리 스펙](specs/mcp-oauth-callback-redirect-spec.md), 결정은 [ADR-030](adrs/ADR-030.md) 추가 승인 섹션, 사용자 스토리는 [US-22](user_story/US-22.md)(US-22.27~31)를 따른다.
- 변경(구현): `GET /api/v1/integrations/oauth/callback`을 owner 세션·CSRF·device proof 의존성 없는 공개 라우트로 바꾸고, MCP 관리자 `complete_oauth`가 호출자 owner ID 대신 단일 사용 pending state의 `owner_id`·`integration_id`로 소유자와 통합을 정하도록 했다. pending 통합이 삭제됐으면 `integration_missing` 오류로 리디렉트한다. 인증 시작의 `redirect_uri`는 요청 헤더 대신 설정 origin으로 만든다. PKCE S256·RFC 8707 `resource`·`iss` 검증·HTTPS/SSRF 검증·고정 same-origin 리디렉트는 유지한다.
- 변경(문서만): FR-11 OAuth2 MUST에 콜백 공개 경로·state 바인딩·redirect URI 고정 문장 추가, ADR-030 추가 승인 섹션, SECURITY §4, US-22 스토리 5개와 목록, mcp-oauth-auto-discovery-spec 후속 표기, SRS 버전 1.21, 이 ROADMAP 기록.
- 검증 결과: `uv run --locked pytest -q tests/test_mcp_api.py tests/test_mcp_manager.py` 77 passed, MCP 관련 9개 테스트 파일 257 passed, `uv run --locked ruff check apps/api apps/worker packages tests deploy` 통과. 변경 파일 `ty check`의 12건 진단은 모두 기존 줄에서 발생했다. `ruff format --check`는 기존 기준선에서 여러 파일이 걸리며 이번 변경 구간은 지적되지 않았다.
- 미검증: 실제 외부 IdP·MCP 서버 대상 브라우저 인증 흐름, 브라우저 E2E, 멀티 워커 환경의 pending state 공유(범위 밖).
- Exit criteria 상태: 어느 Phase의 exit criteria 완료도 이 변경으로 선언하지 않는다.

## 2027-01-02 사용량 원장·한도 집행·운영 관측성 (#41)

- 범위: #41의 남은 인수 기준 — 사용량 원장 단위/가격표 버전/기간, 음성(TTS/STT) 사용량 기록과 Soft/Hard 한도, 저카디널리티 Prometheus 메트릭·Grafana 대시보드·비상 상태 메트릭. 선행 커밋(`ac1c2c6`, `67838aa`, `a0e2e01`)의 `/api/v1/ops/*` API와 `/settings/operations` 화면을 이어서 완성했다.
- 변경(구현): Alembic `0050_usage_ledger_units`가 `usage_ledger`에 `pricing_version`·`unit`('tokens'/'audio_seconds')·`audio_seconds`·`period_utc` 컬럼과 CHECK를 추가하고 `usage_policy.metric`에 `audio_seconds`를 허용한다. LLM 라우터·TTS/STT·미리 듣기 사용량 기록이 정책 버전·단위·실측/추정 오디오 길이를 남기고, 음성 Provider는 무조건 차단 대신 사용량 창 기준 Soft 경고/Hard 차단을 적용한다. `pda_logging.metrics` 저카디널리티 레지스트리를 추가해 LLM(TTFT/속도/오류/토큰), 음성, 도구·권한 필터, 기억 회상, 알림 전달, 모니터링 확인, 비상 상태/저널을 `/api/v1/ops/metrics`에 노출하고 `deploy/grafana/pda-operations-dashboard.json` 대시보드를 추가했다. 웹은 `audio_seconds` 한도 단위와 실측/추정 오디오 요약을 표시한다. `pda_llm_tokens_total` 이름은 #416 범위로 남겨 두고 `pda_llm_tokens_by_kind_total`을 사용한다.
- 검증 결과: 전체 스위트 `uv run --locked pytest -q`(커밋 `eae12ce` 기준) 4784 passed, 10 skipped, 실패 3건 — 이번 작업의 대시보드 계약 테스트 1건(수정 후 재실행 24 passed), 기존 기준선 실패 `tests/test_raw_sql_guard.py::test_application_code_has_no_raw_sql`(`auth_migration.py:56`), `tests/test_server_logging.py::test_create_server_app_from_config_migrates_legacy_logging_and_configures_file`(`boot_file_storage` 인자). 수정 커밋 `858387d` 이후 관련 테스트 50 passed·9 passed, `ruff check`·`ty check` 통과. 웹 `typecheck` 통과, `test` 681 passed, `lint` 기존 경고 3건만 존재. 감사 append-only 권한·dead letter/metrics 테스트 4 passed.
- 미검증: 실제 서버(`python -m pda_api.server`) 기반 브라우저에서 `/settings/operations` 오디오 요약·단위 옵션 확인, 실제 Provider 외부 호출, Grafana 실인스턴스 대시보드 로드, OTel SDK/W3C traceparent(기존 `trace_id`/`span_id` 구조화 로그 상관으로 갈음, US-26.39에 따라 외부 APM/OTel 의존성 미추가), 감사 보존(retention) 정책과 권한 회수 외 무결성 점검, 로컬 인시던트 모델(모니터링 알림 상태 게이지로 대체), `packages/mcp`의 `pda-logging` 의존성 미선언(기존 관례와 동일).
- Exit criteria 상태: 어느 Phase의 exit criteria 완료도 이 변경으로 선언하지 않는다.

## 2027-01-03 감사 무결성 점검·병렬 테스트 (#41)

- 범위: #41 AC3의 감사 append-only·무결성 검증과 테스트 실행 병렬화, 테스트 지침 갱신.
- 변경(구현): `verify_audit_integrity`가 `auth_audit`·`provider_audit`·`tool_audit`·`notification_audit`의 PUBLIC 역할 UPDATE/DELETE/TRUNCATE 권한(`has_table_privilege`)과 행 수를 조회하고 `PostgresAuditReader.audit_integrity()`·소유자 인증 `GET /api/v1/ops/audit/integrity`(no-store, 리더 없으면 `unavailable: true`, 저장소 장애 503 `audit_unavailable`)로 노출한다. `docs/DEPLOYMENT.md`에 감사 보존(자동 삭제 없음)·append-only·무결성·백업 운영 정책을 기록했다(FR-12.94). `pytest-xdist 3.9.0`(MIT)+`execnet 2.1.2`(MIT)를 dev 의존성에 추가하고 `pyproject.toml` `addopts = "-n 4 --dist worksteal"`로 기본 병렬화했다. `README.md`·`README-KR.md`·`AGENTS.md` §5에 병렬 실행·`-n 0`/`-n N` 덮어쓰기·`-n auto` 비권장 사유를 기록했다.
- 검증 결과: 병렬(4워커) 전체 스위트 `uv run --locked pytest -q` 4786 passed, 10 skipped, 실패 2건(기존 기준선 `test_raw_sql_guard.py::test_application_code_has_no_raw_sql`, `test_server_logging.py::test_create_server_app_from_config_migrates_legacy_logging_and_configures_file`), 11분 47초(직렬 34분 22초). `-n auto`(8워커)는 11분 30초였으나 서브프로세스·타임아웃 민감 테스트 7건이 CPU 경합으로 실패해 기본값에서 제외했다. `tests/test_audit_integrity.py tests/test_operations_api.py tests/test_logging_auth_config_audit.py tests/test_jobs_api.py` 39 passed, 변경 파일 `ruff check`·`ty check` 통과.
- 미검증: 실제 서버 기반 브라우저 확인, 실제 Provider 외부 호출, Grafana 실인스턴스 로드, 로컬 인시던트 모델, `packages/mcp`의 `pda-logging` 의존성 선언.
- Exit criteria 상태: 어느 Phase의 exit criteria 완료도 이 변경으로 선언하지 않는다.

## 2027-01-03 운영 화면 감사 무결성 UI·i18n 적용 (#41, #582)

- 범위: 감사 append-only·무결성 리포트 운영 화면 추가, PR #638(i18n) 병합과 충돌 해소, #41 웹 변경의 5개 언어 i18n 적용, 병렬 테스트 의존성 라이선스 목록 갱신.
- 변경(구현): `readOperationsAuditIntegrity`와 `GET /api/v1/ops/audit/integrity` 소비 타입·정규화를 추가하고 `/settings/operations`에 감사 무결성 카드(전체 append-only 상태, 테이블별 append-only 배지·행 수·허용 권한)를 표시한다. `origin/develop`을 병합해 `OperationsSettings.tsx`·`ProviderCard.tsx`·`ProviderSettings.tsx` 충돌을 해소하고, 신규 문구를 `operationsDiagnostics`·`providerSecurity` 카탈로그의 `ko`·`ja`·`zh-CN`·`zh-TW`·`en` 키로 분리했다. `pytest-xdist`·`execnet`을 개발 전용 Python 의존성 제외 목록과 라이선스 테스트·문서에 반영했다. #638이 바꾼 서버 런타임 라이선스 저작권 getter를 생성 스크립트와 `test_server_runtime_licenses.py` 파서가 다루도록 맞췄고, 병렬 실행에서 드러난 `FakeS3Server` 요청 기록 경합을 응답 전 기록으로 제거했다. `docs/DEPLOYMENT.md` 무결성 점검 절차에 운영 화면 경로를 추가했다.
- 검증 결과: 웹 `typecheck`·`build` 통과, `node --test tests/i18n-audit.test.ts tests/operations.test.ts` 23 passed, `tests/licenses.test.ts tests/i18n-audit.test.ts tests/provider-security-i18n.test.ts` 28 passed, 전체 웹 테스트 789 passed. 백엔드 `tests/test_audit_integrity.py tests/test_operations_api.py tests/test_usage_ledger_units.py tests/test_observability_metrics.py` 22 passed, `tests/test_s3_compatible_provider.py tests/test_server_runtime_licenses.py` 69 passed, 변경 백엔드 파일 `ruff check` 통과(`ty check` 진단 2건은 기존 `tests/test_operations_api.py:959`·`extract-server-licenses.py:496`). 병렬(4워커) 전체 스위트 `uv run --locked pytest -q`: 4960 passed, 10 skipped, 실패 2건(기존 기준선 `test_raw_sql_guard.py::test_application_code_has_no_raw_sql`, `test_server_logging.py::test_create_server_app_from_config_migrates_legacy_logging_and_configures_file`), 13분 16초.
- 미검증: 실제 서버 기반 브라우저에서 `/settings/operations` 감사 무결성 카드·오디오 요약·단위 옵션 확인.
- Exit criteria 상태: 어느 Phase의 exit criteria 완료도 이 변경으로 선언하지 않는다.
