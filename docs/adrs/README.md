# Architecture Decision Records

ADR-001부터 ADR-052까지 개별 파일로 관리한다. 각 파일은 한 결정을 다루며 파일명은 결정 번호를 그대로 쓴다. 요구사항 ID는 [SRS](../srs/README.md)와 대응한다. ADR-035~037은 2026-12-31 사용자 승인(#461)으로 Accepted이며, ADR-040(2026-12-30 제안)은 사용자 검토·승인 대기 중이다. ADR-049는 2026-12-31 사용자 지시로 Accepted이며 ADR-037의 장기 연결 계약을 스트림 요청에 한해 부분 대체한다. ADR-050은 2027-01-01 사용자 지시로 Accepted이며 사용자 등록 MCP 도구의 `SERVER_WRITE` fail-closed 분류를 대체한다. ADR-042·ADR-046·ADR-050에는 2027-01-01·2027-01-02 사용자 지시로 추가 승인 섹션이 추가됐다(스키마 문서 검증 제거·사용자 MCP 결과 전달·로그 마스킹 오탐 수정). ADR-051은 2027-01-02 사용자 지시로 Accepted이며 WidgetRail 위젯의 개별·전체 수동 닫기를 결정한다. ADR-052는 2027-01-03 사용자 지시로 Accepted이며 캐릭터 카드 채우기에서 성격 말투(`tone`)와 영문 자연어 음성 스타일 설명(`voice_style_description`)을 한 번에 생성·저장하고 TTS Provider `voice.style` 수동 입력(ADR-020)을 유지한다.

| ID | 제목 | 요구사항 |
| --- | --- | --- |
| [ADR-001](ADR-001.md) | 단일 개인 에이전트와 내부 전문가 | FR-01/02/08/14 |
| [ADR-002](ADR-002.md) | 런타임과 기술 경계 | FR-09/25 |
| [ADR-003](ADR-003.md) | AI Provider 통합 및 단일 슬롯 제한 | FR-06/09/14/17/23 |
| [ADR-004](ADR-004.md) | 스케줄링과 이벤트 | FR-05/07/14/18 |
| [ADR-005](ADR-005.md) | 메모리·인격·감정 | FR-03/04/10/15/21/22 |
| [ADR-006](ADR-006.md) | 도구/보안 정책 | FR-01/11/12/16/26/27 |
| [ADR-007](ADR-007.md) | UI/실시간/음성 | FR-04/06/13/17/18 |
| [ADR-008](ADR-008.md) | 분산 배포·경량 비상 저장소 | FR-19/20/26 |
| [ADR-009](ADR-009.md) | 릴리스와 라이선스 | FR-24/25/26 |
| [ADR-010](ADR-010.md) | 구현 중 확정할 운영 세부값 | — |
| [ADR-011](ADR-011.md) | 감정 엔진과 활성 대화는 각각 하나만 운영 | FR-04/06/10/13/15 |
| [ADR-012](ADR-012.md) | OpenAI-compatible 단일 AI 소스 통합 및 비-AI 설정 분리 | FR-06/09/11/14/18/23 |
| [ADR-013](ADR-013.md) | 캐릭터 결합과 상태 소유권 | FR-03/04/10/13/15/21/22 |
| [ADR-014](ADR-014.md) | Character Speech Interface와 표현 제어 | FR-03/04/06/13/15/21/23 |
| [ADR-015](ADR-015.md) | 위젯 엔진과 structured 응답 | FR-06/07/11/13/17, NFR-05/10 |
| [ADR-016](ADR-016.md) | MCP 관리자와 데이터소스별 독립 MCP | FR-01/02/07/08/09/11/13/16, NFR-05/08 |
| [ADR-017](ADR-017.md) | 사용자 책임·즉시 사용·활성/비활성 제어 | FR-01/02/06/11/16, NFR-05 |
| [ADR-018](ADR-018.md) | 레이아웃 팩과 컬러 스킴 | FR-13 |
| [ADR-019](ADR-019.md) | 채팅 화면 UI 아키텍처 및 멀티 디바이스 컴포넌트 계약 | FR-01/02/06/07/10/13/14/17/21 |
| [ADR-020](ADR-020.md) | 캐릭터 카드 채우기에서 말하기 스타일 제외 | FR-03/21 |
| [ADR-021](ADR-021.md) | 메일 송수신 라이브러리와 용도별 정책 | FR-11/16/18, NFR-05/08 |
| [ADR-022](ADR-022.md) | MCP 입력 데이터의 디시전 모델 필터링과 프로바이더 어댑터 계층 | FR-11/16, NFR-05/13 |
| [ADR-023](ADR-023.md) | SQLAlchemy 전면 도입, 비동기 Alembic 마이그레이션, raw SQL 금지 | FR-09/24~26, NFR-05/10 |
| [ADR-024](ADR-024.md) | 프로바이더 공용 요청 큐와 스트리밍 수명 | FR-14/23, NFR-03/10 |
| [ADR-025](ADR-025.md) | 번들 MCP와 MCP 목록 | FR-01/02/07/08/11/13/16, NFR-05/13 |
| [ADR-026](ADR-026.md) | 초기 설정 페이지와 설치용 YAML 생성 | FR-24/25/26 |
| [ADR-027](ADR-027.md) | Adopt Semantic Design Tokens for the Theme System | FR-13, NFR-14 |
| [ADR-028](ADR-028.md) | 라이선스·출처 고지 페이지 | FR-13/24/25/26 |
| [ADR-029](ADR-029.md) | 사용자 작업(Agentic Task) 자율 실행 | FR-28 |
| [ADR-030](ADR-030.md) | MCP HTTP 인증 방식과 write-only 비밀값·STDIO 작업 디렉터리 제한 | FR-11, NFR-05/08/13 |
| [ADR-031](ADR-031.md) | MCP 연동 관리 화면과 상태 계약 | FR-11, FR-13, NFR-05/08/13 |
| [ADR-032](ADR-032.md) | 디버그용 콘텍스트 캡처와 내보내기 | FR-13, NFR-10 |
| [ADR-033](ADR-033.md) | 서버 전역 IANA 타임존 설정 | FR-02/05/11/18/24~26 |
| [ADR-034](ADR-034.md) | 다국어 UI와 서버 언어 설정 | FR-13 |
| [ADR-035](ADR-035.md) | 지속적 디바이스 바인딩 서버 상태 기반 세션 인증 | FR-12/26/27, NFR-15 |
| [ADR-036](ADR-036.md) | 인증 상태의 정규화된 PostgreSQL 저장소 | FR-12/26/27, NFR-15 |
| [ADR-037](ADR-037.md) | 디바이스 소유 증명과 인증 보증 수준 | FR-12/26/27, NFR-15 |
| [ADR-038](ADR-038.md) | WidgetRail 전용 위젯 표시와 placement 제거 | FR-06/11/13 |
| [ADR-039](ADR-039.md) | MCP HTTP endpoint allowlist 제거와 즉시 사용 | FR-11/16 |
| [ADR-040](ADR-040.md) | 범용 Preflight Request 및 모델별 Reasoning Effort 제어 (제안) | FR-06/10/11/13/14/23, NFR-03/10 |
| [ADR-041](ADR-041.md) | FileStorageProvider와 영속 파일 저장소 설정 | FR-17/24~26 |
| [ADR-042](ADR-042.md) | MCP 스키마 검증과 자동 위젯 매칭 | FR-06/11/13, NFR-05/10/13 |
| [ADR-043](ADR-043.md) | MCP HTTP 사설·루프백 주소 신뢰와 allow_private_network 의존 제거 | FR-11/16 |
| [ADR-044](ADR-044.md) | MCP 2026-07-28 표준 프로토콜 구현과 레거시 폴백 | FR-11 |
| [ADR-045](ADR-045.md) | MCP 프롬프트·리소스 관리와 모델 활용 | FR-06/11/16 |
| [ADR-046](ADR-046.md) | PDA 통합 로깅 아키텍처, server.logging 설정 자동 보완 및 양방향 감사 연계 | FR-23, NFR-10 |
| [ADR-047](ADR-047.md) | tinyasr 번들 온디바이스 STT Provider와 로컬 VAD | FR-06/13/14/23 |
| [ADR-048](ADR-048.md) | OpenAI 호환 `/realtime` Provider와 서버 WebRTC·WebSocket 전송 | FR-06/14/23 |
| [ADR-049](ADR-049.md) | 신뢰 기기 스트림 연결의 연결 티켓 면제와 요청 식별 로깅 | FR-12/23, NFR-10 |
| [ADR-050](ADR-050.md) | 사용자 등록 MCP 도구 허용과 중립 LLM Permission filter | FR-11/16, NFR-05 |
| [ADR-051](ADR-051.md) | WidgetRail 위젯 수동 닫기 | FR-06/13 |
| [ADR-052](ADR-052.md) | 캐릭터 카드 채우기에서 Voice Style Description 동시 생성 및 저장 | FR-03/21 |

## 작성 규칙

- 새 결정은 다음 번호로 `ADR-NNN.md` 파일을 만든다. 기존 번호를 재사용하거나 기존 파일을 덮어쓰지 않는다.
- 제목은 `# ADR-NNN: 제목 (요구사항)` 형식으로 쓰고, 아래 표에 행을 추가한다.
- 한 결정의 후속 변경은 새 번호를 만들기 전에 기존 파일에 추가 섹션을 붙인다. 다른 결정의 파일에 붙이지 않는다.
- Accepted 상태와 근거 날짜, 검증 기준, 범위 밖을 파일 안에 명시한다.
- 관련 결정은 `ADR-NNN` ID로 참조하고, 상세 연결은 상대 링크로 건다.
