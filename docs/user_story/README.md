# User Stories

사용자 스토리 묶음을 개별 파일로 관리한다. 각 파일은 하나의 기능·스펙에 속한 사용자 스토리를 담고 파일명은 묶음 번호를 그대로 쓴다. 관련 요구사항 ID는 [SRS](../srs/README.md), 결정은 [ADR](../adrs/README.md)과 대응한다.

| ID | 제목 | 출처 | 관련 요구사항·결정 |
| --- | --- | --- | --- |
| [US-01](US-01.md) | 레이아웃 팩과 컬러 스킴 | [ADR-018](../adrs/ADR-018.md) | [FR-13](../srs/FR-13.md), [ADR-018](../adrs/ADR-018.md), [ADR-027](../adrs/ADR-027.md) |
| [US-02](US-02.md) | MCP 입력 데이터의 디시전 모델 필터링과 프로바이더 어댑터 계층 | [디시전 모델 필터 스펙](../specs/decision-model-filter-spec.md), [#98](https://github.com/CultrCamp/PDA/issues/98) | [FR-11](../srs/FR-11.md), [FR-16](../srs/FR-16.md), [ADR-022](../adrs/ADR-022.md), [ADR-024](../adrs/ADR-024.md), NFR-05/13 |
| [US-03](US-03.md) | SQLAlchemy 2.x 전면 도입, 비동기 Alembic 마이그레이션, raw SQL 금지 | [#103](https://github.com/CultrCamp/PDA/issues/103) | [FR-09](../srs/FR-09.md), [FR-24/25/26](../srs/FR-24-25-26.md), [ADR-023](../adrs/ADR-023.md), NFR-05/10 |
| [US-04](US-04.md) | 사용자 작업(Agentic Task) 자율 실행 | [#151](https://github.com/CultrCamp/PDA/issues/151) | [FR-28](../srs/FR-28.md), [FR-14](../srs/FR-14.md), [ADR-029](../adrs/ADR-029.md), [ADR-004](../adrs/ADR-004.md) |
| [US-05](US-05.md) | 채팅 tool 실행 루프와 도구 정책·위젯 렌더 경로 | [#168](https://github.com/CultrCamp/PDA/issues/168) | [FR-11](../srs/FR-11.md), [ADR-006](../adrs/ADR-006.md), [ADR-015](../adrs/ADR-015.md), [ADR-016](../adrs/ADR-016.md), [ADR-017](../adrs/ADR-017.md) |
| [US-06](US-06.md) | 디버그용 콘텍스트 캡처와 내보내기 | [#193](https://github.com/CultrCamp/PDA/issues/193) | [FR-13](../srs/FR-13.md), [ADR-032](../adrs/ADR-032.md), NFR-10 |
| [US-07](US-07.md) | User Story 문서 저장소와 기존 스토리 이관 | [#203](https://github.com/CultrCamp/PDA/issues/203) | [USER_STORY](../USER_STORY.md), [작성 지침](../agents/general/user_story_authoring.md) |
| [US-08](US-08.md) | 서버 전역 IANA 타임존 설정 | [서버 타임존 설정 스펙](../specs/server-timezone-spec.md) | [FR-02](../srs/FR-02.md), [FR-05](../srs/FR-05.md), [FR-11](../srs/FR-11.md), [FR-18](../srs/FR-18.md), [FR-24/25/26](../srs/FR-24-25-26.md), [ADR-025](../adrs/ADR-025.md), [ADR-026](../adrs/ADR-026.md), [ADR-033](../adrs/ADR-033.md) |
| [US-09](US-09.md) | 다국어 UI와 서버 언어 설정 | [i18n 스펙](../specs/i18n-spec.md) | [FR-13](../srs/FR-13.md), [ADR-034](../adrs/ADR-034.md) |
| [US-10](US-10.md) | 지속적 디바이스 바인딩 세션 인증 | [상세 설계](../design/specs/auth-architecture.md) · 2026-12-26 사용자 요청 | [FR-12/26/27](../srs/FR-12-26-27.md), [NFR-15](../srs/NFR.md), [ADR-035](../adrs/ADR-035.md), [ADR-036](../adrs/ADR-036.md), [ADR-037](../adrs/ADR-037.md) |
| [US-11](US-11.md) | ADR-015 개정: 현재 구현 기준 대화 응답·위젯 계약 | [대화 응답 포맷 스펙](../specs/reply-format-spec.md) | [FR-06](../srs/FR-06.md), [FR-11](../srs/FR-11.md), [ADR-015](../adrs/ADR-015.md) |
| [US-12](US-12.md) | 채팅 화면 디자인 스펙 정합화 | [채팅 화면 디자인 스펙 정합화 스펙](../specs/chat-design-spec-sync.md) | [FR-06](../srs/FR-06.md), [FR-13](../srs/FR-13.md), [ADR-015](../adrs/ADR-015.md), [ADR-019](../adrs/ADR-019.md), [ADR-027](../adrs/ADR-027.md) |
| [US-13](US-13.md) | 로깅·감사 보완 | [로깅·감사 작업지시서](../etc/logging-audit-work-order.md) | [FR-23](../srs/FR-23.md), [ADR-003](../adrs/ADR-003.md), NFR-10 |
| [US-14](US-14.md) | 대화 위젯의 WidgetRail 전용 표시와 placement 제거 | [WidgetRail 전용 위젯 표시 스펙](../specs/widget-rail-spec.md) · 2026-12-27 사용자 지시 | [FR-06](../srs/FR-06.md), [FR-11](../srs/FR-11.md), [FR-13](../srs/FR-13.md), [ADR-015](../adrs/ADR-015.md), [ADR-019](../adrs/ADR-019.md), [ADR-038](../adrs/ADR-038.md) |
| [US-15](US-15.md) | 메일 MCP 설정·추가와 다중 활성화 | [메일 MCP 설정·추가 UI와 다중 활성화 설계](../design/specs/mail-mcp-settings.md) · 2026-12-27 사용자 요청 | [FR-11](../srs/FR-11.md), [FR-16](../srs/FR-16.md), [ADR-016](../adrs/ADR-016.md), [ADR-021](../adrs/ADR-021.md), [ADR-025](../adrs/ADR-025.md), [ADR-030](../adrs/ADR-030.md) |
| [US-16](US-16.md) | 첨부 동의 체크박스 제거와 파일 선택 즉시 첨부 | [첨부 동의 체크박스 제거 스펙](../specs/attachment-consent-spec.md) · 2026-12-28 사용자 지시 | [FR-17](../srs/FR-17.md) |
| [US-17](US-17.md) | MCP HTTP endpoint allowlist 제거와 즉시 사용 | [MCP HTTP endpoint allowlist 제거 스펙](../specs/mcp-http-endpoint-allowlist-spec.md) · 2026-12-29 사용자 지시 | [FR-11](../srs/FR-11.md), [FR-16](../srs/FR-16.md), [ADR-017](../adrs/ADR-017.md), [ADR-030](../adrs/ADR-030.md), [ADR-031](../adrs/ADR-031.md), [ADR-039](../adrs/ADR-039.md) |
| [US-18](US-18.md) | 범용 Preflight Request 및 모델별 Reasoning Effort 제어 | [Preflight Request 스펙](../specs/preflight-request-spec.md) · 2026-12-30 사용자 지시 | [FR-06](../srs/FR-06.md), [FR-10](../srs/FR-10.md), [FR-11](../srs/FR-11.md), [FR-13](../srs/FR-13.md), [FR-14](../srs/FR-14.md), [FR-23](../srs/FR-23.md), [NFR-03/10](../srs/NFR.md), [ADR-040](../adrs/ADR-040.md) |
| [US-19](US-19.md) | FileStorageProvider와 첨부 저장 전환 | [FileStorageProvider와 영속 파일 저장소 스펙](../specs/file-storage-provider-spec.md) · 2026-12-30 사용자 지시 | [FR-17](../srs/FR-17.md), [FR-24/25/26](../srs/FR-24-25-26.md), [ADR-017](../adrs/ADR-017.md), [ADR-026](../adrs/ADR-026.md), [ADR-041](../adrs/ADR-041.md) |
| [US-20](US-20.md) | MCP 스키마 검증과 중립 모델 위젯 매칭 | [MCP 스키마 검증과 중립 모델 위젯 매칭 스펙](../specs/mcp-schema-widget-spec.md) · 2026-12-29 사용자 지시 · 2026-12-30 추가 지시 | [FR-06](../srs/FR-06.md), [FR-11](../srs/FR-11.md), [ADR-015](../adrs/ADR-015.md), [ADR-016](../adrs/ADR-016.md), [ADR-019](../adrs/ADR-019.md), [ADR-038](../adrs/ADR-038.md), [ADR-042](../adrs/ADR-042.md) |
| [US-21](US-21.md) | 음성 어시스턴트 모드 | [음성 어시스턴트 모드 스펙](../specs/voice-assistant-mode-spec.md) · 2026-12-30 사용자 지시 | [FR-13](../srs/FR-13.md), [FR-06](../srs/FR-06.md), [FR-17](../srs/FR-17.md), [ADR-019](../adrs/ADR-019.md) |
| [US-22](US-22.md) | MCP OAuth2 자동 설정과 CIMD | [MCP OAuth2 자동 설정과 CIMD 스펙](../specs/mcp-oauth-auto-discovery-spec.md) · 2026-12-30 사용자 지시 | [FR-11](../srs/FR-11.md), [ADR-030](../adrs/ADR-030.md), [ADR-031](../adrs/ADR-031.md), [ADR-039](../adrs/ADR-039.md) |
| [US-23](US-23.md) | MCP HTTP 사설·루프백 주소 허용과 즉시 사용 | [MCP HTTP 사설·루프백 주소 허용 스펙](../specs/mcp-private-network-trust-spec.md) · 2026-12-30 사용자 지시 | [FR-11](../srs/FR-11.md), [FR-16](../srs/FR-16.md), [ADR-006](../adrs/ADR-006.md), [ADR-017](../adrs/ADR-017.md), [ADR-030](../adrs/ADR-030.md), [ADR-039](../adrs/ADR-039.md), [ADR-041](../adrs/ADR-041.md), [ADR-043](../adrs/ADR-043.md) |
| [US-24](US-24.md) | MCP 2026-07-28 표준 프로토콜 구현과 레거시 호환 | [MCP 2026-07-28 표준 프로토콜 구현 스펙](../specs/mcp-protocol-standard-spec.md) · 2026-12-30 사용자 지시 | [FR-11](../srs/FR-11.md), [FR-16](../srs/FR-16.md), [ADR-006](../adrs/ADR-006.md), [ADR-016](../adrs/ADR-016.md), [ADR-017](../adrs/ADR-017.md), [ADR-025](../adrs/ADR-025.md), [ADR-030](../adrs/ADR-030.md), [ADR-039](../adrs/ADR-039.md), [ADR-042](../adrs/ADR-042.md), [ADR-043](../adrs/ADR-043.md), [ADR-044](../adrs/ADR-044.md) |
| [US-25](US-25.md) | MCP 프롬프트·리소스 관리와 모델 활용 | [MCP 프롬프트·리소스 관리와 모델 활용 스펙](../specs/mcp-prompts-resources-spec.md) · 2026-12-31 사용자 지시 | [FR-06](../srs/FR-06.md), [FR-11](../srs/FR-11.md), [FR-16](../srs/FR-16.md), [ADR-006](../adrs/ADR-006.md), [ADR-016](../adrs/ADR-016.md), [ADR-017](../adrs/ADR-017.md), [ADR-042](../adrs/ADR-042.md), [ADR-043](../adrs/ADR-043.md), [ADR-044](../adrs/ADR-044.md), [ADR-045](../adrs/ADR-045.md) |
| [US-26](US-26.md) | PDA 로깅 시스템 전면 개선 | [PDA 로깅 시스템 전면 개선 스펙](../specs/logging-system-overhaul-spec.md) · 2026-12-31 사용자 지시 | [FR-23](../srs/FR-23.md), [NFR-10](../srs/NFR.md), [ADR-003](../adrs/ADR-003.md), [ADR-006](../adrs/ADR-006.md), [ADR-013](../adrs/ADR-013.md), [ADR-014](../adrs/ADR-014.md), [ADR-024](../adrs/ADR-024.md), [ADR-032](../adrs/ADR-032.md), [ADR-046](../adrs/ADR-046.md), [US-13](US-13.md) |
| [US-27](US-27.md) | tinyasr 번들 온디바이스 STT Provider와 로컬 VAD | [tinyasr 번들 온디바이스 STT Provider와 로컬 VAD 스펙](../specs/tinyasr-stt-provider-spec.md) · 2026-12-31 사용자 지시 | [FR-06](../srs/FR-06.md), [FR-13](../srs/FR-13.md), [FR-14](../srs/FR-14.md), [FR-23](../srs/FR-23.md), [ADR-003](../adrs/ADR-003.md), [ADR-007](../adrs/ADR-007.md), [ADR-012](../adrs/ADR-012.md), [ADR-024](../adrs/ADR-024.md), [ADR-047](../adrs/ADR-047.md) |

## 작성 규칙

- 사용자 스토리 하나 또는 묶음 스토리는 `docs/user_story/` 아래 파일 하나에 담는다. 파일명은 묶음 번호를 쓴다(`US-01.md`).
- 제목은 `# US-NN — 제목` 형식으로 쓴다.
- 묶음 번호는 새 번호로 늘리고 기존 번호를 재사용하거나 덮어쓰지 않는다. 개별 스토리는 묶음 번호와 원본 번호를 붙여 `US-NN.M`으로 참조한다(예: `US-05.1`). 원본 번호는 재할당하지 않는다.
- 각 파일에는 출처, 원본 번호, 관련 요구사항·결정, 상태와 검증 기준을 적는다. 스토리 문장은 옮길 때 원문을 보존한다.
- 스토리를 옮긴 원본 이슈·문서에는 전체 목록 대신 해당 파일 링크를 남긴다.
- 새 스토리와 이관 절차는 [User Story 작성 지침](../agents/general/user_story_authoring.md)을 따른다.
