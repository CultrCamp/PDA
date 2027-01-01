# 라이선스 고지 매니페스트

`/licenses` 페이지의 고지 데이터는 이 디렉터리의 정적 매니페스트가 단일 진실 원천이다. 런타임에 외부 네트워크나 서버 API를 조회하지 않는다.

## 구성

- `types.ts` — 분류, 항목, 제외 항목, 매니페스트 타입과 분류 순서·표시 이름
- `validation.ts` — 매니페스트 스키마, URL, HTML·스크립트 금지, 라이선스 전문 참조 검증
- `entries/project.ts` — 프로젝트 자체 고지
- `entries/webRuntime.ts` — 웹 런타임 라이브러리 고지
- `manifest.ts` — 스키마 버전·갱신 기준일·전체 항목·제외 항목
- `texts/*.txt` — 원문을 변형하지 않은 라이선스 전문
- `texts.ts` — 텍스트 자산을 `?raw`로 묶어 내보내는 모듈
- `../../tests/licenses.test.ts` — 스키마·의존성 커버리지·원문 일치 테스트

## 갱신 절차

1. 의존성·스킴·번들 자산·업스트림 구성요소가 바뀌면 해당 패키지의 실제 버전과 `LICENSE` 파일을 확인한다.
2. 라이선스 전문을 `texts/`에 원문 그대로 추가한다. 공통 라이선스와 바이트 단위로 같으면 기존 파일(`agpl-3.0.txt`, `apache-2.0.txt`)을 재사용하고, 패키지별 저작권 고지가 다르면 `mit-<패키지>.txt`처럼 별도 파일로 둔다.
3. `entries/`에 항목을 추가한다. `id`는 kebab-case로 유지하고 이름·설치 버전·라이선스 식별자·저작권 고지·`licenseTextId`·검증된 `https` 출처 URL을 기록한다. 공개 출처를 확인할 수 없으면 `sourceUrl`을 생략한다.
4. `texts.ts`에 새 텍스트 자산을 등록한다.
5. 배포 산출물에서 제외되는 항목은 `manifest.ts`의 `excluded`에 사유와 함께 기록한다. 개발 전용 의존성은 `package.json`의 직접 `devDependencies`와 일치해야 한다.
6. 내용이 바뀌면 `manifest.ts`의 `updatedAt`을 갱신 기준일(UTC `YYYY-MM-DD`)로 수정한다.
7. `apps/web`에서 `npm run lint && npm run typecheck && npm test`를 실행한다. 커버리지 테스트는 새 의존성·텍스트 누락 시 실패한다.

## 후속 분류 추가

- 서버 런타임 라이브러리(#143): `entries/serverRuntime.ts`에 `category: "server-runtime"` 항목을 추가하고 `manifest.ts`의 `entries`에 합친다. 워크스페이스 런타임 의존성과 `uv.lock`에서 개발 그룹을 제외한 닫힌 집합을 테스트로 대조한다.
- 내장 컬러 스킴(#144): `entries/colorSchemes.ts`에 `category: "color-scheme"` 항목을 추가한다. 화면 설정 고지와 같은 출처·라이선스 목록을 사용한다.
- 번들 캐릭터 자산(#144): `entries/bundledCharacters.ts`에 `category: "bundled-character"` 항목을 추가하고 각 `pack.json`·`LICENSE.md`의 저작자·라이선스와 일치시킨다.
- 업스트림·벤더 구성요소(#144): `entries/upstream.ts`에 `category: "upstream"` 항목을 추가하고 `vendor/ASSET_MANIFEST.md`와 일치시킨다.

## 제약

- `sourceUrl`은 `https`만 허용하고 `validation.ts`의 `LICENSE_SOURCE_URL_ALLOWLIST`에 등록된 호스트만 쓴다. 자격 증명과 포트를 포함하지 않는다.
- 메타데이터와 라이선스 전문에는 HTML·스크립트·`javascript:`를 넣지 않는다. 저작권 표시의 `<user@host>` 이메일은 허용한다.
- 프로젝트 항목은 확인되지 않은 공개 소스 URL을 넣지 않으므로 `sourceUrl`을 생략한다.
