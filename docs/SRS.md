# PDA — Software Requirements Specification

문서 버전: 1.22 | 기준일: 2027-01-03 (KST) | 상태: 요구사항 확정·CSI/캐릭터 결합/위젯 엔진·데이터소스 MCP 변경 사용자 승인. FR-03에 캐릭터 카드 채우기의 성격 말투(`tone`)와 영문 자연어 음성 스타일 설명(`voice_style_description`) 동시 생성·저장 요구사항 반영(2027-01-03 사용자 지시, ADR-052 Accepted; US-35). FR-11에 MCP OAuth2 콜백 리디렉트 처리(owner 세션 없는 공개 콜백·단일 사용 state 바인딩·설정 origin redirect URI) 반영(2027-01-02 사용자 지시, ADR-030 추가 승인; US-22). FR-13에 WidgetRail 위젯 수동 닫기 요구사항(FR-13.57) 반영(2027-01-02 사용자 지시, ADR-051 Accepted; US-32). FR-11에 MCP 스키마 소비(스키마 문서 검증 제거·이해하는 제약만 인스턴스 검증)와 사용자 등록 MCP 결과 전달·민감 키 제거·크기 상한 반영(2027-01-01·2027-01-02 사용자 지시, ADR-042·ADR-050 추가 승인; US-31). FR-11·FR-16에 사용자 등록 MCP 도구 허용과 중립 LLM Permission filter 반영(2027-01-01 사용자 지시, ADR-050 Accepted; 사용자 등록 MCP 도구 `USER_MCP` 분류·호출별 Permission filter·fail closed). FR-12/26/27 지속적 디바이스 바인딩 세션 인증 요구사항 사용자 승인 반영(#461, ADR-035~037 Accepted; OIDC 요구사항 범위 제외, FR-12.40 Level 0 예외·FR-12.85 복구 즉시 폐기·FR-12.126~127 즉시 삭제·백업 복원 롤백). FR-11에 MCP HTTP 사설·루프백 주소 허용과 `server.allow_private_network` 의존 제거 반영(ADR-043 승인). FR-11에 MCP 2026-07-28 표준 프로토콜 구현과 레거시 폴백 반영(ADR-044 승인). FR-11에 MCP OAuth2 자동 설정과 CIMD 반영(ADR-030 추가 승인). FR-13·NFR-14에 의미론적 디자인 토큰 기반 테마 요구사항 반영(ADR-027 승인). FR-13·FR-24/25/26에 라이선스·출처 고지 페이지 요구사항 반영(ADR-028 승인). FR-28 자율 작업(Agentic Task) 요구사항 반영(ADR-029 승인). FR-11에 MCP 연동 관리 화면·인증·비밀값 요구사항 반영(ADR-030/031 승인). FR-13에 Normal/SFW 화면 모드 변경 반영(ADR-019 추가 승인). FR-13·FR-06에 음성 어시스턴트 모드 요구사항 반영(ADR-019 추가 승인). FR-12/26/27에 지속적 디바이스 바인딩 세션 인증 하위 요구사항 FR-12.1~131·NFR-15 반영(2026-12-31 사용자 승인 #461, ADR-035~037 Accepted). FR-06/13/14/23에 범용 Preflight Request 및 모델별 Reasoning Effort 제어 요구사항 반영(2026-12-30 설계 제안, ADR-040 사용자 검토·승인 대기). FR-06/13/14/23에 tinyasr 번들 온디바이스 STT Provider와 로컬 VAD 요구사항 반영(2026-12-31 사용자 지시, ADR-047 Accepted; 컨테이너 전체 모델·사용자 언어 설정별 로드·영어 기본 초기 모델·자동 감지·VAD 항상 사용 포함). FR-06/14/23에 OpenAI 호환 `/realtime` Provider와 서버 WebRTC·WebSocket 전송 요구사항 반영(2026-12-31 사용자 지시, ADR-048 Accepted; stt·llm·tts 기본 capability·vision 선택, 서버↔Provider WebRTC·WebSocket, 턴 단위 통합 세션)
프로젝트명은 PDA이다. 최종 서비스명·캐릭터명·외형은 별도 설정으로 관리한다.

요구사항은 [docs/srs/](srs/README.md)에 항목별 파일로 분산되어 있다. 이 문서는 전체 목록과 진입점이다.

- [목적과 범위와 규범어](srs/overview.md)
- [비기능·검증 기준 (NFR)](srs/NFR.md)
- [외부 참고 및 제약](srs/references.md)

## 기능 요구사항

### 사용자, 시스템 경계, 권한
- [FR-01 — 인프라 L2](srs/FR-01.md)
- [FR-02 — 개인 비서](srs/FR-02.md)
- [FR-16 — 업무 권한](srs/FR-16.md)

### 인격과 기억
- [FR-03 — 성장형 인격](srs/FR-03.md)
- [FR-04/15 — 감정 엔진](srs/FR-04-15.md)
- [FR-10 — 메모리 정책](srs/FR-10.md)
- [FR-21 — 캐릭터](srs/FR-21.md)
- [FR-22 — 지식 관리](srs/FR-22.md)

### 대화·음성·인식
- [FR-06](srs/FR-06.md)
- [FR-17](srs/FR-17.md)

### 능동적 행동·모니터링·알림
- [FR-05](srs/FR-05.md)
- [FR-07](srs/FR-07.md)
- [FR-18](srs/FR-18.md)

### 에이전트·도구·스케줄링
- [FR-08](srs/FR-08.md)
- [FR-11](srs/FR-11.md)
- [FR-14](srs/FR-14.md)
- [FR-28 — 자율 작업(Agentic Task)](srs/FR-28.md)

### 클라이언트, 인증
- [FR-13](srs/FR-13.md)
- [FR-12/26/27 — 인증](srs/FR-12-26-27.md)

### 기술·운영·배포
- [FR-09](srs/FR-09.md)
- [FR-19/20](srs/FR-19-20.md)
- [FR-23](srs/FR-23.md)
- [FR-24/25/26 — 개발·배포·설치](srs/FR-24-25-26.md)

## 규범어와 추적

- MUST: 필수 요구사항. SHOULD: 권장 기본값, 변경 시 ADR 기록. MAY: 선택 기능.
- 각 요구사항 ID는 최초 Grilling 01~27과 동일한 번호이며, 뒤의 하위 번호로 분해한다. CSI 후속 인터뷰 Q1~Q38은 [연구 명세](specs/PDA_CSI_Research_Specification.md)에 별도로 추적하며 기존 FR 번호를 재할당하지 않는다.
- 이 문서의 요구사항 및 상위 금지 정책은 구현 문서의 예시보다 우선한다. 충돌은 임의로 해결하지 않고 질문 또는 ADR로 기록한다.
- 항목별 아직 미확정인 수치·제품명·개별 모델 ID는 설정값 또는 검증 과제로 둔다.
