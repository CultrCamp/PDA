# FileStorageProvider와 영속 파일 저장소 스펙

- **출처**: 2026-12-30 사용자 지시(`@to-spec`) — 사용자나 모델이 생성·업로드한 파일을 저장하는 영속 Blob 저장소 `FileStorageProvider`를 추가한다. 시스템 파일 I/O뿐 아니라 S3 등 원격 스토리지를 지원하기 위한 결정이며, 설치 YAML과 서버 초기 설정에서 설정한다. 처음 정의할 프로바이더는 `SystemFileIOProvider`와 `S3CompatibleProvider`다. 같은 날 추가 지시: 사용자가 입력한 주소는 무조건 신뢰한다.
- **관련**: [FR-17](../srs/FR-17.md), [FR-24/25/26](../srs/FR-24-25-26.md), [ADR-017](../adrs/ADR-017.md), [ADR-026](../adrs/ADR-026.md), [ADR-041](../adrs/ADR-041.md), [US-19](../user_story/US-19.md)
- **상태**: 설계 문서. 구현·검증 완료를 뜻하지 않는다.

## Problem Statement

현재 사용자가 업로드한 첨부 파일의 원문은 PostgreSQL의 `attachment_blob` 테이블에 암호화된 Blob으로 저장된다. 첨부가 늘어나면 DB 볼륨과 백업 크기가 함께 커지고, 파일을 S3·MinIO 같은 오브젝트 스토리지나 별도 영속 볼륨으로 분리할 방법이 없다. 모델이 생성한 파일을 영속 저장할 공통 기반도 없다.

설치 YAML과 초기 설정 화면에는 파일 저장소를 선택하거나 연결을 확인하는 항목이 없다. 배포 환경에 따라 로컬 파일 시스템을 쓰거나 원격 S3 호환 저장소를 쓰고 싶어도 코드와 DB 구조에 저장 방식이 고정되어 있어 바꿀 수 없다.

사용자는 파일을 저장할 영속 Blob 저장소를 설치 YAML과 초기 설정에서 직접 선택·설정하고, 기존 첨부를 잃지 않은 채 새 저장소로 옮길 수 있어야 한다.

## Solution

파일 내용(바이트)만 저장하는 `FileStorageProvider` 계약을 추가하고, 첫 구현으로 `SystemFileIOProvider`와 `S3CompatibleProvider`를 제공한다. 서버 전체에서 하나의 활성 프로바이더를 설치 YAML의 `file_storage` 섹션으로 정하며, 초기 설정 1단계(bootstrap)에서 선택·입력·검증하고 설치용 YAML에 저장한다. 섹션이 없는 기존 YAML은 기본 `SystemFileIOProvider`로 동작한다.

첨부 파일 저장을 이 프로바이더로 전환한다. 첨부 원문은 기존처럼 애플리케이션 계층에서 암호화한 암호문만 프로바이더에 저장하고, 소유권·파일 이름·MIME·동의·TTL·삭제 상태 같은 메타데이터는 DB가 계속 관리한다. 기존 PostgreSQL Blob은 호환 기간 동안 계속 읽으면서 자동으로 새 저장소에 백필하고, 삭제·만료된 객체는 재시도해 정리한다. 임시 대화 첨부는 지금처럼 메모리 기반 임시 저장소에만 두고 영속 프로바이더에 쓰지 않는다.

프로바이더는 자격 증명과 암호화 키를 알지 못하는 단순 Blob 저장소로 유지한다. S3 호환 저장소 endpoint는 사용자가 입력한 주소를 별도 차단·허용 목록 없이 무조건 신뢰해 사용하며, 주소 형식만 검증한다. 비밀 키는 write-only로 다룬다.

## User Stories

사용자 스토리는 [US-19 — FileStorageProvider와 첨부 저장 전환](../user_story/US-19.md)에 있다.

## Implementation Decisions

- **용어와 경계**
  - `FileStorageProvider`는 서버 전역에서 하나 활성화되는 영속 Blob 저장소 계약이다. 파일 내용(바이트)만 저장하고, 파일 이름·MIME·소유자·암호화 키·TTL·삭제 상태·접근 권한은 소비 도메인(첨부는 DB)이 소유한다.
  - 첫 구현은 `SystemFileIOProvider`(`adapter_type: system_file_io`)와 `S3CompatibleProvider`(`adapter_type: s3_compatible`)다. 계약·구현·팩토리는 새 Python 패키지 `pda_file_storage`에 둔다.
  - 프로바이더는 기존 직접 파일 I/O(로그, 키 링, 인증서, 번들 일정 MCP 저장소, DB, 캐릭터 에셋, 백업)를 대체하지 않는다. 사용자·모델이 생성·업로드한 파일 Blob에만 사용한다.
  - 서버 전체에 활성 프로바이더 하나만 둔다. 사용자별·파일별 프로바이더 선택과 이름 있는 다중 프로바이더 인스턴스는 이 스펙의 범위가 아니다.

- **프로바이더 계약**
  - 비동기 쓰기·읽기·삭제·메타데이터 조회·연결 검사·종료를 제공한다. 쓰기는 바이트 또는 비동기 청크 스트림을 받고, 성공 전까지 부분 객체가 보이지 않아야 하며 실패·취소 시 부분 결과를 정리한다. 읽기는 청크 스트림과 크기 제한이 있는 전체 바이트 읽기를 제공한다.
  - 키는 서버가 생성하는 불투명한 상대 문자열이다. 선행 `/`, 빈 세그먼트, `.`·`..`, 역슬래시, 제어 문자를 거부하고 길이를 제한한다. 프로바이더는 키를 파일 이름이나 사용자 메타데이터로 해석하지 않는다. 첨부 키는 `attachments/{owner_id}/{ref}` 형식을 쓰며 `ref`는 UUID다.
  - 삭제는 멱등이다. 없는 키 삭제는 성공으로 본다. 조회는 없음·접근 거부·일시 불가·시간 초과·잘못된 키·크기 초과를 구분한 안정적인 오류 코드를 반환하며, 오류 메시지와 로그에 자격 증명·서명 URL·비밀 값을 넣지 않는다.
  - 연결 검사는 설정된 루트·prefix 아래에 고유한 시험 객체를 쓰고 읽고 삭제해 실제 사용 가능성을 확인한다. 검사 실패·취소 시 시험 객체를 정리한다.
  - 프로바이더는 `adapter_type`과 비밀이 아닌 위치 설정으로 계산한 저장소 식별자(backend fingerprint)를 제공한다. 소비 도메인은 Blob마다 이 식별자를 기록해 설정 변경 후 다른 저장소를 잘못 읽지 않는다.
  - 내용 기밀성은 애플리케이션 계층이 책임진다. 첨부는 기존 `ChatCipher`로 암호화한 암호문을 프로바이더에 전달하고, 프로바이더는 복호화 키를 받지 않는다. 기존 AAD 바인딩을 유지해 이전한 암호문도 그대로 복호화한다.

- **SystemFileIOProvider**
  - `root_dir`은 서버 작업 디렉터리 기준 상대 경로 또는 절대 경로이며 기본값은 `./deploy/.smoke-secrets/files`다. 루트가 없으면 만들고, 디렉터리가 아니거나 쓸 수 없으면 `root_unwritable`로 실패한다.
  - 모든 키는 정규화한 뒤 루트 하위인지 확인한다. 절대 경로·드라이브 문자·경로 조작·심볼릭 링크를 통한 루트 탈출을 거부한다.
  - 쓰기는 같은 디렉터리의 임시 파일에 쓰고 flush·fsync 후 원자적으로 교체한다. 새로 만드는 디렉터리는 POSIX에서 `0700`, 파일은 `0600`으로 제한하고 이미 존재하는 부모 디렉터리 권한은 바꾸지 않는다. Windows에서는 상속된 NTFS ACL을 따르며 POSIX 권한 비트를 적용하지 않는다고 문서화한다.
  - 읽기는 청크 스트림, 삭제는 멱등, 연결 검사는 루트 생성·쓰기·읽기·삭제 시험으로 확인한다.

- **S3CompatibleProvider**
  - S3 호환 오브젝트 API와 AWS Signature V4를 사용한다. 설정 항목은 `endpoint`, `region`(기본 `us-east-1`), `bucket`, `prefix`(기본 `pda`), `access_key_id`, `secret_access_key`, `path_style`(기본 `false`), 연결·요청 timeout이다.
  - `endpoint`는 사용자가 입력한 HTTP/HTTPS 주소를 별도 차단·허용 목록 없이 무조건 신뢰해 사용한다. loopback·사설·링크 로컬 주소와 HTTP 주소도 별도 허용 설정 없이 입력만으로 사용하며 `allow_private_network` 같은 추가 허용 설정을 두지 않는다. URL 형식(스킴·호스트·포트)만 검증하고 사용자 정보·쿼리·프래그먼트는 허용하지 않는다. HTTPS 주소는 유효한 인증서가 필요하며 만료·호스트 불일치·신뢰 체인 오류를 거부하고 TLS 검증을 끄는 설정을 두지 않는다.
  - `path_style`로 virtual-hosted-style과 path-style 주소 방식을 선택한다. S3 호환 서버 호환성을 위해 둘 다 지원한다.
  - 일반 크기 객체는 단일 PUT, 큰 객체는 multipart upload를 쓴다. 완료 전에는 객체가 보이지 않으며 실패·취소 시 multipart를 abort한다. abort 후 남은 파트 정리를 위해 재시도·확인 정책을 둔다.
  - `HeadBucket` 또는 시험 객체 쓰기·읽기·삭제로 버킷 접근과 쓰기 권한을 확인한다. 404는 객체 없음, 403은 접근 거부로 매핑하되, 버킷 나열 권한이 없으면 없는 객체가 403으로 올 수 있음을 소비자 오류 매핑에 반영한다.
  - 자격 증명은 YAML에 평문으로 저장하되([ADR-026](../adrs/ADR-026.md)) API 응답·화면·로그에 다시 노출하지 않는다. `access_key_id`는 편집을 위해 표시할 수 있고 `secret_access_key`는 write-only로 저장 여부만 표시한다.

- **YAML 설정**
  - 설치 YAML 최상위 `file_storage` 섹션 하나로 활성 프로바이더를 정한다. `adapter_type` 값에 따라 해당 어댑터 필드만 허용하고 다른 어댑터 필드는 거부한다.
  - `system_file_io`: `root_dir`. `s3_compatible`: `endpoint`, `region`, `bucket`, `prefix`, `access_key_id`, `secret_access_key`, `path_style`, `timeout_seconds`, `connect_timeout_seconds`.
  - `file_storage`가 없는 기존 YAML은 `system_file_io`와 기본 `root_dir`로 해석한다. `schema_version`은 1을 유지한다. 다음 YAML 저장 시 기본값을 포함해 명시적으로 기록한다.
  - YAML 재작성 시 기존 `file_storage`와 S3 비밀값을 보존한다. Provider 목록·시간대·알림 등 다른 설정을 저장할 때 파일 저장소 설정을 잃지 않는다.
  - YAML 파일은 기존처럼 소유자 전용 `0600`으로 원자적으로 저장한다.

- **초기 설정 1단계 (bootstrap)**
  - `/setup` 1단계 bootstrap 상태는 기본 파일 저장소 설정(`system_file_io` 기본 루트)을 제공한다.
  - bootstrap 검증·완료 입력은 기존 서버 연결 정보와 함께 `file_storage` 설정을 받는다. 검증은 PostgreSQL·Redis 연결 확인과 파일 저장소 연결 검사를 함께 수행하고 `file_storage.*` 필드 오류를 반환한다.
  - 완료 시 같은 검증을 다시 수행한 뒤 설치용 YAML에 `file_storage`를 기록한다. 검증·저장 실패 시 기존 YAML을 보존하고 완료하지 않는다. Setup Token, 원자적 저장, 재기동 흐름은 유지한다.
  - 웹 bootstrap 화면에 `파일 저장소` 영역을 추가한다. `시스템 파일 I/O`·`S3 호환` 선택에 따라 필드를 전환하고, S3 비밀 키는 비밀 입력으로 받아 미리 채우지 않는다. 키보드·레이블·오류 연결을 유지한다.
  - 초기 설정 2단계는 1단계에서 저장한 `file_storage`를 보존하며 편집 UI를 추가하지 않는다. 운영 중 `서버 설정` 화면의 파일 저장소 변경 UI는 이 스펙 범위 밖이며, YAML 편집과 재기동으로 바꾼다.

- **서버 기동과 수명**
  - 서버는 설치 YAML 로드 후 팩토리로 활성 `FileStorageProvider`를 만들어 app 상태에 제공하고 종료 시 닫는다. YAML 구조·필드 오류는 기존 `invalid_config`처럼 기동 실패로 처리한다.
  - 기동 시 네트워크·디스크 연결 검사는 하지 않는다. 런타임 저장소 장애는 파일 작업에서만 `storage_unavailable`(HTTP 503)로 보고하고 대화 등 다른 기능은 계속 동작한다.
  - 향후 모델 생성 파일을 다루는 워커·서비스도 같은 YAML 설정과 팩토리를 사용한다. 파일 저장소 설정은 프로세스마다 동일하게 해석된다.

- **첨부 저장 전환**
  - 첨부 원문은 활성 `FileStorageProvider`에 암호문으로 저장하고, 기존처럼 소유권·파일 이름·MIME·크기·해시·동의·TTL·파생 텍스트·상태는 DB가 관리한다. 업로드 API·응답 형식·파싱·제한·동의 규칙은 바꾸지 않는다.
  - `attachment_blob`은 Blob 포인터·상태 테이블로 유지한다. `storage_adapter`, `storage_key`, `storage_state`(`pending`/`stored`/`pending_delete`, 기본 `stored`)를 추가하고 `content_cipher`를 nullable로 바꾼다. `key_version`은 유지한다. 저장소 필드는 둘 다 있거나 둘 다 없어야 하며 `content_cipher`와 저장소 필드 중 적어도 하나는 있어야 한다. `pending`·`pending_delete`는 저장소 필드가 있어야 한다.
  - 새 업로드는 `pending` 행과 첨부 메타데이터를 먼저 기록하고 프로바이더에 암호문을 쓴 뒤 `stored`로 전환한다. 쓰기 실패·취소 시 첨부를 완료로 노출하지 않고 정리한다. 오래 남은 `pending` 행은 정리 작업이 객체와 행을 제거한다.
  - 읽기는 `stored` 행만 허용한다. 저장소 필드가 있으면 활성 프로바이더에서 읽고 저장소 식별자를 확인한다. 저장소 필드가 없고 `content_cipher`가 있으면 기존 DB 암호문을 읽는다. 백필 호환 기간에는 DB 암호문이 함께 있는 행에 한해 프로바이더 일시 장애·객체 없음 시 DB 암호문으로 폴백할 수 있다. 저장소 식별자가 다른 경우 잘못 읽지 않고 첨부 사용 불가로 처리한다.
  - 삭제·만료·대화 삭제·비영속 첨부 정리·오래된 업로드 정리는 DB 트랜잭션에서 첨부 참조를 끊고 프로바이더 기반 Blob을 `pending_delete`로 표시한다. 정리 루프가 프로바이더 객체를 삭제한 뒤 행을 삭제하며 실패 시 재시도한다. DB 암호문만 있는 기존 행은 기존처럼 즉시 DB에서 삭제한다.
  - 기존 DB 첨부는 서버 정리 루프가 자동으로 배치 백필한다. `content_cipher`를 프로바이더에 복사하고 저장소 필드를 기록하며, 호환 기간 동안 DB 암호문을 유지한다. 작업은 멱등·재개 가능하고 프로바이더 장애 시 다음 주기에 재시도한다. 호환 기간 후 별도 정리 마이그레이션에서 검증된 백필 행의 `content_cipher`를 제거한다.
  - 운영자는 같은 백필 경계를 사용하는 마이그레이션 스크립트로 기존 PostgreSQL `attachment_blob`의 암호문을 설정된 파일 저장소(`SystemFileIOProvider` 또는 `S3CompatibleProvider`)로 일괄 이전할 수 있다. 스크립트는 배치 크기·재시도·진행·결과 요약·dry-run을 제공하고 멱등·재개 가능하며, 역방향 복사(파일 저장소에서 PostgreSQL로)도 지원한다. 출력과 로그에 자격 증명·파일 이름·원문을 남기지 않는다.
  - 역방향 복사(프로바이더 암호문을 DB `content_cipher`로 복원)를 같은 백필 경계로 제공해 코드 롤백 전 신규 첨부를 되돌릴 수 있게 한다. 롤백 절차와 제약을 운영 문서에 기록한다.
  - 임시 대화 첨부는 기존 메모리 기반 임시 저장소에만 두고 영속 `FileStorageProvider`에 쓰지 않는다.

- **오류·보안·로그**
  - 프로바이더 오류는 안정적인 코드로 매핑한다. 파일 저장소 불가는 첨부 API에서 503 `storage_unavailable`과 파일 저장소 안내로, 없는 객체·저장소 불일치는 기존 첨부 사용 불가 응답으로 처리한다. 턴 로딩 중 저장소 불가는 조용히 이미지를 생략하지 않고 저장소 불가로 전파한다.
  - 로그에는 어댑터 종류, 작업, UUID 기반 키, 오류 코드만 남기고 자격 증명·서명 URL·사용자 파일 이름·원문을 남기지 않는다.
  - 초기 설정 검증 오류는 `invalid_file_storage_config`, `file_storage_root_unwritable`, `file_storage_unreachable`, `file_storage_access_denied`, `file_storage_bucket_missing`, `file_storage_timeout` 같은 코드와 필드 위치를 제공하고 비밀값을 포함하지 않는다.

- **문서 정합화**
  - [ADR-041](../adrs/ADR-041.md), [FR-17](../srs/FR-17.md), [FR-24/25/26](../srs/FR-24-25-26.md), DEPLOYMENT의 YAML 예시·초기 설정 설명, DATA_MODEL의 `attachment_blob`·첨부 저장 설명, README 설정 필드 목록을 구현과 함께 갱신한다. IA·설정 화면 문서는 운영 UI 변경이 없으므로 초기 설정 1단계 설명만 갱신한다.

## Testing Decisions

- **좋은 테스트의 기준**: 내부 함수 이름이나 구현 구조가 아니라 외부에서 관찰 가능한 동작을 검증한다. 실제 임시 YAML·임시 디렉터리·PGlite PostgreSQL·실제 서버 기동 경로를 사용하고, 테스트가 검증하려는 기능을 미리 대신 수행하지 않는다. 테스트 더블은 S3 호환 HTTP 경계를 흉내 내는 로컬 fake 서버처럼 테스트 내부에만 두며 제품에 시험 모드나 가짜 연결 성공 경로를 두지 않는다.
- **Seam 1 — 설치 YAML·초기 설정 API·웹 UI 경계**
  - 설치 설정 로더 테스트에서 `file_storage`가 없는 기존 YAML이 기본 `system_file_io`로 로드되는지, 두 어댑터 설정이 왕복·검증되는지, 다른 어댑터 필드·잘못된 URL 형식·누락 필드가 거부되는지, 사설·루프백·HTTP endpoint가 별도 허용 설정 없이 통과하는지, 오류에 비밀값이 없는지 확인한다. 기존 선례: `tests/test_install_config.py`.
  - bootstrap 초기 설정 API 테스트에서 상태 기본값, `file_storage` 검증 성공·실패 필드 오류, 시스템 루트 쓰기 실패, S3 연결·권한·버킷 오류, 검증 실패·YAML 쓰기 실패 시 기존 파일 보존, 완료 후 YAML의 `file_storage` 저장과 재기동 적용, Setup Token·원자적 저장 유지, 비밀값 응답 비노출을 확인한다. 기존 선례: `tests/test_bootstrap_setup.py`, `tests/test_server_boot.py`.
  - 초기 설정 2단계·YAML 재작성 테스트에서 Provider·시간대를 다시 저장해도 기존 `file_storage`와 S3 비밀값이 보존되는지 확인한다. 기존 선례: `tests/test_setup_api.py`.
  - 웹 bootstrap 화면 테스트에서 파일 저장소 선택에 따라 필드가 전환되고, S3 비밀 키가 미리 채워지지 않으며, 검증 오류가 해당 필드에 표시되는지 확인한다. 기존 선례: `apps/web/tests/setup-timezone.test.ts`, `apps/web/e2e/auth.spec.ts`.
- **Seam 2 — FileStorageProvider 공유 계약과 첨부 저장 통합**
  - 두 프로바이더에 같은 계약 테스트를 적용한다. 쓰기·읽기·스트리밍·메타데이터 조회·멱등 삭제·없는 키·잘못된 키·실패·취소 시 부분 결과 정리·연결 검사 시험 객체 정리를 확인한다. `SystemFileIOProvider`는 실제 임시 디렉터리로, `S3CompatibleProvider`는 로컬 fake S3 HTTP 서버로 실행한다.
  - `SystemFileIOProvider` 전용 경계 테스트에서 경로 조작·절대 경로·심볼릭 링크 탈출 거부, 루트 생성·권한 제한, 원자적 교체를 확인한다.
  - `S3CompatibleProvider` 전용 경계 테스트에서 사용자가 입력한 사설·루프백·HTTP endpoint가 별도 허용 설정 없이 그대로 사용되는지, 잘못된 URL 형식은 거부되는지, HTTPS 인증서 검증이 유지되는지, path-style·virtual-hosted 요청 경로, prefix 결합, 403·404·timeout 오류 매핑, multipart abort, 오류·로그 비밀값 비노출을 확인한다.
  - 첨부 저장 통합 테스트에서 실제 `SystemFileIOProvider` 임시 디렉터리를 사용해 업로드가 암호문을 저장하고 DB 메타데이터만 남기는지, 다운로드가 복호화되는지, 삭제·만료·대화 삭제·보존 정리·비영속 첨부 정리가 객체 삭제를 예약하고 재시도하는지, 프로바이더 장애 시 삭제 대기가 유지되는지 확인한다. 기존 선례: `tests/test_attachment_api.py`, `tests/test_attachment_postgres.py`, `tests/test_chat_worker_attachments.py`, `tests/test_retention_postgres.py`, `tests/test_migrations.py`.
  - 첨부 마이그레이션 테스트에서 기존 DB Blob을 읽는 이중 읽기, 자동 백필의 멱등·재개, 백필 중 장애·재시작, 호환 기간 DB 폴백, 저장소 식별자 불일치 오류, 임시 대화 첨부의 프로바이더 미사용을 확인한다.
  - 마이그레이션 스크립트 테스트에서 PostgreSQL `attachment_blob`의 암호문을 SystemFileIO 임시 디렉터리와 fake S3 저장소로 이전·재실행·중단 후 재개·부분 실패 재시도·dry-run이 동작하고, 역방향 복사로 DB 암호문을 복원하며, 출력과 로그에 비밀값·파일 이름·원문이 없는지 확인한다.
  - 새 테스트 seam은 이 두 개만 만든다. 실제 S3·MinIO 호환 서비스 대상 통합 검증은 자격 증명이 있는 별도 환경에서 수행하며 CI에서는 fake S3 HTTP 서버 계약 테스트로 대체한다.

## Out of Scope

- 모델 생성 파일의 메타데이터 테이블·목록/다운로드 API·에이전트 파일 도구. 이 스펙은 그 기능이 사용할 프로바이더 계층과 첨부 전환까지 다룬다.
- 운영 중 파일 저장소를 바꾸는 설정 화면 UI. 운영 변경은 YAML 편집과 재기동으로 한다.
- 이름 있는 다중 파일 저장소 인스턴스, 사용자별·파일별 프로바이더 선택, 저장소 간 자동 마이그레이션.
- 캐릭터 에셋·Live2D 자산, 진단 내보내기, 백업 파일, 로그, 키 링, 번들 일정 MCP 저장소를 `FileStorageProvider`로 이전.
- S3 presigned URL, CDN, 버킷 수명 주기·버전 관리·Object Lock, 서버 측 암호화 설정, 리전 복제, S3 외 원격 저장소(GCS·Azure Blob·WebDAV·SFTP).
- 파일 저장소 외 다른 Provider·MCP endpoint의 주소 검증 정책 변경. 이 스펙의 주소 신뢰 원칙은 파일 저장소 endpoint에 적용한다.
- 첨부 파싱·형식 검증·용량·개수 제한·동의 규칙·API 응답 형식 변경, 임시 대화 저장 방식 변경.
- 호환 기간 후 DB `content_cipher`를 제거하고 레거시 컬럼·제약을 정리하는 파괴적 마이그레이션의 실행. 절차와 대상은 정하되 별도 정리 작업으로 수행한다.
- GitHub 이슈 생성(`to-spec` 규칙에 따라 이슈를 만들지 않는다).

## Further Notes

- 2026-12-30 사용자 지시: FileStorageProvider를 추가하고, 사용자·모델 파일을 저장하는 영속 Blob 저장소로 시스템 파일 I/O와 S3 등 원격 스토리지를 지원한다. YAML과 서버 초기 설정에서 설정하며 첫 프로바이더는 `SystemFileIOProvider`, `S3CompatibleProvider`다.
- 2026-12-30 사용자 추가 지시: 사용자가 입력한 주소는 무조건 신뢰한다. 파일 저장소 endpoint에도 예외 없이 적용해 사설·루프백·HTTP 주소를 별도 허용 설정 없이 사용하고, 주소 형식만 검증한다.
- 2026-12-30 사용자 추가 지시: 기존 PostgreSQL Blob을 설정된 파일 저장소(SystemFileIO 또는 S3 호환)로 마이그레이션하는 스크립트 작성을 범위에 포함한다.
- 이 스펙은 로컬 문서로 기록하며, `to-spec` 규칙에 따라 GitHub 이슈는 만들지 않았다.
- 결정은 [ADR-041](../adrs/ADR-041.md)에 기록했다.
- S3 multipart 동작과 주소 방식, HeadBucket·GetObject 오류 의미는 Amazon S3 공식 문서(2026-12-30 확인)를 근거로 했다.
- 기본 루트 `./deploy/.smoke-secrets/files`는 기존 gitignore·소유자 전용 비밀 디렉터리 관례를 따른다. 배포 문서에서 영속 볼륨 마운트와 백업 대상을 명시해야 한다.

### 요구사항 보존 대응표

| 원문 및 승인 근거 | 보존할 동작·제약 | 변경 후 위치 또는 담당 이슈 | 처리 상태와 변경 승인 근거 | 검증 기준·증거 |
| --- | --- | --- | --- | --- |
| 2026-12-30 사용자 지시: 사용자·모델 파일 영속 Blob 저장소 `FileStorageProvider`, `SystemFileIOProvider`·`S3CompatibleProvider`, YAML·초기 설정 지원 | 파일 저장소 계층, 두 프로바이더, YAML·bootstrap 설정 | [FR-24/25/26](../srs/FR-24-25-26.md), [FR-17](../srs/FR-17.md), [ADR-041](../adrs/ADR-041.md), 이 스펙 | 추가: 새 결정 | `tests/test_install_config.py`, `tests/test_bootstrap_setup.py`, `tests/test_file_storage_provider.py` (구현 시) |
| [FR-17](../srs/FR-17.md) MUST (#33): 형식 대조·격리 파싱·동의·TTL·삭제 정리 | 첨부 검증·파싱·동의·TTL·삭제 불변식 | FR-17 유지, 이 스펙의 첨부 저장 전환 | 유지: 저장 위치만 프로바이더로 변경 | 기존 `tests/test_attachments.py`, `tests/test_attachment_api.py` + 첨부 저장 통합 테스트 |
| [FR-10](../srs/FR-10.md) 임시 모드 비영속·종료 시 첨부 정리 | 임시 대화 첨부가 영속 저장소에 남지 않음 | FR-17, 이 스펙 | 유지: 메모리 임시 저장소 유지 | `tests/test_ephemeral.py`, 첨부 저장 통합 테스트 |
| [ADR-026](../adrs/ADR-026.md): 설치용 YAML, 초기 설정, Setup Token, 원자적 `0600` 저장, `.env`·환경변수 금지 | YAML 검증·저장·재기동·비밀 비노출 | FR-24/25/26, ADR-041 | 유지·확장: bootstrap 1단계에 `file_storage` 추가 | `tests/test_bootstrap_setup.py`, `tests/test_setup_api.py` |
| [ADR-017](../adrs/ADR-017.md): 등록·설정·활성화 후 즉시 사용·테스트 | 초기 설정에서 파일 저장소 연결 검사 후 즉시 사용 | FR-24/25/26, ADR-041 | 유지 | bootstrap 검증·완료 테스트 |
| 2026-12-30 사용자 추가 지시: 사용자가 입력한 주소는 무조건 신뢰한다 | S3 endpoint 주소를 차단·허용 목록 없이 신뢰, 형식만 검증 | FR-24/25/26, ADR-041, 이 스펙 | 추가·변경: SSRF 사설 주소 차단과 `allow_private_network` 설정 제거 | 설치 설정·S3 계약 테스트 |
| 2026-12-30 사용자 추가 지시: 기존 PostgreSQL Blob을 설정된 파일 저장소로 마이그레이션하는 스크립트 | PostgreSQL `attachment_blob` 암호문을 SystemFileIO 또는 S3 호환 저장소로 이전·검증·재개·역방향 복사 | FR-17, ADR-041, 이 스펙 | 추가 | 마이그레이션 스크립트 테스트 |
| [NFR-10](../srs/NFR.md): 로그·응답 비밀값 비노출 | S3 비밀 키 write-only, 오류·로그 정화 | ADR-041, 이 스펙 | 유지·강화 | 설치 설정·bootstrap·S3 계약 테스트 |
| [DATA_MODEL](../DATA_MODEL.md): 민감 데이터 암호화, 무분별한 Blob 저장 금지 | 첨부 원문은 애플리케이션 암호문으로만 저장 | FR-17, 이 스펙 | 유지: 프로바이더는 암호문만 저장 | 첨부 저장 통합 테스트 |
| 기존 첨부 API·제한·응답 형식 | 업로드·조회·다운로드·삭제·목록 계약 유지 | FR-17, 이 스펙 | 유지 | `tests/test_attachment_api.py`, `tests/test_attachment_postgres.py` |
| 기존 PostgreSQL 첨부 데이터 | 업그레이드 후 읽기·자동 백필·호환 기간 유지 | 이 스펙, ADR-041 | 유지·이전 | 마이그레이션·백필 테스트 |
