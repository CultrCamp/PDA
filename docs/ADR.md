# Architecture Decision Record — PDA

ADR은 [docs/adrs/](adrs/README.md)에 결정별 파일로 분산되어 있다. `ADR-NNN` ID는 유지하며, 요구사항 ID는 [SRS](srs/README.md)와 대응한다.

| ID | 제목 | 요구사항 |
| --- | --- | --- |
| [ADR-001](adrs/ADR-001.md) | 단일 개인 에이전트와 내부 전문가 | FR-01/02/08/14 |
| [ADR-002](adrs/ADR-002.md) | 런타임과 기술 경계 | FR-09/25 |
| [ADR-003](adrs/ADR-003.md) | AI Provider 통합 및 단일 슬롯 제한 | FR-06/09/14/17/23 |
| [ADR-004](adrs/ADR-004.md) | 스케줄링과 이벤트 | FR-05/07/14/18 |
| [ADR-005](adrs/ADR-005.md) | 메모리·인격·감정 | FR-03/04/10/15/21/22 |
| [ADR-006](adrs/ADR-006.md) | 도구/보안 정책 | FR-01/11/12/16/26/27 |
| [ADR-007](adrs/ADR-007.md) | UI/실시간/음성 | FR-04/06/13/17/18 |
| [ADR-008](adrs/ADR-008.md) | 분산 배포·경량 비상 저장소 | FR-19/20/26 |
| [ADR-009](adrs/ADR-009.md) | 릴리스와 라이선스 | FR-24/25/26 |
| [ADR-010](adrs/ADR-010.md) | 구현 중 확정할 운영 세부값 | — |
| [ADR-011](adrs/ADR-011.md) | 감정 엔진과 활성 대화는 각각 하나만 운영 | FR-04/06/10/13/15 |
| [ADR-012](adrs/ADR-012.md) | OpenAI-compatible 단일 AI 소스 통합 및 비-AI 설정 분리 | FR-06/09/11/14/18/23 |
| [ADR-013](adrs/ADR-013.md) | 캐릭터 결합과 상태 소유권 | FR-03/04/10/13/15/21/22 |
| [ADR-014](adrs/ADR-014.md) | Character Speech Interface와 표현 제어 | FR-03/04/06/13/15/21/23 |
| [ADR-015](adrs/ADR-015.md) | 위젯 엔진과 structured 응답 | FR-06/07/11/13/17, NFR-05/10 |
| [ADR-016](adrs/ADR-016.md) | MCP 관리자와 데이터소스별 독립 MCP | FR-01/02/07/08/09/11/13/16, NFR-05/08 |
| [ADR-017](adrs/ADR-017.md) | 사용자 책임·즉시 사용·활성/비활성 제어 | FR-01/02/06/11/16, NFR-05 |
| [ADR-018](adrs/ADR-018.md) | 레이아웃 팩과 컬러 스킴 | FR-13 |
| [ADR-019](adrs/ADR-019.md) | 채팅 화면 UI 아키텍처 및 멀티 디바이스 컴포넌트 계약 | FR-01/02/06/07/10/13/14/17/21 |
| [ADR-020](adrs/ADR-020.md) | 캐릭터 카드 채우기에서 말하기 스타일 제외 | FR-03/21 |
| [ADR-021](adrs/ADR-021.md) | 메일 송수신 라이브러리와 용도별 정책 | FR-11/16/18, NFR-05/08 |
| [ADR-022](adrs/ADR-022.md) | MCP 입력 데이터의 디시전 모델 필터링과 프로바이더 어댑터 계층 | FR-11/16, NFR-05/13 |
| [ADR-023](adrs/ADR-023.md) | SQLAlchemy 전면 도입, 비동기 Alembic 마이그레이션, raw SQL 금지 | FR-09/24~26, NFR-05/10 |
| [ADR-024](adrs/ADR-024.md) | 프로바이더 공용 요청 큐와 스트리밍 수명 | FR-14/23, NFR-03/10 |
| [ADR-025](adrs/ADR-025.md) | 번들 MCP와 MCP 목록 | FR-01/02/07/08/11/13/16, NFR-05/13 |
| [ADR-026](adrs/ADR-026.md) | 초기 설정 페이지와 설치용 YAML 생성 | FR-24/25/26 |
| [ADR-027](adrs/ADR-027.md) | Adopt Semantic Design Tokens for the Theme System | FR-13, NFR-14 |
| [ADR-028](adrs/ADR-028.md) | 라이선스·출처 고지 페이지 | FR-13/24/25/26 |
| [ADR-029](adrs/ADR-029.md) | 사용자 작업(Agentic Task) 자율 실행 | FR-28 |
| [ADR-030](adrs/ADR-030.md) | MCP HTTP 인증 방식과 write-only 비밀값·STDIO 작업 디렉터리 제한 | FR-11, NFR-05/08/13 |
| [ADR-031](adrs/ADR-031.md) | MCP 연동 관리 화면과 상태 계약 | FR-11, FR-13, NFR-05/08/13 |
| [ADR-032](adrs/ADR-032.md) | 디버그용 콘텍스트 캡처와 내보내기 | FR-13, NFR-10 |
| [ADR-033](adrs/ADR-033.md) | 서버 전역 IANA 타임존 설정 | FR-02/05/11/18/24~26 |
| [ADR-034](adrs/ADR-034.md) | 다국어 UI와 서버 언어 설정 | FR-13 |
| [ADR-035](adrs/ADR-035.md) | 지속적 디바이스 바인딩 서버 상태 기반 세션 인증 | FR-12/26/27, NFR-15 |
| [ADR-036](adrs/ADR-036.md) | 인증 상태의 정규화된 PostgreSQL 저장소 | FR-12/26/27, NFR-15 |
| [ADR-037](adrs/ADR-037.md) | 디바이스 소유 증명과 인증 보증 수준 | FR-12/26/27, NFR-15 |
| [ADR-038](adrs/ADR-038.md) | WidgetRail 전용 위젯 표시와 placement 제거 | FR-06/11/13 |
| [ADR-039](adrs/ADR-039.md) | MCP HTTP endpoint allowlist 제거와 즉시 사용 | FR-11/16 |
| [ADR-040](adrs/ADR-040.md) | 범용 Preflight Request 및 모델별 Reasoning Effort 제어 (제안) | FR-06/10/11/13/14/23, NFR-03/10 |
| [ADR-041](adrs/ADR-041.md) | FileStorageProvider와 영속 파일 저장소 설정 | FR-17/24~26 |
| [ADR-042](adrs/ADR-042.md) | MCP 스키마 검증과 자동 위젯 매칭 | FR-06/11/13, NFR-05/10/13 |
| [ADR-043](adrs/ADR-043.md) | MCP HTTP 사설·루프백 주소 신뢰와 allow_private_network 의존 제거 | FR-11/16 |
| [ADR-044](adrs/ADR-044.md) | MCP 2026-07-28 표준 프로토콜 구현과 레거시 폴백 | FR-11 |
| [ADR-045](adrs/ADR-045.md) | MCP 프롬프트·리소스 관리와 모델 활용 | FR-06/11/16 |
| [ADR-046](adrs/ADR-046.md) | PDA 통합 로깅 아키텍처, server.logging 설정 자동 보완 및 양방향 감사 연계 | FR-23, NFR-10 |
| [ADR-047](adrs/ADR-047.md) | tinyasr 번들 온디바이스 STT Provider와 로컬 VAD | FR-06/13/14/23 |
| [ADR-048](adrs/ADR-048.md) | OpenAI 호환 `/realtime` Provider와 서버 WebRTC·WebSocket 전송 | FR-06/14/23 |
| [ADR-049](adrs/ADR-049.md) | 신뢰 기기 스트림 연결의 연결 티켓 면제와 요청 식별 로깅 | FR-12/23, NFR-10 |
| [ADR-050](adrs/ADR-050.md) | 사용자 등록 MCP 도구 허용과 중립 LLM Permission filter | FR-11/16, NFR-05 |
| [ADR-051](adrs/ADR-051.md) | WidgetRail 위젯 수동 닫기 | FR-06/13 |
| [ADR-052](adrs/ADR-052.md) | 캐릭터 카드 채우기에서 Voice Style Description 동시 생성 및 저장 | FR-03/21 |

## 상태와 번호

- Accepted = 사용자 확정 방향. 구현 상세 예시는 검증 후 조정한다. 구현·성능 검증 완료를 의미하지 않는다.
- 번호 배정: 원본 작업 폴더의 별도 승인 결정에서 ADR-011/012를 이미 사용하고 있어 캐릭터/CSI 결정은 ADR-013/014로 배정했다. 기존 결정 번호나 원본 작업 폴더의 파일을 덮어쓰지 않는다.
- 결정별 상세 내용, 검증 기준, 범위 밖은 각 파일을 본다.
