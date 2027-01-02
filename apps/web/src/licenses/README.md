# 라이선스 고지 매니페스트

`/licenses` 페이지의 고지 데이터는 이 디렉터리의 정적 매니페스트가 단일 진실 원천이다. 런타임에 외부 네트워크나 서버 API를 조회하지 않는다.

## 구성

- `types.ts` — 분류, 항목, 제외 항목, 매니페스트 타입과 분류 순서·표시 이름
- `validation.ts` — 매니페스트 스키마, URL, HTML·스크립트 금지, 라이선스 전문 참조 검증
- `entries/project.ts` — 프로젝트 자체 고지
- `entries/webRuntime.ts` — 웹 런타임 라이브러리 고지
- `entries/serverRuntime.ts` — 서버 런타임 라이브러리 고지(생성 파일)
- `entries/colorSchemes.ts` — 내장 컬러 스킴 고지(`BUILTIN_THEME_LICENSE_NOTICES`·`BUILTIN_THEME_PRESETS`에서 파생)
- `entries/bundledCharacters.ts` — 번들 캐릭터 자산 고지
- `entries/upstream.ts` — 업스트림·벤더 구성요소 고지
- `manifest.ts` — 스키마 버전·갱신 기준일·전체 항목·제외 항목
- `texts/*.txt` — 원문을 변형하지 않은 기본 라이선스 전문
- `texts/schemes/*.txt` — 내장 컬러 스킴의 MIT 라이선스 전문
- `texts/models/*.txt` — 번들 캐릭터 `LICENSE.md` 원문 바이트 복사본
- `texts/server/*.txt` — 서버 런타임 패키지의 원문 라이선스 전문(생성 파일)
- `texts/web/*.txt` — 웹 런타임 패키지의 원문 라이선스 전문(바이트 동일 사본은 첫 패키지 id로 공유)
- `texts.ts` — 텍스트 자산을 `?raw`로 묶어 내보내는 모듈
- `serverTexts.ts` — 서버 런타임 텍스트 자산을 `?raw`로 묶어 내보내는 모듈(생성 파일)
- `../../scripts/extract-server-licenses.py` — 서버 런타임 고지 생성 스크립트
- `../../tests/licenses.test.ts` — 스키마·의존성 커버리지·원문 일치 테스트
- `../../../../tests/test_server_runtime_licenses.py` — 서버 런타임 커버리지·원문 일치 테스트

## 서버 런타임 라이브러리 고지

서버 컨테이너에 포함되는 Python 런타임 의존성 고지는 `uv.lock`과 설치된 배포 메타데이터에서 생성한다.

```bash
uv run --locked python apps/web/scripts/extract-server-licenses.py
```

- 고정 대상 환경은 Linux/CPython 3.15(`sys_platform=linux`, `platform_system=Linux`, `os_name=posix`, `implementation_name=cpython`, `platform_python_implementation=CPython`, `python_version=3.15`, `python_full_version=3.15.0`)이다.
- `uv.lock`의 `[manifest].members` 워크스페이스 구성원 22개에서 시작해 `dependencies`와 요청된 `optional-dependencies` extra를 너비 우선 탐색한다. `dev-dependencies`는 절대 따라가지 않으며, 알 수 없는 마커 변수·문법은 오류로 처리한다.
- 탐색으로 도달한 `source.registry` 제3자 패키지를 이름순으로 모두 항목화한다. 현재 기준 79개 항목이 생성되며 `httpx2`를 포함한다.
- 라이선스 식별자는 `METADATA`의 `License-Expression`, SPDX 형식의 `License` 헤더, 검증된 명시적 보정(`aiosqlite`, `exceptiongroup`, `fido2`, `jinja2`, `markdown-it-py`, `mdurl`, `pyperclip`) 순서로 결정한다.
- 저작권 고지는 선택한 라이선스 파일에서 `Copyright`로 시작하는 줄을 수집해 플레이스홀더(`[yyyy]`, `CURRENT_YEAR`, `YOUR_NAME`, `name of copyright owner`)를 제외하고, 이메일이 아닌 `<...>` 구간을 제거한 뒤 대소문자 구분 없이 중복 제거한다. 고지가 없으면 `Author`, `Author-email`, `Maintainer`, `Maintainer-email` 중 첫 값으로 대체한다.
- 출처 URL은 `METADATA`의 `Project-URL`·`Home-page`에서 검증된 `https://github.com/<owner>/<repo>`를 추출한다. `.git`, 끝 `/`, `/tree/...`, `/blob/...`은 저장소 루트로 정규화하고, `py-key-value-aio`는 검증된 보정 URL을 사용한다. 모든 항목에 유효한 GitHub URL이 있어야 한다.
- 라이선스 파일은 `*.dist-info/licenses/**`(파일명이 `AUTHORS*`, `README*`, `NOTICE*`인 파일 제외)와 `*.dist-info/` 바로 아래의 `LICENSE*`, `LICENCE*`, `COPYING*`에서 고른다. POSIX 경로순으로 정렬해 같은 패키지 안의 동일 바이트 파일을 중복 제거하고 `\n\n`으로 이어 붙인다.
- `fastmcp-slim`은 배포 휠에 별도 라이선스 파일이 없어 동일 저장소·버전인 `fastmcp`의 라이선스 원문을 사용하고 항목에 사유를 기록한다.
- 패키지 간 및 기존 `texts/*.txt`와의 중복은 SHA-256으로 판정한다. 기존 최상위 파일과 바이트가 같으면 그 파일 이름(`apache-2.0` 등)을 재사용하고, 아니면 처음 등장한 패키지의 `server-<name>` id로 원문 바이트를 `texts/server/<id>.txt`에 그대로 기록한다.
- `.gitattributes`의 `apps/web/src/licenses/texts/** -text`로 라이선스 원문의 CRLF/LF 바이트를 Git이 변환하지 않게 유지한다.
- 생성 파일에는 절대 경로나 개인·환경 정보를 기록하지 않는다.

### 제외 항목

서버 런타임 탐색에서 제외되는 제3자 패키지는 `manifest.ts`의 `excluded`에 사유와 함께 기록한다.

- 개발 전용 Python 의존성 10개: `colorama`, `execnet`, `fakeredis`, `iniconfig`, `pluggy`, `pytest`, `pytest-xdist`, `ruff`, `sortedcontainers`, `ty`. 사유는 `개발 전용 Python 의존성 (서버 배포 산출물 미포함)`이며 `dev-python-<name>` id를 사용한다.
- 플랫폼 조건부 의존성 2개: `pywin32`(Windows 전용), `httpx2-jsfetch`(Emscripten 전용). Linux 서버 배포 산출물에 포함되지 않으며 `platform-pywin32`, `platform-httpx2-jsfetch` id와 `플랫폼`을 포함한 사유를 사용한다.

## 갱신 절차

1. 의존성·스킴·번들 자산·업스트림 구성요소가 바뀌면 해당 패키지의 실제 버전과 `LICENSE` 파일을 확인한다.
2. 서버 런타임 Python 의존성이 바뀌면 `uv run --locked python apps/web/scripts/extract-server-licenses.py`를 실행해 `entries/serverRuntime.ts`, `serverTexts.ts`, `texts/server/*.txt`를 갱신한다.
3. 라이선스 전문을 `texts/`에 원문 그대로 추가한다. 공통 라이선스와 바이트 단위로 같으면 기존 파일(`agpl-3.0.txt`, `apache-2.0.txt`)을 재사용하고, 패키지별 저작권 고지가 다르면 `mit-<패키지>.txt`처럼 별도 파일로 둔다.
4. `entries/`에 항목을 추가한다. `id`는 kebab-case로 유지하고 이름·설치 버전·라이선스 식별자·저작권 고지·`licenseTextId`·검증된 `https` 출처 URL을 기록한다. 공개 출처를 확인할 수 없으면 `sourceUrl`을 생략한다.
5. `texts.ts`에 새 텍스트 자산을 등록한다. 서버 런타임 텍스트는 생성된 `serverTexts.ts`를 통해 병합한다.
6. 배포 산출물에서 제외되는 항목은 `manifest.ts`의 `excluded`에 사유와 함께 기록한다. 개발 전용 의존성은 `package.json`의 직접 `devDependencies`와 일치해야 한다.
7. 내용이 바뀌면 `manifest.ts`의 `updatedAt`을 갱신 기준일(UTC `YYYY-MM-DD`)로 수정한다.
8. `apps/web`에서 `npm run lint && npm run typecheck && npm test`를 실행하고, 루트에서 `uv run --locked pytest tests/test_server_runtime_licenses.py`를 실행한다. 커버리지 테스트는 새 의존성·텍스트 누락 시 실패한다.

### 웹 런타임 라이브러리 갱신

- `entries/webRuntime.ts`는 `apps/web/package.json`의 `dependencies`에서 시작해 `package-lock.json`의 `dependencies`·`optionalDependencies`를 따라간 프로덕션 클로저 전체와 `@pda/live2d-adapter`의 런타임 클로저(`@mediapipe/tasks-vision`, `pinyin-pro`)를 항목화한다. `devDependencies`라도 프로덕션 클로저에 포함되면(예: `@types/hast`, `@types/mdast`) 제외하지 않고 런타임 항목으로 고지한다.
- 각 패키지의 설치 버전·라이선스는 `package-lock.json`과 일치시키고, 저작권 고지는 설치된 라이선스 파일의 `Copyright` 줄에서 가져온다. `sourceUrl`은 설치된 `package.json`의 `repository`를 `https://github.com/<owner>/<repo>` 루트로 정규화한 값과 일치시킨다.
- 라이선스 원문은 설치된 패키지의 라이선스 파일을 바이트 그대로 `texts/web/web-<패키지>.txt`에 복사하고, 바이트가 같은 원문은 첫 패키지의 id를 공유한다. `texts.ts`에 등록한다.

### 내장 컬러 스킴 갱신

- `entries/colorSchemes.ts`는 `apps/web/src/appearance.ts`의 `BUILTIN_THEME_LICENSE_NOTICES`와 `BUILTIN_THEME_PRESETS`에서 항목을 파생한다. 스킴 이름·출처 URL·라이선스·저작권 고지를 이 파일에 하드코딩하지 않는다.
- 스킴을 추가하거나 고지가 바뀌면 `appearance.ts`의 `BUILTIN_THEME_LICENSE_NOTICES`를 먼저 갱신한다. MIT 스킴이면 `texts/schemes/mit-<slug>.txt`를 추가하고 `texts.ts`에 등록한다. `Apache-2.0`은 기존 `texts/apache-2.0.txt`를 재사용한다.
- 항목 `version`은 해당 스킴의 프리셋 수와 이름을 `BUILTIN_THEME_PRESETS`에서 자동으로 계산한다.

### 번들 캐릭터 자산 갱신

- `entries/bundledCharacters.ts`는 `vendor/ASSET_MANIFEST.md` §3과 각 `apps/web/public/models/<id>/pack.json`·`LICENSE.md`에 일치시킨다.
- 라이선스 전문은 각 모델의 `LICENSE.md`를 바이트 그대로 `texts/models/model-<id>.txt`에 복사하고 `texts.ts`에 등록한다.
- 표시 이름·고정 커밋·라이선스·저작자·파츠 수와 금지 조건을 `notes`에 기록한다.

### 업스트림·벤더 구성요소 갱신

- `entries/upstream.ts`는 `vendor/ASSET_MANIFEST.md` §1의 고정 버전·커밋·라이선스와 일치시킨다.
- `banana-live2d-player`는 `web-runtime`이 아니라 `upstream` 분류로 고지한다.
- `vendor/ASSET_MANIFEST.md` §2의 업스트림 번들 제외 자산은 `manifest.ts`의 `VENDOR_EXCLUSIONS`에 사유와 함께 기록한다.

## 제약

- `sourceUrl`은 `https`만 허용하고 `validation.ts`의 `LICENSE_SOURCE_URL_ALLOWLIST`에 등록된 호스트만 쓴다(`catppuccin.com`, `cultr.camp`, `github.com`, `rosepinetheme.com`, `stephango.com`). 자격 증명과 포트를 포함하지 않는다.
- 메타데이터와 라이선스 전문에는 HTML·스크립트·`javascript:`를 넣지 않는다. 저작권 표시의 `<user@host>` 이메일은 허용한다.
- 프로젝트 항목은 확인되지 않은 공개 소스 URL을 넣지 않으므로 `sourceUrl`을 생략한다.
- 서버 런타임 생성 파일은 수동 편집하지 않고 스크립트로 다시 생성한다. 라이선스 원문 파일은 인코딩·줄바꿈을 변형하지 않고 바이트 그대로 기록한다.
