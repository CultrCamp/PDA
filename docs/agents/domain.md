# 도메인 문서

AI Companion은 단일 컨텍스트(single-context)로 다룬다. Main과 전문 역할은 [ADR-001](../ADR.md#adr-001-단일-개인-에이전트와-내부-전문가-fr-01020814)에 따라 같은 제품 안에서 동작한다.

단일 컨텍스트는 저장된 캐릭터가 하나라는 뜻이 아니다. [ADR-013/014](../ADR.md)와 [CSI 명세](../PDA_CSI_Research_Specification.md)에 따라 고정 character ID 아래 Live2D·성격·음성 구성을 1:1:1로 결합하고, 서버 전체에서 하나만 활성화한다. 사용자 공유 정보/업무/지식과 캐릭터별 경험/감정/관계의 scope는 [DATA_MODEL](../DATA_MODEL.md)을 따른다. 각 캐릭터를 별도 bounded context·서비스·병렬 구독 에이전트로 분리하지 않는다.

1. 구현이나 설계를 시작하기 전에 [SRS](../SRS.md), [ADR](../ADR.md), [ROADMAP](../ROADMAP.md), 작업 분야의 명세를 읽는다. 현재 단계와 관련 FR 및 ADR을 확인한다.
2. 루트에 `GLOSSARY.md`가 있으면 이슈 제목, 설계 제안, 테스트 이름에 정의된 용어를 사용한다. 용어집이 생기기 전에는 SRS와 분야별 명세의 용어를 따른다.
3. 결정 기록은 [ADR](../ADR.md)에서 확인한다. `docs/adr/`에 개별 결정 기록이 생기면 작업과 관련된 항목도 읽는다.
4. 요구사항이나 기존 결정과 충돌하면 해당 FR 또는 ADR을 명시하고 [저장소 작업 계약](../../AGENTS.md)에 따라 확인을 요청한다.
