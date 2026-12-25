# 도메인 문서

AI Companion은 단일 컨텍스트(single-context)로 다룬다. Main과 전문 역할은 [ADR-001](../adrs/ADR-001.md)에 따라 같은 제품 안에서 동작한다.

단일 컨텍스트는 저장된 캐릭터가 하나라는 뜻이 아니다. [ADR-013](../adrs/ADR-013.md), [ADR-014](../adrs/ADR-014.md)와 [CSI 명세](../PDA_CSI_Research_Specification.md)에 따라 고정 character ID 아래 Live2D·성격·음성 구성을 1:1:1로 결합하고, 서버 전체에서 하나만 활성화한다. 사용자 공유 정보/업무/지식과 캐릭터별 경험/감정/관계의 scope는 [DATA_MODEL](../DATA_MODEL.md)을 따른다. 각 캐릭터를 별도 bounded context·서비스·병렬 구독 에이전트로 분리하지 않는다.

1. 구현이나 설계를 시작하기 전에 [SRS](../srs/README.md), [ADR](../adrs/README.md), [User Story](../user_story/README.md), [ROADMAP](../ROADMAP.md), 작업 분야의 명세를 읽는다. 요구사항은 `docs/srs/FR-NN.md`, 결정은 `docs/adrs/ADR-NNN.md`, 사용자 스토리는 `docs/user_story/US-NN.md` 파일 단위로 확인한다. 현재 단계와 관련 FR, ADR 및 US를 확인한다.
2. 루트에 `GLOSSARY.md`가 있으면 이슈 제목, 설계 제안, 테스트 이름에 정의된 용어를 사용한다. 용어집이 생기기 전에는 SRS와 분야별 명세의 용어를 따른다.
3. 결정 기록은 [ADR](../adrs/README.md) 목록에서 확인한다. 작업과 관련된 항목은 `docs/adrs/ADR-NNN.md` 개별 파일을 읽는다. 요구사항은 [SRS](../srs/README.md) 목록에서 `docs/srs/` 파일을 읽는다. 사용자 스토리는 [User Story](../user_story/README.md) 목록에서 `docs/user_story/` 파일을 읽는다.
4. 요구사항이나 기존 결정이 사용자의 최신 지시와 충돌하면 해당 FR·ADR 파일을 최신 지시에 맞춰 동기화한다. 운영 중 별도 확인 대기 단계를 요구하지 않는다. 실행에 필요한 값이 모호한 경우에만 질문한다.
5. ADR·SRS·User Story 작성과 handoff 작성은 [ADR 작성 지침](general/adr_authoring.md), [SRS 작성 지침](general/srs_authoring.md), [User Story 작성 지침](general/user_story_authoring.md), [Handoff 작성 지침](general/handoff_authoring.md)을 따른다.

제품의 등록·설정·사용·테스트에 관한 운영 원칙은 [ADR-017](../adrs/ADR-017.md)을 따른다. 캐릭터팩·Provider를 포함해 종류별 별도 심사 대기 절차를 두지 않는다.
