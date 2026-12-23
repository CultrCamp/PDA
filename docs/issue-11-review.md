# #11 코드 리뷰

기준점: `2ed52415b8a4a14b9c4cae8e75eb8f076bb4dca0`. 첫 구현 커밋: `73c1f8a`. code-review 스킬에 따라 서로 독립된 두 검토자가 로컬 코드만 읽었다. 컴퓨터 사용 도구·브라우저·실제 Provider 호출은 사용하지 않았다.

## Standards

1. 캐릭터 음성이 공유 Provider 기본 음성과 다르면 adapter capability에서 거부됨 (ADR-013, ADR-007). **수정:** 동일한 유효 음성을 preferences/capabilities/adapter에 적용하고 캐시를 활성 묶음/Provider 버전/음성으로 재검증한다.
2. 등록 POST에 재시도 중복 방지가 없음 (DATA_MODEL의 mutation idempotency). **수정:** 필수 Idempotency-Key와 owner별 요청 해시를 0012의 character_registration에 트랜잭션으로 저장한다. 같은 요청은 기존 묶음을 반환하고 다른 내용은 409로 거부한다. UI는 응답 유실 시 같은 키를 유지한다.
3. 설정 변경 감사 기록 누락 (SECURITY §7). **수정:** 생성·기존 persona 매핑·모델 업데이트 성공 시 기존 auth_audit에 UTC/actor/target/trace/status를 같은 트랜잭션으로 추가한다. 원문·음성 설정·비밀은 기록하지 않는다.
4. 행→묶음 변환 중복 (판단에 따른 Duplicated Code 지적). **수정:** bundle_from_row를 공유한다.

후속 검토: 네 지적 모두 해결되었으며 검토 범위에서 추가 구체적인 문제를 발견하지 못했다.

## Spec

1. 캐릭터 고유 음성을 저장해도 공유 Provider의 기본 음성과 다르면 합성 불가. **수정:** 유효 음성 경로 통일 및 unit HTTP 경계에서 합성 검증.
2. 응답 유실 후 등록 재시도로 캐릭터/persona 중복 생성 또는 매핑 충돌. **수정:** owner별 요청 키·내용 비교·트랜잭션 잠금 및 동시 재시도 검증.

감정 엔진·기억 검색/TTL·전환·복제·패키지에 대한 범위 확대는 발견하지 않았다. 후속 검토에서 두 수정 모두 확인했으며 추가 차단 문제를 발견하지 못했다.

Standards 4건과 Spec 2건 모두 수정·후속 검토 완료. 양 축의 심각한 미해결 지적 없음.
