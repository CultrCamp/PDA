"""Shared server-side locale resolution and message catalog (ADR-034)."""

from __future__ import annotations

import math
from collections.abc import Sequence

from pda_persistence.env_config import DEFAULT_LOCALE

SUPPORTED_LOCALE_LABELS: dict[str, str] = {
    "ko": "한국어",
    "ja": "日本語",
    "zh-CN": "简体中文",
    "zh-TW": "繁體中文",
    "en": "English",
}

SERVER_MESSAGES: dict[str, dict[str, str]] = {
    "ko": {
        "invalid_locale": "지원하지 않는 언어입니다.",
        "server_locale_conflict": (
            "서버 언어가 변경되었습니다. 최신 값을 확인해 주세요."
        ),
        "server_locale_conflict_detail": (
            "서버 언어가 {current_locale}(으)로 변경되었습니다. "
            "최신 값을 확인해 주세요."
        ),
        "server_locale_unavailable": "서버 언어 저장소에 연결할 수 없습니다.",
        "server_locale_yaml_missing": "설치용 설정 파일을 찾을 수 없습니다.",
        "server_locale_yaml_invalid": "설치용 설정 파일 형식이 올바르지 않습니다.",
        "server_locale_write_failed": (
            "설치용 설정 파일을 저장할 수 없습니다. 기존 파일은 변경하지 않았습니다."
        ),
        "unsupported_schema_version": ("지원하지 않는 설치용 설정 스키마 버전입니다."),
        "server_locale_invalid_payload": "서버 언어 설정 값이 올바르지 않습니다.",
        "setup_token_invalid": "Setup Token을 확인해 주세요.",
        "setup_token_expired": (
            "Setup Token이 만료되었습니다. 서버를 다시 시작해 새 Setup Token을 "
            "발급받아 주세요."
        ),
        "setup_already_configured": "서버 설정이 이미 저장되어 있습니다.",
        "setup_in_progress": "서버 설정을 저장하는 중입니다.",
        "invalid_server_config": "서버 연결 정보를 확인해 주세요.",
        "install_config_invalid": "설치용 설정을 검증하지 못했습니다.",
        "install_config_write_failed": (
            "설치용 설정 파일을 저장할 수 없습니다. 기존 파일은 변경하지 않았습니다."
        ),
        "bootstrap_token_guidance": (
            "Setup Token이 만료되었습니다. 서버를 다시 시작해 새 Setup Token을 "
            "발급받아 주세요."
        ),
        "invalid_origin": "HTTPS로 시작하는 정식 서버 주소를 입력해 주세요.",
        "invalid_timezone": "유효한 IANA 시간대를 입력해 주세요.",
        "invalid_postgres_config": "PostgreSQL 연결 정보를 확인해 주세요.",
        "invalid_postgres_host": "PostgreSQL 호스트를 확인해 주세요.",
        "invalid_postgres_port": "PostgreSQL 포트를 확인해 주세요.",
        "invalid_postgres_database": "PostgreSQL 데이터베이스 이름을 확인해 주세요.",
        "invalid_postgres_username": "PostgreSQL 사용자 이름을 확인해 주세요.",
        "invalid_postgres_password": "PostgreSQL 비밀번호를 확인해 주세요.",
        "invalid_postgres_sslmode": "PostgreSQL SSL 모드를 확인해 주세요.",
        "invalid_redis_config": "Redis 연결 정보를 확인해 주세요.",
        "invalid_redis_host": "Redis 호스트를 확인해 주세요.",
        "invalid_redis_port": "Redis 포트를 확인해 주세요.",
        "invalid_redis_database": "Redis DB 번호를 확인해 주세요.",
        "invalid_redis_username": "Redis 사용자 이름을 확인해 주세요.",
        "invalid_redis_password": "Redis 비밀번호를 확인해 주세요.",
        "invalid_redis_tls": "Redis TLS 설정을 확인해 주세요.",
        "postgres_unreachable": "PostgreSQL에 연결할 수 없습니다.",
        "redis_unreachable": "Redis에 연결할 수 없습니다.",
        "setup_state_storage_unavailable": (
            "초기 설정 상태 저장소에 연결할 수 없습니다."
        ),
        "provider_storage_unavailable": "Provider 저장소에 연결할 수 없습니다.",
        "timezone_storage_unavailable": ("서버 시간대 저장소에 연결할 수 없습니다."),
        "setup_state_write_failed": "초기 설정 상태를 저장할 수 없습니다.",
        "setup_already_completed": "초기 설정이 이미 완료되었습니다.",
        "provider_test_required": (
            "활성 Provider 중 하나 이상이 마지막 연결·모델 검사를 통과해야 합니다."
        ),
        "device_proof_required": "디바이스 증명이 필요합니다.",
        "device_proof_invalid": "디바이스 증명을 확인할 수 없습니다.",
        "device_revoked": "폐기된 디바이스입니다.",
        "device_trust_expired": "디바이스 신뢰가 만료되었습니다.",
        "step_up_required": "최근 사용자 검증이 필요합니다.",
        "challenge_invalid": "요청 챌린지가 유효하지 않습니다.",
        "session_expired": "세션이 만료되었습니다.",
        "session_idle_expired": "세션이 유휴 상태로 만료되었습니다.",
        "session_revoked": "세션이 폐기되었습니다.",
        "auth_unavailable": "인증 저장소를 사용할 수 없습니다.",
        "csrf_rejected": "CSRF 토큰이 유효하지 않습니다.",
        "rate_limited": "요청 한도를 초과했습니다.",
        "invalid_request": "입력값을 확인해 주세요.",
        "connection_ticket_required": "연결 티켓이 필요합니다.",
        "connection_ticket_invalid": "연결 티켓이 유효하지 않습니다.",
        "connection_reproof_required": "연결 재증명이 필요합니다.",
        "auth_storage_unavailable": "인증 저장소를 사용할 수 없습니다.",
        "auth_generic_error": "요청을 처리할 수 없습니다.",
        "auth_disabled_warning": (
            "앱 인증이 꺼져 있습니다. 외부 보호 계층이 필요합니다."
        ),
        "attachment.consent_required": "첨부 파일 분석과 전송에 대한 동의가 필요합니다.",
        "attachment.empty_file": "빈 파일은 첨부할 수 없습니다.",
        "attachment.too_large": "첨부 파일이 크기 제한을 초과했습니다.",
        "attachment.unsupported_type": "지원하지 않는 첨부 형식입니다.",
        "attachment.type_mismatch": (
            "파일 확장자, MIME 형식과 실제 내용이 일치하지 않습니다."
        ),
        "attachment.invalid_filename": "첨부 파일 이름을 확인해 주세요.",
        "attachment.active_content": (
            "매크로, 스크립트, 실행 가능한 콘텐츠가 포함된 파일은 첨부할 수 없습니다."
        ),
        "attachment.archive_unsafe": "압축 해제 경로나 심볼릭 링크가 안전하지 않습니다.",
        "attachment.archive_bomb": "압축 해제 크기가 허용 범위를 초과했습니다.",
        "attachment.encrypted_file": "암호화된 파일은 분석할 수 없습니다.",
        "attachment.parse_failed": "첨부 파일을 분석하지 못했습니다.",
        "attachment.parse_timeout": "첨부 파일 분석 시간이 제한을 초과했습니다.",
        "attachment.attachment_limit": (
            "한 메시지에 첨부할 수 있는 파일 수를 초과했습니다."
        ),
        "attachment.attachment_unavailable": (
            "사용할 수 없거나 만료된 첨부 파일입니다."
        ),
        "attachment.attachment_not_found": "첨부 파일을 찾을 수 없습니다.",
        "tool.immutable_deny": (
            "서버 변경, 이메일 삭제·이동, 결제, 셸, Docker 소켓 도구는 "
            "정책상 항상 거부됩니다."
        ),
        "tool.mail_account_access_denied": (
            "이 메일 계정의 R/W 설정에서 허용되지 않은 작업입니다. "
            "계정 설정을 확인해 주세요."
        ),
        "tool.mail_policy_read_not_allowed": (
            "이 메일 계정은 읽기가 꺼져 있어 조회·검색·읽음 처리를 할 수 없습니다."
        ),
        "tool.mail_policy_write_not_allowed": (
            "이 메일 계정은 쓰기가 꺼져 있어 발송할 수 없습니다."
        ),
        "tool.mail_account_disabled": "비활성화된 메일 계정입니다.",
        "tool.mail_account_mode_not_supported": (
            "계정 모드에서 지원하지 않는 작업입니다."
        ),
        "tool.mail_recipient_not_allowed": (
            "수신자가 메일 화이트리스트에 없어 발송할 수 없습니다. "
            "화이트리스트를 확인해 주세요."
        ),
        "tool.mail_allowlist_empty": (
            "수신자 화이트리스트가 비어 있어 발송할 수 없습니다. "
            "화이트리스트를 먼저 설정해 주세요."
        ),
        "tool.tool_disabled": (
            "비활성화된 도구입니다. 도구를 활성화한 뒤 다시 시도해 주세요."
        ),
        "tool.tool_scope_denied": (
            "현재 역할로는 이 도구를 사용할 수 없습니다. 서버 도구 범위를 확인해 주세요."
        ),
        "tool.resource_scope_denied": (
            "허용된 리소스 범위를 벗어난 요청입니다. 대상 리소스 범위를 확인해 주세요."
        ),
        "tool.mail_read_state_not_verified": (
            "이메일 조회·읽음 처리는 MCP 도구만 허용됩니다."
        ),
        "tool.tool_arguments_changed": (
            "요청된 인수 또는 리소스가 호출 생성 시점과 다릅니다. "
            "새 호출을 생성해 주세요."
        ),
        "tool.tool_call_expired": (
            "호출 유효 시간이 지났습니다. 새 호출을 생성해 주세요."
        ),
        "tool.tool_call_already_claimed": (
            "이미 실행되었거나 실행 중인 호출입니다. 중복 실행하지 않습니다."
        ),
        "tool.idempotency_conflict": (
            "같은 Idempotency-Key로 다른 요청이 접수되었습니다. "
            "요청 인수를 확인해 주세요."
        ),
        "tool.legacy_approval_record_obsolete": (
            "과거 승인 대기 호출은 더 이상 실행할 수 없습니다. 새 호출을 생성해 주세요."
        ),
        "tool.policy_changed": "도구 정책이 변경되었습니다. 새 호출을 생성해 주세요.",
        "tool.tool_definition_changed": (
            "도구 정의가 변경되었습니다. 새 호출을 생성해 주세요."
        ),
        "tool.integration_changed": (
            "MCP 통합 설정이 변경되었습니다. 새 호출을 생성해 주세요."
        ),
        "tool.integration_unavailable": (
            "MCP 통합 저장소에 연결할 수 없습니다. 잠시 후 다시 시도해 주세요."
        ),
        "tool.tool_unavailable": (
            "도구를 지금 실행할 수 없습니다. 잠시 후 다시 시도해 주세요."
        ),
        "tool.transport_unavailable": (
            "MCP 전송 연결을 사용할 수 없습니다. 통합 상태를 확인해 주세요."
        ),
        "tool.cwd_not_allowed": (
            "허용되지 않은 작업 디렉터리입니다. MCP 작업 디렉터리 설정을 확인해 주세요."
        ),
        "tool.command_not_allowed": (
            "허용되지 않은 MCP 명령입니다. 명령 허용 목록을 확인해 주세요."
        ),
        "tool.invalid_arguments": (
            "도구 인수 형식이 올바르지 않습니다. 인수 스키마를 확인해 주세요."
        ),
        "tool.tool_schema_invalid": (
            "MCP 도구 스키마가 올바르지 않아 사용할 수 없습니다."
        ),
        "tool.tool_output_invalid": (
            "도구 출력이 MCP outputSchema와 맞지 않아 결과를 사용할 수 없습니다. "
            "자동으로 다시 실행하지 않습니다."
        ),
        "tool.tool_input_required": (
            "도구가 추가 입력을 요구해 자동으로 실행하지 않았습니다. "
            "새 호출을 만들어 입력을 제공해 주세요."
        ),
        "tool.unknown_tool": "등록되지 않은 도구입니다. 도구 ID를 확인해 주세요.",
        "tool.tool_storage_unavailable": (
            "도구 저장소에 연결할 수 없습니다. 잠시 후 다시 시도해 주세요."
        ),
        "tool.tool_call_missing": "요청한 도구 호출을 찾을 수 없습니다.",
        "tool.principal_changed": (
            "인증 상태가 변경되었습니다. 다시 인증한 뒤 시도해 주세요."
        ),
        "tool.policy_missing": "이 도구 효과에 대한 정책이 없습니다.",
        "tool.tool_call_state_conflict": (
            "도구 호출 상태가 실행 완료 처리와 충돌합니다."
        ),
        "tool.tool_timeout": (
            "도구 실행 시간이 초과되었습니다. "
            "결과가 불명확하므로 자동으로 다시 실행하지 않습니다."
        ),
        "tool.tool_adapter_failed": (
            "도구 연동에서 오류가 발생했습니다. "
            "결과가 불명확하므로 자동으로 다시 실행하지 않습니다."
        ),
        "tool.permission_filter_denied": (
            "권한 필터가 이 사용자 등록 MCP 도구 호출을 허용하지 않았습니다. "
            "요청 내용과 권한 범위를 확인해 주세요."
        ),
        "tool.permission_filter_invalid": (
            "권한 필터의 판정 형식이 올바르지 않아 사용자 등록 MCP 도구 호출을 "
            "진행하지 않았습니다. 잠시 후 다시 시도해 주세요."
        ),
        "tool.permission_filter_unavailable": (
            "권한 필터를 실행할 수 없어 사용자 등록 MCP 도구 호출을 진행하지 "
            "않았습니다. 잠시 후 다시 시도해 주세요."
        ),
        "tool.tool_outcome_unknown": (
            "이전 도구 실행 결과가 불명확합니다. 자동으로 다시 실행하지 않습니다."
        ),
        "tool.malformed_tool_call": (
            "모델이 형식이 잘못되거나 잘린 도구 호출을 반환했습니다."
        ),
        "tool.model_step_limit_exceeded": (
            "도구 호출 단계가 허용 한도를 초과했습니다."
        ),
        "tool.tool_call_limit_exceeded": (
            "도구 호출 횟수가 허용 한도를 초과했습니다."
        ),
        "tool.fallback": "도구 정책 또는 실행 상태를 확인해 주세요.",
        "chat.conflict_state": "대화 상태가 변경되어 처리할 수 없습니다.",
        "chat.idempotency_conflict": "이미 사용된 요청 ID입니다.",
        "notifications.test_summary": "테스트 알림입니다.",
        "notifications.not_found": "요청한 항목을 찾을 수 없습니다.",
        "notifications.policy_version_conflict": "알림 설정 버전을 확인해 주세요.",
        "notifications.mail_unavailable": "메일 발송 경로를 사용할 수 없습니다.",
        "notifications.storage_unavailable": "알림 저장소에 연결할 수 없습니다.",
        "notifications.channel_version_conflict": (
            "알림 채널 설정 버전을 확인해 주세요."
        ),
        "notifications.channel_not_configured": "알림 채널이 설정되지 않았습니다.",
        "notifications.target_not_allowed": "허용되지 않은 대상 주소입니다.",
        "notifications.email_subject": "[PDA] {severity} 알림",
        "memory.not_found": "기억을 찾을 수 없습니다.",
        "memory.conflict": "기억 버전 또는 상태를 확인해 주세요.",
        "memory.storage_unavailable": "기억 저장소를 사용할 수 없습니다.",
        "knowledge.not_found": "지식 항목을 찾을 수 없습니다.",
        "knowledge.conflict": "지식 버전 또는 상태를 확인해 주세요.",
        "knowledge.forbidden": "지식 접근 권한이 없습니다.",
        "knowledge.invalid_input": "지식 입력값을 확인해 주세요.",
        "knowledge.ephemeral_disallowed": "임시 대화의 지식은 저장할 수 없습니다.",
        "knowledge.index_switch_failed": "임베딩 색인을 전환할 수 없습니다.",
        "knowledge.invalid_dimension": "임베딩 차원을 확인해 주세요.",
        "knowledge.embedding_unavailable": "임베딩 제공자를 사용할 수 없습니다.",
        "knowledge.service_unavailable": "지식 서비스를 사용할 수 없습니다.",
        "retention.version_conflict": "보존 설정 버전을 확인해 주세요.",
        "retention.storage_unavailable": (
            "보존 설정 저장소에 연결할 수 없습니다."
        ),
        "retention.external_provider_note": (
            "외부 AI Provider로 전송된 요청·응답은 Provider의 보존·삭제 정책을 "
            "따르며, 서버가 Provider 측 사본의 즉시 삭제를 보장하지 않습니다. "
            "전송은 현재 대화 맥락과 설정된 기억 범위로 최소화합니다."
        ),
        "retention.backup_delay_note": (
            "삭제 tombstone은 백업 복원 후 다시 적용되지만, 이미 생성된 백업 사본의 물리적 "
            "삭제는 백업 주기와 보존 기간에 따라 지연됩니다."
        ),
        "character.conflict": (
            "구성 연결·버전 또는 처리 중인 대화를 확인해 주세요."
        ),
        "character.bundle_invalid": "캐릭터 묶음을 활성화할 수 없습니다.",
        "character_activation.validation_unavailable": (
            "캐릭터 묶음을 미리 검증할 수 없습니다."
        ),
        "character_activation.core_version_unsupported": (
            "캐릭터 성격 코어 버전을 지원할 수 없습니다."
        ),
        "character_activation.tone_invalid": "성격 말투 범위가 올바르지 않습니다.",
        "character_activation.system_prompt_too_long": (
            "System prompt 길이가 제한을 초과했습니다."
        ),
        "character_activation.name_invalid": "캐릭터 이름 범위가 올바르지 않습니다.",
        "character_activation.live2d_path_invalid": "Live2D 경로가 올바르지 않습니다.",
        "character_activation.live2d_path_escape": (
            "Live2D 경로가 모델 디렉터리를 벗어났습니다."
        ),
        "character_activation.live2d_symlink": "Live2D 심볼릭 링크는 사용할 수 없습니다.",
        "character_activation.live2d_rig_missing": "Live2D rig 파일을 찾을 수 없습니다.",
        "character_activation.live2d_rig_size_invalid": (
            "Live2D rig 파일 크기가 올바르지 않습니다."
        ),
        "character_activation.live2d_rig_unreadable": "Live2D rig 파일을 읽을 수 없습니다.",
        "character_activation.live2d_rig_invalid": "Live2D rig 형식이 올바르지 않습니다.",
        "character_activation.live2d_part_invalid": "Live2D part 형식이 올바르지 않습니다.",
        "character_activation.live2d_part_missing": (
            "Live2D part 파일을 찾을 수 없습니다."
        ),
        "character_activation.live2d_part_size_invalid": (
            "Live2D part 파일 크기가 올바르지 않습니다."
        ),
        "character_activation.live2d_bundle_too_large": (
            "Live2D 묶음 용량이 제한을 초과했습니다."
        ),
        "character_activation.voice_provider_unset": (
            "음성 Provider가 설정되지 않았습니다."
        ),
        "character_activation.tts_provider_unavailable": (
            "활성화된 TTS Provider를 사용할 수 없습니다."
        ),
        "character_activation.voice_unavailable": (
            "선택한 음성을 Provider에서 사용할 수 없습니다."
        ),
        "character_activation.speech_profile_missing": (
            "저장된 음성 프로파일을 찾을 수 없습니다."
        ),
        "character_activation.speech_profile_owner_mismatch": (
            "음성 프로파일 소유 캐릭터가 일치하지 않습니다."
        ),
        "character_activation.fallback_binding_invalid": (
            "대체 음성 바인딩이 올바르지 않습니다."
        ),
        "character_activation.fallback_provider_unavailable": (
            "대체 음성 Provider를 사용할 수 없습니다."
        ),
        "character_activation.fallback_voice_unavailable": (
            "대체 음성 바인딩의 음성을 사용할 수 없습니다."
        ),
        "personality.calibration_in_progress": "보정이 진행 중입니다.",
        "personality.calibration_failed": (
            "보정에 실패해 기존 설정을 유지했습니다."
        ),
        "personality.conflict": (
            "성격 버전 또는 처리 중인 대화를 확인해 주세요."
        ),
        "personality.storage_unavailable": "성격 저장소를 사용할 수 없습니다.",
        "card_fill.provider_unconfigured": (
            "채울 모델로 사용할 등록 LLM Provider가 없습니다."
        ),
        "card_fill.invalid_model_output": (
            "모델 응답을 성격 말투로 해석하지 못했습니다."
        ),
        "card_fill.provider_busy": (
            "다른 LLM 요청을 처리 중입니다. 잠시 후 다시 시도해 주세요."
        ),
        "card_fill.quota_exceeded": (
            "LLM 사용 한도에 도달해 채우지 못했습니다."
        ),
        "card_fill.provider_error": (
            "중립 모델 호출에 실패해 채우지 못했습니다."
        ),
        "api.invalid_request": "입력값을 확인해 주세요.",
        "api.auth_required": "인증된 소유자 세션이 필요합니다.",
        "api.origin_denied": "이 페이지에서 요청을 보낼 수 없습니다.",
        "api.not_found": "요청한 항목을 찾을 수 없습니다.",
        "api.request_error": "요청을 처리할 수 없습니다.",
        "api.queue_full": "대기 중인 메시지를 처리하고 있습니다.",
        "api.chat_storage_unavailable": "대화 저장소에 연결할 수 없습니다.",
        "api.context_capture_conflict": (
            "다른 곳에서 캡처 설정이 변경되었습니다. 다시 확인한 뒤 저장해 주세요."
        ),
        "api.context_capture_storage_unavailable": (
            "진단 저장소를 사용할 수 없습니다."
        ),
        "emotion.storage_unavailable": "감정 저장소에 연결할 수 없습니다.",
        "speech.preview_in_progress": "미리 듣기가 진행 중입니다.",
        "speech.profile_version_conflict": (
            "표현 프로파일 버전이 변경되었습니다. "
            "최신 값을 불러온 뒤 다시 시도해 주세요."
        ),
        "speech.binding_provider_unavailable": (
            "설정한 대체 음성 Provider를 찾을 수 없습니다."
        ),
        "speech.binding_provider_disabled": (
            "비활성화된 Provider는 대체 음성으로 사용할 수 없습니다."
        ),
        "speech.binding_tts_unsupported": (
            "이 Provider는 음성 합성을 지원하지 않습니다."
        ),
        "speech.binding_model_mismatch": (
            "Provider에 설정된 음성 모델과 일치하지 않습니다."
        ),
        "speech.binding_voice_unavailable": (
            "선택한 음성을 이 Provider에서 사용할 수 없습니다."
        ),
        "providers.not_found": "등록된 Provider를 찾을 수 없습니다.",
        "providers.duplicate_key_scope": (
            "동일한 API 키와 엔드포인트 조합은 중복 등록할 수 없습니다."
        ),
        "providers.duplicate_key": "이미 등록된 Provider 식별자입니다.",
        "providers.provider_disabled": (
            "비활성화된 Provider는 테스트할 수 없습니다. "
            "Provider를 활성화한 뒤 다시 테스트해 주세요."
        ),
        "providers.storage_unavailable": "Provider 저장소에 연결할 수 없습니다.",
        "providers.endpoint_unresolved": (
            "Provider 호스트를 찾을 수 없습니다. 엔드포인트 주소를 확인해 주세요."
        ),
        "providers.endpoint_blocked": (
            "보안 정책상 허용되지 않는 엔드포인트 주소입니다."
        ),
        "providers.slot_release_rejected": (
            "슬롯이 활성 프로세스에 의해 점유 중이거나 "
            "요청 ID·epoch가 일치하지 않습니다."
        ),
        "providers.install_apply_failed": (
            "설치용 Provider 설정을 적용할 수 없습니다."
        ),
        "providers.decision_options_only_for_decision": (
            "decision_options는 Decision Provider에만 설정할 수 있습니다."
        ),
        "providers.systemone_evaluate_only": (
            "SystemOne Decision Provider는 evaluate 모드만 지원합니다."
        ),
        "providers.mtls_file_missing": (
            "mTLS {label} 파일을 찾을 수 없습니다: {path}"
        ),
        "providers.decision_capability_only": (
            "Decision Provider는 decision 기능만 사용할 수 있습니다."
        ),
        "providers.decision_capability_requires_decision_adapter": (
            "decision 기능은 Decision Provider 타입에서만 사용할 수 있습니다."
        ),
        "providers.unsupported_capability": (
            "{adapter_type} Provider는 {capabilities} 기능을 지원하지 않습니다."
        ),
        "integrations.integration_missing": "요청한 MCP 통합을 찾을 수 없습니다.",
        "integrations.integration_label_conflict": (
            "같은 이름의 MCP 통합이 이미 있습니다."
        ),
        "integrations.command_not_allowed": "허용되지 않은 STDIO 실행 명령입니다.",
        "integrations.cwd_not_allowed": (
            "허용되지 않은 STDIO 작업 디렉터리입니다."
        ),
        "integrations.endpoint_not_allowed": (
            "MCP endpoint는 HTTPS 주소여야 합니다."
        ),
        "integrations.auth_not_allowed": (
            "MCP HTTP 통합에만 인증을 설정할 수 있습니다."
        ),
        "integrations.secret_required": "인증 방식에 필요한 비밀값을 입력해 주세요.",
        "integrations.auth_header_required": "인증 헤더 이름을 확인해 주세요.",
        "integrations.auth_query_param_required": (
            "인증 쿼리 파라미터 이름을 확인해 주세요."
        ),
        "integrations.oauth2_token_url_required": (
            "OAuth2 토큰 URL을 입력해 주세요."
        ),
        "integrations.oauth2_token_url_invalid": (
            "OAuth2 토큰 URL은 HTTPS여야 합니다."
        ),
        "integrations.oauth2_client_id_required": (
            "OAuth2 Client ID를 입력해 주세요."
        ),
        "integrations.oauth2_authorization_url_required": (
            "OAuth2 인증 URL을 입력해 주세요."
        ),
        "integrations.oauth2_authorization_url_invalid": (
            "OAuth2 인증 URL은 HTTPS여야 합니다."
        ),
        "integrations.oauth_discovery_failed": (
            "MCP 서버의 OAuth 설정을 자동으로 찾지 못했습니다."
        ),
        "integrations.oauth_registration_failed": (
            "OAuth 클라이언트를 자동으로 등록하지 못했습니다."
        ),
        "integrations.oauth_not_configured": (
            "OAuth2 Authorization Code 설정이 완료되지 않았습니다."
        ),
        "integrations.oauth_state_invalid": (
            "OAuth2 인증 상태가 유효하지 않거나 만료되었습니다."
        ),
        "integrations.oauth_exchange_failed": (
            "OAuth2 토큰 교환에 실패했습니다."
        ),
        "integrations.oauth_not_authorized": (
            "OAuth2 인증이 필요합니다. 연동 화면에서 인증을 시작해 주세요."
        ),
        "integrations.oauth_token_refresh_failed": (
            "OAuth2 토큰을 갱신하지 못했습니다. 다시 인증해 주세요."
        ),
        "integrations.secret_missing": (
            "MCP 인증 비밀이 저장되지 않았습니다. 비밀값을 다시 입력해 주세요."
        ),
        "integrations.integration_disabled": "비활성화된 MCP 통합입니다.",
        "integrations.discovery_failed": (
            "MCP 서버에서 도구 목록을 가져오지 못했습니다."
        ),
        "integrations.template_invalid": (
            "위젯 템플릿 형식이 올바르지 않습니다."
        ),
        "integrations.template_too_large": (
            "위젯 템플릿이 허용 크기를 초과했습니다."
        ),
        "integrations.template_required": "위젯 템플릿이 필요합니다.",
        "integrations.guideline_required": "위젯 가이드라인이 필요합니다.",
        "integrations.guideline_too_large": (
            "위젯 가이드라인이 허용 크기를 초과했습니다."
        ),
        "integrations.params_schema_invalid": (
            "위젯 파라미터 스키마가 올바르지 않습니다."
        ),
        "integrations.params_schema_too_large": (
            "위젯 파라미터 스키마가 허용 크기를 초과했습니다."
        ),
        "integrations.request_timed_out_cf": (
            "요청 대기 시간이 초과되었습니다. "
            "백그라운드에서 계속 처리 중일 수 있습니다."
        ),
        "integrations.request_timed_out_server": (
            "서버에서 요청 대기 시간이 초과되었습니다."
        ),
        "integrations.request_timed_out": (
            "브라우저에서 요청 대기 시간이 초과되었습니다."
        ),
        "integrations.integration_storage_unavailable": (
            "MCP 통합 저장소에 연결할 수 없습니다."
        ),
        "integrations.fallback": "MCP 통합 요청을 처리할 수 없습니다.",
        "mail.mail_policy_read_not_allowed": (
            "이 계정은 읽기가 꺼져 있어 조회·검색·읽음 처리를 할 수 없습니다."
        ),
        "mail.mail_policy_write_not_allowed": (
            "이 계정은 쓰기가 꺼져 있어 발송할 수 없습니다."
        ),
        "mail.mail_policy_operation_not_allowed": (
            "사이드채널 알림 경로는 발송만 허용합니다."
        ),
        "mail.mail_account_mode_not_supported": (
            "계정 모드에서 지원하지 않는 작업입니다."
        ),
        "mail.mail_account_disabled": "비활성화된 메일 계정입니다.",
        "mail.mail_recipient_not_allowed": (
            "수신자가 메일 화이트리스트에 없어 발송할 수 없습니다."
        ),
        "mail.mail_allowlist_empty": (
            "수신자 화이트리스트가 비어 있어 발송할 수 없습니다."
        ),
        "mail.not_found": "요청한 메일 계정을 찾을 수 없습니다.",
        "mail.conflict": "같은 이름의 메일 계정이 이미 있습니다.",
        "mail.storage_unavailable": "메일 저장소에 연결할 수 없습니다.",
        "mail.policy_fallback": "메일 정책상 허용되지 않은 작업입니다.",
        "frames.invalid_request": "프레임 요청 형식을 확인해 주세요.",
        "frames.invalid_frame": "프레임 이미지를 해석할 수 없습니다.",
        "frames.frame_too_large": "프레임 크기가 제한을 초과했습니다.",
        "frames.frame_dimensions_too_large": "프레임 해상도가 제한을 초과했습니다.",
        "frames.unsupported_frame_type": "지원하지 않는 프레임 형식입니다.",
        "frames.frame_type_mismatch": (
            "선언한 형식과 실제 프레임 내용이 일치하지 않습니다."
        ),
        "frames.frame_rate_limited": "프레임 분석 요청이 너무 잦습니다.",
        "frames.frame_out_of_order": "프레임 순서가 올바르지 않습니다.",
        "frames.frame_in_progress": "이전 프레임을 분석하고 있습니다.",
        "frames.capture_cancelled": "종료된 캡처 세션입니다.",
        "frames.vision_unavailable": "Vision 분석 기능을 사용할 수 없습니다.",
        "frames.vision_busy": "Vision 분석 대기열이 가득 찼습니다.",
        "frames.vision_timeout": "Vision 분석 시간이 초과되었습니다.",
        "frames.vision_rate_limited": "Vision 제공자가 요청을 제한했습니다.",
        "frames.vision_auth_failed": "Vision 제공자 인증에 실패했습니다.",
        "frames.vision_failed": "Vision 분석에 실패했습니다.",
        "frames.client_disconnected": "클라이언트 연결이 종료되었습니다.",
        "frames.fallback": "프레임 요청을 처리할 수 없습니다.",
        "timezone.invalid_timezone": "유효한 IANA 시간대를 입력해 주세요.",
        "timezone.storage_unavailable": "서버 시간대 저장소에 연결할 수 없습니다.",
        "timezone.server_timezone_conflict": (
            "서버 시간대가 변경되었습니다. 최신 값을 확인해 주세요."
        ),
        "timezone.config_missing": "설치용 설정 파일을 찾을 수 없습니다.",
        "timezone.config_unreadable": "설치용 설정 파일을 읽을 수 없습니다.",
        "timezone.config_corrupt": "설치용 설정 파일 형식이 올바르지 않습니다.",
        "timezone.invalid_config": "설치용 설정 값이 올바르지 않습니다.",
        "timezone.unsupported_schema_version": (
            "지원하지 않는 설치용 설정 스키마 버전입니다."
        ),
        "timezone.install_config_failed": "설치용 설정을 처리할 수 없습니다.",
        "timezone.install_config_write_failed": (
            "설치용 설정 파일을 저장할 수 없습니다. 기존 파일은 변경하지 않았습니다."
        ),
        "jobs.not_found": "요청한 항목을 찾을 수 없습니다.",
        "jobs.conflict": "작업 상태가 변경되어 처리할 수 없습니다.",
        "jobs.unavailable": "현재 상태에서는 작업을 처리할 수 없습니다.",
        "jobs.storage_unavailable": "작업 저장소에 연결할 수 없습니다.",
        "proactive.policy_conflict": "능동 알림 설정 버전을 확인해 주세요.",
        "proactive.unavailable": "능동 알림 설정 저장소에 연결할 수 없습니다.",
        "operations.audit_unavailable": "감사 기록 저장소에 연결할 수 없습니다.",
        "briefing.title": "서버 상태",
        "briefing.readiness_ready": "정상",
        "briefing.readiness_blocked": "차단됨",
        "briefing.readiness_stale": "응답 지연",
        "briefing.readiness_missing": "상태 없음",
        "file_storage.invalid_config": "파일 저장소 설정을 확인해 주세요.",
        "file_storage.root_unwritable": "파일 저장소 경로에 쓸 수 없습니다.",
        "file_storage.access_denied": "파일 저장소 경로에 접근할 수 없습니다.",
        "file_storage.timeout": "파일 저장소 확인 시간이 초과되었습니다.",
        "file_storage.unreachable": "파일 저장소에 연결할 수 없습니다.",
        "file_storage.bucket_missing": "파일 저장소 버킷을 찾을 수 없습니다.",
        "file_storage.s3_access_denied": "파일 저장소에 접근할 수 없습니다.",
        "integrations.mail_mcp_managed_fields_immutable": (
            "메일 MCP 통합의 실행 설정은 서버가 관리하므로 변경할 수 없습니다."
        ),
        "mail.mcp_runtime_error": "메일 MCP를 실행할 수 없습니다.",
        "mail.not_mail_mcp_integration": "메일 MCP 통합만 수정할 수 있습니다.",
        "mail.mcp_null_field": "메일 MCP 설정 값은 null일 수 없습니다.",
    },
    "ja": {
        "invalid_locale": "サポートされていない言語です。",
        "server_locale_conflict": (
            "サーバーの言語が変更されました。最新の値を確認してください。"
        ),
        "server_locale_conflict_detail": (
            "サーバーの言語が {current_locale} に変更されました。"
            "最新の値を確認してください。"
        ),
        "server_locale_unavailable": "サーバー言語の保存先に接続できません。",
        "server_locale_yaml_missing": "インストール設定ファイルが見つかりません。",
        "server_locale_yaml_invalid": (
            "インストール設定ファイルの形式が正しくありません。"
        ),
        "server_locale_write_failed": (
            "インストール設定ファイルを保存できません。"
            "既存のファイルは変更されていません。"
        ),
        "unsupported_schema_version": (
            "サポートされていないインストール設定スキーマバージョンです。"
        ),
        "server_locale_invalid_payload": ("サーバー言語の設定値が正しくありません。"),
        "setup_token_invalid": "セットアップトークンを確認してください。",
        "setup_token_expired": (
            "セットアップトークンの有効期限が切れました。"
            "サーバーを再起動して新しいセットアップトークンを発行してください。"
        ),
        "setup_already_configured": "サーバー設定はすでに保存されています。",
        "setup_in_progress": "サーバー設定を保存しています。",
        "invalid_server_config": "サーバー接続情報を確認してください。",
        "install_config_invalid": "インストール設定を検証できませんでした。",
        "install_config_write_failed": (
            "インストール設定ファイルを保存できません。"
            "既存のファイルは変更されていません。"
        ),
        "bootstrap_token_guidance": (
            "セットアップトークンの有効期限が切れました。"
            "サーバーを再起動して新しいセットアップトークンを発行してください。"
        ),
        "invalid_origin": "HTTPS で始まる正規のサーバーアドレスを入力してください。",
        "invalid_timezone": "有効な IANA タイムゾーンを入力してください。",
        "invalid_postgres_config": "PostgreSQL 接続情報を確認してください。",
        "invalid_postgres_host": "PostgreSQL ホストを確認してください。",
        "invalid_postgres_port": "PostgreSQL ポートを確認してください。",
        "invalid_postgres_database": "PostgreSQL データベース名を確認してください。",
        "invalid_postgres_username": "PostgreSQL ユーザー名を確認してください。",
        "invalid_postgres_password": "PostgreSQL パスワードを確認してください。",
        "invalid_postgres_sslmode": "PostgreSQL SSL モードを確認してください。",
        "invalid_redis_config": "Redis 接続情報を確認してください。",
        "invalid_redis_host": "Redis ホストを確認してください。",
        "invalid_redis_port": "Redis ポートを確認してください。",
        "invalid_redis_database": "Redis DB 番号を確認してください。",
        "invalid_redis_username": "Redis ユーザー名を確認してください。",
        "invalid_redis_password": "Redis パスワードを確認してください。",
        "invalid_redis_tls": "Redis TLS 設定を確認してください。",
        "postgres_unreachable": "PostgreSQL に接続できません。",
        "redis_unreachable": "Redis に接続できません。",
        "setup_state_storage_unavailable": ("初期設定状態の保存先に接続できません。"),
        "provider_storage_unavailable": "Provider の保存先に接続できません。",
        "timezone_storage_unavailable": (
            "サーバータイムゾーンの保存先に接続できません。"
        ),
        "setup_state_write_failed": "初期設定状態を保存できません。",
        "setup_already_completed": "初期設定はすでに完了しています。",
        "provider_test_required": (
            "有効な Provider のうち少なくとも 1 つが最後の接続・モデルテストに"
            "合格している必要があります。"
        ),
        "device_proof_required": "デバイス証明が必要です。",
        "device_proof_invalid": "デバイス証明を確認できません。",
        "device_revoked": "無効化されたデバイスです。",
        "device_trust_expired": "デバイスの信頼が期限切れになりました。",
        "step_up_required": "最近のユーザー検証が必要です。",
        "challenge_invalid": "リクエストのチャレンジが無効です。",
        "session_expired": "セッションが期限切れになりました。",
        "session_idle_expired": ("セッションがアイドル状態で期限切れになりました。"),
        "session_revoked": "セッションが無効化されました。",
        "auth_unavailable": "認証ストレージを使用できません。",
        "csrf_rejected": "CSRF トークンが無効です。",
        "rate_limited": "リクエストの上限を超えました。",
        "invalid_request": "入力値を確認してください。",
        "connection_ticket_required": "接続チケットが必要です。",
        "connection_ticket_invalid": "接続チケットが無効です。",
        "connection_reproof_required": "接続の再証明が必要です。",
        "auth_storage_unavailable": "認証ストレージを使用できません。",
        "auth_generic_error": "リクエストを処理できません。",
        "auth_disabled_warning": (
            "アプリ認証が無効になっています。外部の保護レイヤーが必要です。"
        ),
        "attachment.consent_required": "添付ファイルの分析と送信への同意が必要です。",
        "attachment.empty_file": "空のファイルは添付できません。",
        "attachment.too_large": "添付ファイルがサイズ制限を超えました。",
        "attachment.unsupported_type": "サポートされていない添付形式です。",
        "attachment.type_mismatch": (
            "ファイル拡張子、MIME タイプと実際の内容が一致しません。"
        ),
        "attachment.invalid_filename": "添付ファイル名を確認してください。",
        "attachment.active_content": (
            "マクロ、スクリプト、実行可能なコンテンツを含むファイルは添付できません。"
        ),
        "attachment.archive_unsafe": (
            "展開パスまたはシンボリックリンクが安全ではありません。"
        ),
        "attachment.archive_bomb": "展開後のサイズが許容範囲を超えました。",
        "attachment.encrypted_file": "暗号化されたファイルは分析できません。",
        "attachment.parse_failed": "添付ファイルを分析できませんでした。",
        "attachment.parse_timeout": (
            "添付ファイルの分析時間が制限を超えました。"
        ),
        "attachment.attachment_limit": (
            "1 つのメッセージに添付できるファイル数を超えました。"
        ),
        "attachment.attachment_unavailable": (
            "使用できないか期限切れの添付ファイルです。"
        ),
        "attachment.attachment_not_found": "添付ファイルが見つかりません。",
        "tool.immutable_deny": (
            "サーバー変更、メールの削除・移動、決済、シェル、Docker ソケット"
            "ツールはポリシー上常に拒否されます。"
        ),
        "tool.mail_account_access_denied": (
            "このメールアカウントの R/W 設定で許可されていない操作です。"
            "アカウント設定を確認してください。"
        ),
        "tool.mail_policy_read_not_allowed": (
            "このメールアカウントは読み取りが無効なため、"
            "閲覧・検索・既読処理ができません。"
        ),
        "tool.mail_policy_write_not_allowed": (
            "このメールアカウントは書き込みが無効なため送信できません。"
        ),
        "tool.mail_account_disabled": "無効化されたメールアカウントです。",
        "tool.mail_account_mode_not_supported": (
            "アカウントモードではサポートされていない操作です。"
        ),
        "tool.mail_recipient_not_allowed": (
            "受信者がメールのホワイトリストにないため送信できません。"
            "ホワイトリストを確認してください。"
        ),
        "tool.mail_allowlist_empty": (
            "受信者のホワイトリストが空のため送信できません。"
            "先にホワイトリストを設定してください。"
        ),
        "tool.tool_disabled": (
            "無効化されたツールです。ツールを有効にしてから再試行してください。"
        ),
        "tool.tool_scope_denied": (
            "現在の役割ではこのツールを使用できません。"
            "サーバーのツール範囲を確認してください。"
        ),
        "tool.resource_scope_denied": (
            "許可されたリソース範囲を超えたリクエストです。"
            "対象リソースの範囲を確認してください。"
        ),
        "tool.mail_read_state_not_verified": (
            "メールの閲覧・既読処理は MCP ツールのみ許可されます。"
        ),
        "tool.tool_arguments_changed": (
            "要求された引数またはリソースが呼び出し作成時点と異なります。"
            "新しい呼び出しを作成してください。"
        ),
        "tool.tool_call_expired": (
            "呼び出しの有効期限が切れました。新しい呼び出しを作成してください。"
        ),
        "tool.tool_call_already_claimed": (
            "すでに実行済みまたは実行中の呼び出しです。重複実行しません。"
        ),
        "tool.idempotency_conflict": (
            "同じ Idempotency-Key で別のリクエストが受け付けられました。"
            "リクエストの引数を確認してください。"
        ),
        "tool.legacy_approval_record_obsolete": (
            "過去の承認待ち呼び出しは実行できません。"
            "新しい呼び出しを作成してください。"
        ),
        "tool.policy_changed": (
            "ツールポリシーが変更されました。新しい呼び出しを作成してください。"
        ),
        "tool.tool_definition_changed": (
            "ツール定義が変更されました。新しい呼び出しを作成してください。"
        ),
        "tool.integration_changed": (
            "MCP 統合設定が変更されました。新しい呼び出しを作成してください。"
        ),
        "tool.integration_unavailable": (
            "MCP 統合ストレージに接続できません。しばらくしてから再試行してください。"
        ),
        "tool.tool_unavailable": (
            "現在このツールを実行できません。しばらくしてから再試行してください。"
        ),
        "tool.transport_unavailable": (
            "MCP 転送接続を使用できません。統合の状態を確認してください。"
        ),
        "tool.cwd_not_allowed": (
            "許可されていない作業ディレクトリです。"
            "MCP の作業ディレクトリ設定を確認してください。"
        ),
        "tool.command_not_allowed": (
            "許可されていない MCP コマンドです。"
            "コマンドの許可リストを確認してください。"
        ),
        "tool.invalid_arguments": (
            "ツール引数の形式が正しくありません。引数スキーマを確認してください。"
        ),
        "tool.tool_schema_invalid": (
            "MCP ツールスキーマが正しくないため使用できません。"
        ),
        "tool.tool_output_invalid": (
            "ツール出力が MCP outputSchema と一致しないため結果を使用できません。"
            "自動的には再実行しません。"
        ),
        "tool.tool_input_required": (
            "ツールが追加の入力を要求したため自動実行しませんでした。"
            "新しい呼び出しを作成して入力を提供してください。"
        ),
        "tool.unknown_tool": (
            "登録されていないツールです。ツール ID を確認してください。"
        ),
        "tool.tool_storage_unavailable": (
            "ツールストレージに接続できません。しばらくしてから再試行してください。"
        ),
        "tool.tool_call_missing": "要求されたツール呼び出しが見つかりません。",
        "tool.principal_changed": (
            "認証状態が変更されました。再度認証してから試してください。"
        ),
        "tool.policy_missing": "このツール効果に対するポリシーがありません。",
        "tool.tool_call_state_conflict": (
            "ツール呼び出しの状態が実行完了処理と競合します。"
        ),
        "tool.tool_timeout": (
            "ツールの実行時間が超過しました。"
            "結果が不明確なため自動的には再実行しません。"
        ),
        "tool.tool_adapter_failed": (
            "ツール連携でエラーが発生しました。"
            "結果が不明確なため自動的には再実行しません。"
        ),
        "tool.permission_filter_denied": (
            "権限フィルターがこのユーザー登録 MCP ツール呼び出しを許可しませんでした。"
            "リクエスト内容と権限範囲を確認してください。"
        ),
        "tool.permission_filter_invalid": (
            "権限フィルターの判定形式が正しくないため、"
            "ユーザー登録 MCP ツール呼び出しを進めませんでした。"
            "しばらくしてから再試行してください。"
        ),
        "tool.permission_filter_unavailable": (
            "権限フィルターを実行できないため、"
            "ユーザー登録 MCP ツール呼び出しを進めませんでした。"
            "しばらくしてから再試行してください。"
        ),
        "tool.tool_outcome_unknown": (
            "前回のツール実行結果が不明確です。自動的には再実行しません。"
        ),
        "tool.malformed_tool_call": (
            "モデルが形式の誤った、または途中で切れたツール呼び出しを返しました。"
        ),
        "tool.model_step_limit_exceeded": (
            "ツール呼び出しのステップが許容上限を超えました。"
        ),
        "tool.tool_call_limit_exceeded": (
            "ツール呼び出し回数が許容上限を超えました。"
        ),
        "tool.fallback": "ツールポリシーまたは実行状態を確認してください。",
        "chat.conflict_state": "会話の状態が変更されたため処理できません。",
        "chat.idempotency_conflict": "すでに使用されたリクエスト ID です。",
        "notifications.test_summary": "テスト通知です。",
        "notifications.not_found": "要求された項目が見つかりません。",
        "notifications.policy_version_conflict": "通知設定のバージョンを確認してください。",
        "notifications.mail_unavailable": "メール送信経路を使用できません。",
        "notifications.storage_unavailable": "通知ストレージに接続できません。",
        "notifications.channel_version_conflict": (
            "通知チャネル設定のバージョンを確認してください。"
        ),
        "notifications.channel_not_configured": "通知チャネルが設定されていません。",
        "notifications.target_not_allowed": "許可されていない宛先アドレスです。",
        "notifications.email_subject": "[PDA] {severity} 通知",
        "memory.not_found": "記憶が見つかりません。",
        "memory.conflict": "記憶のバージョンまたは状態を確認してください。",
        "memory.storage_unavailable": "記憶ストレージを使用できません。",
        "knowledge.not_found": "知識項目が見つかりません。",
        "knowledge.conflict": "知識のバージョンまたは状態を確認してください。",
        "knowledge.forbidden": "知識へのアクセス権限がありません。",
        "knowledge.invalid_input": "知識の入力値を確認してください。",
        "knowledge.ephemeral_disallowed": "一時会話の知識は保存できません。",
        "knowledge.index_switch_failed": (
            "埋め込みインデックスを切り替えられません。"
        ),
        "knowledge.invalid_dimension": "埋め込み次元を確認してください。",
        "knowledge.embedding_unavailable": (
            "埋め込みプロバイダーを使用できません。"
        ),
        "knowledge.service_unavailable": "知識サービスを使用できません。",
        "retention.version_conflict": "保持設定のバージョンを確認してください。",
        "retention.storage_unavailable": (
            "保持設定の保存先に接続できません。"
        ),
        "retention.external_provider_note": (
            "外部 AI Provider に送信されたリクエスト・応答は Provider の"
            "保持・削除ポリシーに従い、サーバーは Provider 側のコピーの"
            "即時削除を保証しません。送信は現在の会話の文脈と設定された"
            "記憶範囲に最小限に抑えます。"
        ),
        "retention.backup_delay_note": (
            "削除 tombstone はバックアップ復元後に再適用されますが、"
            "既に作成されたバックアップコピーの物理的な削除は"
            "バックアップ周期と保持期間に応じて遅延します。"
        ),
        "character.conflict": (
            "構成の接続・バージョン、または処理中の会話を確認してください。"
        ),
        "character.bundle_invalid": "キャラクター構成を有効化できません。",
        "character_activation.validation_unavailable": (
            "キャラクター構成を事前に検証できません。"
        ),
        "character_activation.core_version_unsupported": (
            "キャラクターの性格コアバージョンに対応できません。"
        ),
        "character_activation.tone_invalid": "性格の口調の範囲が正しくありません。",
        "character_activation.system_prompt_too_long": (
            "System prompt の長さが上限を超えています。"
        ),
        "character_activation.name_invalid": "キャラクター名の範囲が正しくありません。",
        "character_activation.live2d_path_invalid": "Live2D のパスが正しくありません。",
        "character_activation.live2d_path_escape": (
            "Live2D のパスがモデルディレクトリの外を指しています。"
        ),
        "character_activation.live2d_symlink": (
            "Live2D のシンボリックリンクは使用できません。"
        ),
        "character_activation.live2d_rig_missing": (
            "Live2D rig ファイルが見つかりません。"
        ),
        "character_activation.live2d_rig_size_invalid": (
            "Live2D rig ファイルのサイズが正しくありません。"
        ),
        "character_activation.live2d_rig_unreadable": (
            "Live2D rig ファイルを読み込めません。"
        ),
        "character_activation.live2d_rig_invalid": (
            "Live2D rig の形式が正しくありません。"
        ),
        "character_activation.live2d_part_invalid": (
            "Live2D part の形式が正しくありません。"
        ),
        "character_activation.live2d_part_missing": (
            "Live2D part ファイルが見つかりません。"
        ),
        "character_activation.live2d_part_size_invalid": (
            "Live2D part ファイルのサイズが正しくありません。"
        ),
        "character_activation.live2d_bundle_too_large": (
            "Live2D バンドルの容量が上限を超えています。"
        ),
        "character_activation.voice_provider_unset": (
            "音声 Provider が設定されていません。"
        ),
        "character_activation.tts_provider_unavailable": (
            "有効な TTS Provider を使用できません。"
        ),
        "character_activation.voice_unavailable": (
            "選択した音声を Provider で使用できません。"
        ),
        "character_activation.speech_profile_missing": (
            "保存された音声プロファイルが見つかりません。"
        ),
        "character_activation.speech_profile_owner_mismatch": (
            "音声プロファイルの所有キャラクターが一致しません。"
        ),
        "character_activation.fallback_binding_invalid": (
            "代替音声バインディングが正しくありません。"
        ),
        "character_activation.fallback_provider_unavailable": (
            "代替音声 Provider を使用できません。"
        ),
        "character_activation.fallback_voice_unavailable": (
            "代替音声バインディングの音声を使用できません。"
        ),
        "personality.calibration_in_progress": "補正が進行中です。",
        "personality.calibration_failed": (
            "補正に失敗したため、既存の設定を維持しました。"
        ),
        "personality.conflict": (
            "性格のバージョン、または処理中の会話を確認してください。"
        ),
        "personality.storage_unavailable": (
            "性格ストレージを使用できません。"
        ),
        "card_fill.provider_unconfigured": (
            "入力に使用する登録済み LLM Provider がありません。"
        ),
        "card_fill.invalid_model_output": (
            "モデルの応答を性格の口調として解釈できませんでした。"
        ),
        "card_fill.provider_busy": (
            "別の LLM リクエストを処理中です。"
            "しばらくしてから再試行してください。"
        ),
        "card_fill.quota_exceeded": (
            "LLM の使用上限に達したため入力できませんでした。"
        ),
        "card_fill.provider_error": (
            "中立モデルの呼び出しに失敗したため入力できませんでした。"
        ),
        "api.invalid_request": "入力値を確認してください。",
        "api.auth_required": "認証されたオーナーのセッションが必要です。",
        "api.origin_denied": "このページからリクエストを送信できません。",
        "api.not_found": "要求された項目が見つかりません。",
        "api.request_error": "リクエストを処理できません。",
        "api.queue_full": "待機中のメッセージを処理しています。",
        "api.chat_storage_unavailable": "会話ストレージに接続できません。",
        "api.context_capture_conflict": (
            "別の場所でキャプチャ設定が変更されました。"
            "再度確認してから保存してください。"
        ),
        "api.context_capture_storage_unavailable": (
            "診断ストレージを使用できません。"
        ),
        "emotion.storage_unavailable": "感情ストレージに接続できません。",
        "speech.preview_in_progress": "試聴が進行中です。",
        "speech.profile_version_conflict": (
            "表現プロファイルのバージョンが変更されました。"
            "最新の値を読み込んでから再試行してください。"
        ),
        "speech.binding_provider_unavailable": (
            "設定した代替音声 Provider が見つかりません。"
        ),
        "speech.binding_provider_disabled": (
            "無効化された Provider は代替音声として使用できません。"
        ),
        "speech.binding_tts_unsupported": (
            "この Provider は音声合成に対応していません。"
        ),
        "speech.binding_model_mismatch": (
            "Provider に設定された音声モデルと一致しません。"
        ),
        "speech.binding_voice_unavailable": (
            "選択した音声をこの Provider で使用できません。"
        ),
        "providers.not_found": "登録された Provider が見つかりません。",
        "providers.duplicate_key_scope": (
            "同じ API キーとエンドポイントの組み合わせは重複して登録できません。"
        ),
        "providers.duplicate_key": (
            "すでに登録された Provider 識別子です。"
        ),
        "providers.provider_disabled": (
            "無効化された Provider はテストできません。"
            "Provider を有効にしてから再度テストしてください。"
        ),
        "providers.storage_unavailable": (
            "Provider の保存先に接続できません。"
        ),
        "providers.endpoint_unresolved": (
            "Provider のホストが見つかりません。"
            "エンドポイントのアドレスを確認してください。"
        ),
        "providers.endpoint_blocked": (
            "セキュリティポリシー上許可されていないエンドポイントのアドレスです。"
        ),
        "providers.slot_release_rejected": (
            "スロットがアクティブなプロセスに占有されているか、"
            "リクエスト ID・epoch が一致しません。"
        ),
        "providers.install_apply_failed": (
            "インストール用 Provider 設定を適用できません。"
        ),
        "providers.decision_options_only_for_decision": (
            "decision_options は Decision Provider にのみ設定できます。"
        ),
        "providers.systemone_evaluate_only": (
            "SystemOne Decision Provider は evaluate モードのみサポートします。"
        ),
        "providers.mtls_file_missing": (
            "mTLS {label} ファイルが見つかりません: {path}"
        ),
        "providers.decision_capability_only": (
            "Decision Provider は decision 機能のみ使用できます。"
        ),
        "providers.decision_capability_requires_decision_adapter": (
            "decision 機能は Decision Provider タイプでのみ使用できます。"
        ),
        "providers.unsupported_capability": (
            "{adapter_type} Provider は {capabilities} 機能をサポートしていません。"
        ),
        "integrations.integration_missing": (
            "要求された MCP 統合が見つかりません。"
        ),
        "integrations.integration_label_conflict": (
            "同じ名前の MCP 統合がすでにあります。"
        ),
        "integrations.command_not_allowed": (
            "許可されていない STDIO 実行コマンドです。"
        ),
        "integrations.cwd_not_allowed": (
            "許可されていない STDIO 作業ディレクトリです。"
        ),
        "integrations.endpoint_not_allowed": (
            "MCP エンドポイントは HTTPS アドレスである必要があります。"
        ),
        "integrations.auth_not_allowed": (
            "MCP HTTP 統合にのみ認証を設定できます。"
        ),
        "integrations.secret_required": (
            "認証方式に必要なシークレット値を入力してください。"
        ),
        "integrations.auth_header_required": (
            "認証ヘッダー名を確認してください。"
        ),
        "integrations.auth_query_param_required": (
            "認証クエリパラメータ名を確認してください。"
        ),
        "integrations.oauth2_token_url_required": (
            "OAuth2 トークン URL を入力してください。"
        ),
        "integrations.oauth2_token_url_invalid": (
            "OAuth2 トークン URL は HTTPS である必要があります。"
        ),
        "integrations.oauth2_client_id_required": (
            "OAuth2 Client ID を入力してください。"
        ),
        "integrations.oauth2_authorization_url_required": (
            "OAuth2 認証 URL を入力してください。"
        ),
        "integrations.oauth2_authorization_url_invalid": (
            "OAuth2 認証 URL は HTTPS である必要があります。"
        ),
        "integrations.oauth_discovery_failed": (
            "MCP サーバーの OAuth 設定を自動で見つけられませんでした。"
        ),
        "integrations.oauth_registration_failed": (
            "OAuth クライアントを自動で登録できませんでした。"
        ),
        "integrations.oauth_not_configured": (
            "OAuth2 Authorization Code の設定が完了していません。"
        ),
        "integrations.oauth_state_invalid": (
            "OAuth2 認証状態が無効または期限切れです。"
        ),
        "integrations.oauth_exchange_failed": (
            "OAuth2 トークンの交換に失敗しました。"
        ),
        "integrations.oauth_not_authorized": (
            "OAuth2 認証が必要です。統合画面で認証を開始してください。"
        ),
        "integrations.oauth_token_refresh_failed": (
            "OAuth2 トークンを更新できませんでした。再度認証してください。"
        ),
        "integrations.secret_missing": (
            "MCP 認証シークレットが保存されていません。"
            "シークレット値を再入力してください。"
        ),
        "integrations.integration_disabled": "無効化された MCP 統合です。",
        "integrations.discovery_failed": (
            "MCP サーバーからツール一覧を取得できませんでした。"
        ),
        "integrations.template_invalid": (
            "ウィジェットテンプレートの形式が正しくありません。"
        ),
        "integrations.template_too_large": (
            "ウィジェットテンプレートが許容サイズを超えました。"
        ),
        "integrations.template_required": "ウィジェットテンプレートが必要です。",
        "integrations.guideline_required": (
            "ウィジェットガイドラインが必要です。"
        ),
        "integrations.guideline_too_large": (
            "ウィジェットガイドラインが許容サイズを超えました。"
        ),
        "integrations.params_schema_invalid": (
            "ウィジェットパラメータスキーマが正しくありません。"
        ),
        "integrations.params_schema_too_large": (
            "ウィジェットパラメータスキーマが許容サイズを超えました。"
        ),
        "integrations.request_timed_out_cf": (
            "リクエストの待機時間が超過しました。"
            "バックグラウンドで処理が続いている可能性があります。"
        ),
        "integrations.request_timed_out_server": (
            "サーバーでリクエストの待機時間が超過しました。"
        ),
        "integrations.request_timed_out": (
            "ブラウザーでリクエストの待機時間が超過しました。"
        ),
        "integrations.integration_storage_unavailable": (
            "MCP 統合ストレージに接続できません。"
        ),
        "integrations.fallback": "MCP 統合リクエストを処理できません。",
        "mail.mail_policy_read_not_allowed": (
            "このアカウントは読み取りが無効なため、"
            "閲覧・検索・既読処理ができません。"
        ),
        "mail.mail_policy_write_not_allowed": (
            "このアカウントは書き込みが無効なため送信できません。"
        ),
        "mail.mail_policy_operation_not_allowed": (
            "サイドチャネル通知経路は送信のみ許可されます。"
        ),
        "mail.mail_account_mode_not_supported": (
            "アカウントモードではサポートされていない操作です。"
        ),
        "mail.mail_account_disabled": "無効化されたメールアカウントです。",
        "mail.mail_recipient_not_allowed": (
            "受信者がメールのホワイトリストにないため送信できません。"
        ),
        "mail.mail_allowlist_empty": (
            "受信者のホワイトリストが空のため送信できません。"
        ),
        "mail.not_found": "要求されたメールアカウントが見つかりません。",
        "mail.conflict": "同じ名前のメールアカウントがすでにあります。",
        "mail.storage_unavailable": "メールストレージに接続できません。",
        "mail.policy_fallback": "メールポリシー上許可されていない操作です。",
        "frames.invalid_request": "フレームリクエストの形式を確認してください。",
        "frames.invalid_frame": "フレーム画像を解析できません。",
        "frames.frame_too_large": "フレームのサイズが制限を超えました。",
        "frames.frame_dimensions_too_large": "フレームの解像度が制限を超えました。",
        "frames.unsupported_frame_type": "サポートされていないフレーム形式です。",
        "frames.frame_type_mismatch": (
            "宣言された形式と実際のフレーム内容が一致しません。"
        ),
        "frames.frame_rate_limited": "フレーム分析のリクエストが頻繁すぎます。",
        "frames.frame_out_of_order": "フレームの順序が正しくありません。",
        "frames.frame_in_progress": "前のフレームを分析しています。",
        "frames.capture_cancelled": "終了したキャプチャセッションです。",
        "frames.vision_unavailable": "Vision 分析機能を使用できません。",
        "frames.vision_busy": "Vision 分析のキューが満杯です。",
        "frames.vision_timeout": "Vision 分析がタイムアウトしました。",
        "frames.vision_rate_limited": (
            "Vision プロバイダーがリクエストを制限しました。"
        ),
        "frames.vision_auth_failed": "Vision プロバイダーの認証に失敗しました。",
        "frames.vision_failed": "Vision 分析に失敗しました。",
        "frames.client_disconnected": "クライアント接続が終了しました。",
        "frames.fallback": "フレームリクエストを処理できません。",
        "timezone.invalid_timezone": "有効な IANA タイムゾーンを入力してください。",
        "timezone.storage_unavailable": (
            "サーバータイムゾーンの保存先に接続できません。"
        ),
        "timezone.server_timezone_conflict": (
            "サーバーのタイムゾーンが変更されました。最新の値を確認してください。"
        ),
        "timezone.config_missing": "インストール設定ファイルが見つかりません。",
        "timezone.config_unreadable": "インストール設定ファイルを読み込めません。",
        "timezone.config_corrupt": (
            "インストール設定ファイルの形式が正しくありません。"
        ),
        "timezone.invalid_config": "インストール設定の値が正しくありません。",
        "timezone.unsupported_schema_version": (
            "サポートされていないインストール設定スキーマバージョンです。"
        ),
        "timezone.install_config_failed": "インストール設定を処理できません。",
        "timezone.install_config_write_failed": (
            "インストール設定ファイルを保存できません。"
            "既存のファイルは変更されていません。"
        ),
        "jobs.not_found": "要求された項目が見つかりません。",
        "jobs.conflict": "ジョブの状態が変更されたため処理できません。",
        "jobs.unavailable": "現在の状態ではジョブを処理できません。",
        "jobs.storage_unavailable": "ジョブストレージに接続できません。",
        "proactive.policy_conflict": (
            "プロアクティブ通知設定のバージョンを確認してください。"
        ),
        "proactive.unavailable": (
            "プロアクティブ通知設定の保存先に接続できません。"
        ),
        "operations.audit_unavailable": "監査記録の保存先に接続できません。",
        "briefing.title": "サーバー状態",
        "briefing.readiness_ready": "正常",
        "briefing.readiness_blocked": "ブロック",
        "briefing.readiness_stale": "応答遅延",
        "briefing.readiness_missing": "状態なし",
        "file_storage.invalid_config": (
            "ファイルストレージの設定を確認してください。"
        ),
        "file_storage.root_unwritable": (
            "ファイルストレージのパスに書き込めません。"
        ),
        "file_storage.access_denied": (
            "ファイルストレージのパスにアクセスできません。"
        ),
        "file_storage.timeout": (
            "ファイルストレージの確認がタイムアウトしました。"
        ),
        "file_storage.unreachable": "ファイルストレージに接続できません。",
        "file_storage.bucket_missing": (
            "ファイルストレージのバケットが見つかりません。"
        ),
        "file_storage.s3_access_denied": (
            "ファイルストレージにアクセスできません。"
        ),
        "integrations.mail_mcp_managed_fields_immutable": (
            "メール MCP 統合の実行設定はサーバーが管理するため変更できません。"
        ),
        "mail.mcp_runtime_error": "メール MCP を実行できません。",
        "mail.not_mail_mcp_integration": "メール MCP 統合のみ変更できます。",
        "mail.mcp_null_field": "メール MCP 設定値は null にできません。",
    },
    "zh-CN": {
        "invalid_locale": "不支持的语言。",
        "server_locale_conflict": "服务器语言已更改。请确认最新值。",
        "server_locale_conflict_detail": (
            "服务器语言已更改为 {current_locale}。请确认最新值。"
        ),
        "server_locale_unavailable": "无法连接到服务器语言存储。",
        "server_locale_yaml_missing": "找不到安装配置文件。",
        "server_locale_yaml_invalid": "安装配置文件格式不正确。",
        "server_locale_write_failed": "无法保存安装配置文件。原文件未被更改。",
        "unsupported_schema_version": "不支持的安装配置架构版本。",
        "server_locale_invalid_payload": "服务器语言设置值不正确。",
        "setup_token_invalid": "请确认 Setup Token。",
        "setup_token_expired": (
            "Setup Token 已过期。请重启服务器以获取新的 Setup Token。"
        ),
        "setup_already_configured": "服务器配置已保存。",
        "setup_in_progress": "正在保存服务器配置。",
        "invalid_server_config": "请确认服务器连接信息。",
        "install_config_invalid": "无法验证安装配置。",
        "install_config_write_failed": ("无法保存安装配置文件。现有文件未被更改。"),
        "bootstrap_token_guidance": (
            "Setup Token 已过期。请重启服务器以获取新的 Setup Token。"
        ),
        "invalid_origin": "请输入以 HTTPS 开头的正式服务器地址。",
        "invalid_timezone": "请输入有效的 IANA 时区。",
        "invalid_postgres_config": "请确认 PostgreSQL 连接信息。",
        "invalid_postgres_host": "请确认 PostgreSQL 主机。",
        "invalid_postgres_port": "请确认 PostgreSQL 端口。",
        "invalid_postgres_database": "请确认 PostgreSQL 数据库名称。",
        "invalid_postgres_username": "请确认 PostgreSQL 用户名。",
        "invalid_postgres_password": "请确认 PostgreSQL 密码。",
        "invalid_postgres_sslmode": "请确认 PostgreSQL SSL 模式。",
        "invalid_redis_config": "请确认 Redis 连接信息。",
        "invalid_redis_host": "请确认 Redis 主机。",
        "invalid_redis_port": "请确认 Redis 端口。",
        "invalid_redis_database": "请确认 Redis DB 编号。",
        "invalid_redis_username": "请确认 Redis 用户名。",
        "invalid_redis_password": "请确认 Redis 密码。",
        "invalid_redis_tls": "请确认 Redis TLS 设置。",
        "postgres_unreachable": "无法连接到 PostgreSQL。",
        "redis_unreachable": "无法连接到 Redis。",
        "setup_state_storage_unavailable": "无法连接到初始设置状态存储。",
        "provider_storage_unavailable": "无法连接到 Provider 存储。",
        "timezone_storage_unavailable": "无法连接到服务器时区存储。",
        "setup_state_write_failed": "无法保存初始设置状态。",
        "setup_already_completed": "初始设置已经完成。",
        "provider_test_required": (
            "至少一个已启用的 Provider 必须通过最近一次连接与模型测试。"
        ),
        "device_proof_required": "需要设备证明。",
        "device_proof_invalid": "无法验证设备证明。",
        "device_revoked": "设备已撤销。",
        "device_trust_expired": "设备信任已过期。",
        "step_up_required": "需要最近进行用户验证。",
        "challenge_invalid": "请求的挑战无效。",
        "session_expired": "会话已过期。",
        "session_idle_expired": "会话因闲置而过期。",
        "session_revoked": "会话已撤销。",
        "auth_unavailable": "无法使用认证存储。",
        "csrf_rejected": "CSRF 令牌无效。",
        "rate_limited": "超出请求限制。",
        "invalid_request": "请确认输入值。",
        "connection_ticket_required": "需要连接票据。",
        "connection_ticket_invalid": "连接票据无效。",
        "connection_reproof_required": "需要重新证明连接。",
        "auth_storage_unavailable": "无法使用认证存储。",
        "auth_generic_error": "无法处理请求。",
        "auth_disabled_warning": "应用认证已关闭。需要外部保护层。",
        "attachment.consent_required": "需要同意附件的分析与发送。",
        "attachment.empty_file": "无法附加空文件。",
        "attachment.too_large": "附件超出了大小限制。",
        "attachment.unsupported_type": "不支持的附件格式。",
        "attachment.type_mismatch": "文件扩展名、MIME 类型与实际内容不一致。",
        "attachment.invalid_filename": "请确认附件文件名。",
        "attachment.active_content": "无法附加包含宏、脚本或可执行内容的文件。",
        "attachment.archive_unsafe": "解压路径或符号链接不安全。",
        "attachment.archive_bomb": "解压后的大小超出了允许范围。",
        "attachment.encrypted_file": "无法分析加密的文件。",
        "attachment.parse_failed": "无法分析附件。",
        "attachment.parse_timeout": "附件分析时间超出了限制。",
        "attachment.attachment_limit": "超出了一条消息可附加的文件数量。",
        "attachment.attachment_unavailable": "附件不可用或已过期。",
        "attachment.attachment_not_found": "找不到附件。",
        "tool.immutable_deny": (
            "服务器变更、邮件删除与移动、支付、Shell 和 Docker 套接字工具"
            "按策略始终被拒绝。"
        ),
        "tool.mail_account_access_denied": (
            "此邮件账户的 R/W 设置不允许该操作。请确认账户设置。"
        ),
        "tool.mail_policy_read_not_allowed": (
            "此邮件账户已关闭读取，无法进行查看、搜索和标记已读。"
        ),
        "tool.mail_policy_write_not_allowed": (
            "此邮件账户已关闭写入，无法发送。"
        ),
        "tool.mail_account_disabled": "该邮件账户已停用。",
        "tool.mail_account_mode_not_supported": "账户模式不支持该操作。",
        "tool.mail_recipient_not_allowed": (
            "收件人不在邮件白名单中，无法发送。请确认白名单。"
        ),
        "tool.mail_allowlist_empty": (
            "收件人白名单为空，无法发送。请先设置白名单。"
        ),
        "tool.tool_disabled": "该工具已停用。请启用工具后重试。",
        "tool.tool_scope_denied": (
            "当前角色无法使用此工具。请确认服务器工具范围。"
        ),
        "tool.resource_scope_denied": (
            "请求超出了允许的资源范围。请确认目标资源范围。"
        ),
        "tool.mail_read_state_not_verified": (
            "邮件查看与标记已读仅允许通过 MCP 工具执行。"
        ),
        "tool.tool_arguments_changed": (
            "请求的参数或资源与创建调用时不同。请创建新的调用。"
        ),
        "tool.tool_call_expired": "调用已过期。请创建新的调用。",
        "tool.tool_call_already_claimed": (
            "该调用已执行或正在执行。不会重复执行。"
        ),
        "tool.idempotency_conflict": (
            "使用相同 Idempotency-Key 接收了不同的请求。请确认请求参数。"
        ),
        "tool.legacy_approval_record_obsolete": (
            "旧的等待批准调用已无法执行。请创建新的调用。"
        ),
        "tool.policy_changed": "工具策略已更改。请创建新的调用。",
        "tool.tool_definition_changed": "工具定义已更改。请创建新的调用。",
        "tool.integration_changed": "MCP 集成设置已更改。请创建新的调用。",
        "tool.integration_unavailable": (
            "无法连接到 MCP 集成存储。请稍后重试。"
        ),
        "tool.tool_unavailable": "当前无法执行该工具。请稍后重试。",
        "tool.transport_unavailable": (
            "无法使用 MCP 传输连接。请确认集成状态。"
        ),
        "tool.cwd_not_allowed": (
            "不允许使用该工作目录。请确认 MCP 工作目录设置。"
        ),
        "tool.command_not_allowed": (
            "不允许使用该 MCP 命令。请确认命令允许列表。"
        ),
        "tool.invalid_arguments": (
            "工具参数格式不正确。请确认参数架构。"
        ),
        "tool.tool_schema_invalid": (
            "MCP 工具架构不正确，无法使用。"
        ),
        "tool.tool_output_invalid": (
            "工具输出与 MCP outputSchema 不匹配，无法使用结果。"
            "不会自动重新执行。"
        ),
        "tool.tool_input_required": (
            "工具要求额外输入，因此未自动执行。"
            "请创建新的调用并提供输入。"
        ),
        "tool.unknown_tool": "未注册的工具。请确认工具 ID。",
        "tool.tool_storage_unavailable": (
            "无法连接到工具存储。请稍后重试。"
        ),
        "tool.tool_call_missing": "找不到请求的工具调用。",
        "tool.principal_changed": "认证状态已更改。请重新认证后再试。",
        "tool.policy_missing": "没有针对此工具效果的政策。",
        "tool.tool_call_state_conflict": "工具调用状态与执行完成处理冲突。",
        "tool.tool_timeout": (
            "工具执行超时。由于结果不明确，不会自动重新执行。"
        ),
        "tool.tool_adapter_failed": (
            "工具集成发生错误。由于结果不明确，不会自动重新执行。"
        ),
        "tool.permission_filter_denied": (
            "权限过滤器不允许此次用户注册的 MCP 工具调用。"
            "请确认请求内容和权限范围。"
        ),
        "tool.permission_filter_invalid": (
            "权限过滤器的判定格式不正确，因此未继续用户注册的 MCP 工具调用。"
            "请稍后重试。"
        ),
        "tool.permission_filter_unavailable": (
            "无法执行权限过滤器，因此未继续用户注册的 MCP 工具调用。"
            "请稍后重试。"
        ),
        "tool.tool_outcome_unknown": (
            "之前的工具执行结果不明确。不会自动重新执行。"
        ),
        "tool.malformed_tool_call": (
            "模型返回了格式错误或被截断的工具调用。"
        ),
        "tool.model_step_limit_exceeded": "工具调用步骤超出了允许上限。",
        "tool.tool_call_limit_exceeded": "工具调用次数超出了允许上限。",
        "tool.fallback": "请确认工具策略或执行状态。",
        "chat.conflict_state": "对话状态已更改，无法处理。",
        "chat.idempotency_conflict": "该请求 ID 已被使用。",
        "notifications.test_summary": "这是一条测试通知。",
        "notifications.not_found": "找不到请求的项目。",
        "notifications.policy_version_conflict": "请确认通知设置版本。",
        "notifications.mail_unavailable": "邮件发送通道不可用。",
        "notifications.storage_unavailable": "无法连接到通知存储。",
        "notifications.channel_version_conflict": "请确认通知渠道设置版本。",
        "notifications.channel_not_configured": "通知渠道尚未设置。",
        "notifications.target_not_allowed": "不允许的目标地址。",
        "notifications.email_subject": "[PDA] {severity} 通知",
        "memory.not_found": "找不到记忆。",
        "memory.conflict": "请确认记忆版本或状态。",
        "memory.storage_unavailable": "无法使用记忆存储。",
        "knowledge.not_found": "找不到知识项目。",
        "knowledge.conflict": "请确认知识版本或状态。",
        "knowledge.forbidden": "没有知识访问权限。",
        "knowledge.invalid_input": "请确认知识输入值。",
        "knowledge.ephemeral_disallowed": "无法保存临时对话中的知识。",
        "knowledge.index_switch_failed": "无法切换嵌入索引。",
        "knowledge.invalid_dimension": "请确认嵌入维度。",
        "knowledge.embedding_unavailable": "无法使用嵌入提供者。",
        "knowledge.service_unavailable": "无法使用知识服务。",
        "retention.version_conflict": "请确认保留设置版本。",
        "retention.storage_unavailable": "无法连接到保留设置存储。",
        "retention.external_provider_note": (
            "发送到外部 AI Provider 的请求与响应遵循 Provider 的保留与删除政策，"
            "服务器不保证立即删除 Provider 侧的副本。传输会最小化到当前对话"
            "上下文和已设置的记忆范围。"
        ),
        "retention.backup_delay_note": (
            "删除 tombstone 在备份恢复后会重新应用，但已生成的备份副本的"
            "物理删除会根据备份周期和保留期间延迟。"
        ),
        "character.conflict": "请确认构成连接、版本或正在处理的对话。",
        "character.bundle_invalid": "无法激活角色组合。",
        "character_activation.validation_unavailable": "无法预先验证角色组合。",
        "character_activation.core_version_unsupported": "不支持该角色性格核心版本。",
        "character_activation.tone_invalid": "性格语调的范围不正确。",
        "character_activation.system_prompt_too_long": "System prompt 长度超出限制。",
        "character_activation.name_invalid": "角色名称范围不正确。",
        "character_activation.live2d_path_invalid": "Live2D 路径不正确。",
        "character_activation.live2d_path_escape": "Live2D 路径超出了模型目录。",
        "character_activation.live2d_symlink": "无法使用 Live2D 符号链接。",
        "character_activation.live2d_rig_missing": "找不到 Live2D rig 文件。",
        "character_activation.live2d_rig_size_invalid": "Live2D rig 文件大小不正确。",
        "character_activation.live2d_rig_unreadable": "无法读取 Live2D rig 文件。",
        "character_activation.live2d_rig_invalid": "Live2D rig 格式不正确。",
        "character_activation.live2d_part_invalid": "Live2D part 格式不正确。",
        "character_activation.live2d_part_missing": "找不到 Live2D part 文件。",
        "character_activation.live2d_part_size_invalid": "Live2D part 文件大小不正确。",
        "character_activation.live2d_bundle_too_large": "Live2D 组合容量超出限制。",
        "character_activation.voice_provider_unset": "未设置语音 Provider。",
        "character_activation.tts_provider_unavailable": "无法使用已启用的 TTS Provider。",
        "character_activation.voice_unavailable": "Provider 无法使用所选语音。",
        "character_activation.speech_profile_missing": "找不到已保存的语音配置文件。",
        "character_activation.speech_profile_owner_mismatch": (
            "语音配置文件的所属角色不一致。"
        ),
        "character_activation.fallback_binding_invalid": "备用语音绑定不正确。",
        "character_activation.fallback_provider_unavailable": "无法使用备用语音 Provider。",
        "character_activation.fallback_voice_unavailable": (
            "无法使用备用语音绑定中的语音。"
        ),
        "personality.calibration_in_progress": "校准正在进行中。",
        "personality.calibration_failed": "校准失败，已保留原有设置。",
        "personality.conflict": "请确认性格版本或正在处理的对话。",
        "personality.storage_unavailable": "无法使用性格存储。",
        "card_fill.provider_unconfigured": (
            "没有可用作填充模型的已注册 LLM Provider。"
        ),
        "card_fill.invalid_model_output": "无法将模型响应解析为性格语调。",
        "card_fill.provider_busy": (
            "正在处理其他 LLM 请求。请稍后重试。"
        ),
        "card_fill.quota_exceeded": "已达到 LLM 使用上限，无法填充。",
        "card_fill.provider_error": "中立模型调用失败，无法填充。",
        "api.invalid_request": "请确认输入值。",
        "api.auth_required": "需要已认证的所有者会话。",
        "api.origin_denied": "无法从此页面发送请求。",
        "api.not_found": "找不到请求的项目。",
        "api.request_error": "无法处理请求。",
        "api.queue_full": "正在处理排队中的消息。",
        "api.chat_storage_unavailable": "无法连接到对话存储。",
        "api.context_capture_conflict": (
            "捕获设置已在其他地方更改。请重新确认后保存。"
        ),
        "api.context_capture_storage_unavailable": "无法使用诊断存储。",
        "emotion.storage_unavailable": "无法连接到情感存储。",
        "speech.preview_in_progress": "试听正在进行中。",
        "speech.profile_version_conflict": (
            "表达配置文件的版本已更改。请加载最新值后重试。"
        ),
        "speech.binding_provider_unavailable": (
            "找不到已设置的备用语音 Provider。"
        ),
        "speech.binding_provider_disabled": (
            "已停用的 Provider 不能用作备用语音。"
        ),
        "speech.binding_tts_unsupported": "此 Provider 不支持语音合成。",
        "speech.binding_model_mismatch": (
            "与 Provider 中设置的语音模型不一致。"
        ),
        "speech.binding_voice_unavailable": (
            "所选语音在此 Provider 中不可用。"
        ),
        "providers.not_found": "找不到已注册的 Provider。",
        "providers.duplicate_key_scope": (
            "相同的 API 密钥与端点组合不能重复注册。"
        ),
        "providers.duplicate_key": "该 Provider 标识符已注册。",
        "providers.provider_disabled": (
            "无法测试已停用的 Provider。请启用 Provider 后重新测试。"
        ),
        "providers.storage_unavailable": "无法连接到 Provider 存储。",
        "providers.endpoint_unresolved": (
            "找不到 Provider 主机。请确认端点地址。"
        ),
        "providers.endpoint_blocked": (
            "该端点地址不被安全策略允许。"
        ),
        "providers.slot_release_rejected": (
            "槽位正被活动进程占用，或请求 ID·epoch 不匹配。"
        ),
        "providers.install_apply_failed": (
            "无法应用安装用 Provider 配置。"
        ),
        "providers.decision_options_only_for_decision": (
            "decision_options 只能为 Decision Provider 设置。"
        ),
        "providers.systemone_evaluate_only": (
            "SystemOne Decision Provider 仅支持 evaluate 模式。"
        ),
        "providers.mtls_file_missing": (
            "找不到 mTLS {label} 文件：{path}"
        ),
        "providers.decision_capability_only": (
            "Decision Provider 只能使用 decision 功能。"
        ),
        "providers.decision_capability_requires_decision_adapter": (
            "decision 功能只能在 Decision Provider 类型中使用。"
        ),
        "providers.unsupported_capability": (
            "{adapter_type} Provider 不支持 {capabilities} 功能。"
        ),
        "integrations.integration_missing": "找不到请求的 MCP 集成。",
        "integrations.integration_label_conflict": "已存在同名的 MCP 集成。",
        "integrations.command_not_allowed": "不允许的 STDIO 执行命令。",
        "integrations.cwd_not_allowed": "不允许的 STDIO 工作目录。",
        "integrations.endpoint_not_allowed": "MCP endpoint 必须是 HTTPS 地址。",
        "integrations.auth_not_allowed": "只能为 MCP HTTP 集成设置认证。",
        "integrations.secret_required": "请输入认证方式所需的密钥值。",
        "integrations.auth_header_required": "请确认认证头名称。",
        "integrations.auth_query_param_required": (
            "请确认认证查询参数名称。"
        ),
        "integrations.oauth2_token_url_required": "请输入 OAuth2 令牌 URL。",
        "integrations.oauth2_token_url_invalid": (
            "OAuth2 令牌 URL 必须是 HTTPS。"
        ),
        "integrations.oauth2_client_id_required": "请输入 OAuth2 Client ID。",
        "integrations.oauth2_authorization_url_required": (
            "请输入 OAuth2 授权 URL。"
        ),
        "integrations.oauth2_authorization_url_invalid": (
            "OAuth2 授权 URL 必须是 HTTPS。"
        ),
        "integrations.oauth_discovery_failed": (
            "无法自动找到 MCP 服务器的 OAuth 设置。"
        ),
        "integrations.oauth_registration_failed": (
            "无法自动注册 OAuth 客户端。"
        ),
        "integrations.oauth_not_configured": (
            "OAuth2 Authorization Code 设置尚未完成。"
        ),
        "integrations.oauth_state_invalid": "OAuth2 认证状态无效或已过期。",
        "integrations.oauth_exchange_failed": "OAuth2 令牌交换失败。",
        "integrations.oauth_not_authorized": (
            "需要 OAuth2 认证。请在集成页面开始认证。"
        ),
        "integrations.oauth_token_refresh_failed": (
            "无法刷新 OAuth2 令牌。请重新认证。"
        ),
        "integrations.secret_missing": (
            "未保存 MCP 认证密钥。请重新输入密钥值。"
        ),
        "integrations.integration_disabled": "该 MCP 集成已停用。",
        "integrations.discovery_failed": (
            "无法从 MCP 服务器获取工具列表。"
        ),
        "integrations.template_invalid": "小组件模板格式不正确。",
        "integrations.template_too_large": "小组件模板超出允许大小。",
        "integrations.template_required": "需要小组件模板。",
        "integrations.guideline_required": "需要小组件指南。",
        "integrations.guideline_too_large": "小组件指南超出允许大小。",
        "integrations.params_schema_invalid": "小组件参数架构不正确。",
        "integrations.params_schema_too_large": "小组件参数架构超出允许大小。",
        "integrations.request_timed_out_cf": (
            "请求等待时间已超时。可能仍在后台继续处理。"
        ),
        "integrations.request_timed_out_server": (
            "服务器端请求等待时间已超时。"
        ),
        "integrations.request_timed_out": "浏览器端请求等待时间已超时。",
        "integrations.integration_storage_unavailable": (
            "无法连接到 MCP 集成存储。"
        ),
        "integrations.fallback": "无法处理 MCP 集成请求。",
        "mail.mail_policy_read_not_allowed": (
            "此账户已关闭读取，无法进行查看、搜索和标记已读。"
        ),
        "mail.mail_policy_write_not_allowed": "此账户已关闭写入，无法发送。",
        "mail.mail_policy_operation_not_allowed": (
            "侧通道通知路径仅允许发送。"
        ),
        "mail.mail_account_mode_not_supported": "账户模式不支持该操作。",
        "mail.mail_account_disabled": "该邮件账户已停用。",
        "mail.mail_recipient_not_allowed": (
            "收件人不在邮件白名单中，无法发送。"
        ),
        "mail.mail_allowlist_empty": "收件人白名单为空，无法发送。",
        "mail.not_found": "找不到请求的邮件账户。",
        "mail.conflict": "已存在同名的邮件账户。",
        "mail.storage_unavailable": "无法连接到邮件存储。",
        "mail.policy_fallback": "邮件策略不允许该操作。",
        "frames.invalid_request": "请确认帧请求格式。",
        "frames.invalid_frame": "无法解析帧图像。",
        "frames.frame_too_large": "帧大小超出限制。",
        "frames.frame_dimensions_too_large": "帧分辨率超出限制。",
        "frames.unsupported_frame_type": "不支持的帧格式。",
        "frames.frame_type_mismatch": "声明的格式与实际帧内容不一致。",
        "frames.frame_rate_limited": "帧分析请求过于频繁。",
        "frames.frame_out_of_order": "帧顺序不正确。",
        "frames.frame_in_progress": "正在分析上一帧。",
        "frames.capture_cancelled": "已结束的捕获会话。",
        "frames.vision_unavailable": "无法使用 Vision 分析功能。",
        "frames.vision_busy": "Vision 分析队列已满。",
        "frames.vision_timeout": "Vision 分析超时。",
        "frames.vision_rate_limited": "Vision 提供者限制了请求。",
        "frames.vision_auth_failed": "Vision 提供者认证失败。",
        "frames.vision_failed": "Vision 分析失败。",
        "frames.client_disconnected": "客户端连接已结束。",
        "frames.fallback": "无法处理帧请求。",
        "timezone.invalid_timezone": "请输入有效的 IANA 时区。",
        "timezone.storage_unavailable": "无法连接到服务器时区存储。",
        "timezone.server_timezone_conflict": "服务器时区已更改。请确认最新值。",
        "timezone.config_missing": "找不到安装配置文件。",
        "timezone.config_unreadable": "无法读取安装配置文件。",
        "timezone.config_corrupt": "安装配置文件格式不正确。",
        "timezone.invalid_config": "安装配置值不正确。",
        "timezone.unsupported_schema_version": "不支持的安装配置架构版本。",
        "timezone.install_config_failed": "无法处理安装配置。",
        "timezone.install_config_write_failed": (
            "无法保存安装配置文件。现有文件未被更改。"
        ),
        "jobs.not_found": "找不到请求的项目。",
        "jobs.conflict": "作业状态已更改，无法处理。",
        "jobs.unavailable": "当前状态无法处理该作业。",
        "jobs.storage_unavailable": "无法连接到作业存储。",
        "proactive.policy_conflict": "请确认主动通知设置版本。",
        "proactive.unavailable": "无法连接到主动通知设置存储。",
        "operations.audit_unavailable": "无法连接到审计记录存储。",
        "briefing.title": "服务器状态",
        "briefing.readiness_ready": "正常",
        "briefing.readiness_blocked": "已阻断",
        "briefing.readiness_stale": "响应延迟",
        "briefing.readiness_missing": "无状态",
        "file_storage.invalid_config": "请确认文件存储设置。",
        "file_storage.root_unwritable": "无法写入文件存储路径。",
        "file_storage.access_denied": "无法访问文件存储路径。",
        "file_storage.timeout": "文件存储检查超时。",
        "file_storage.unreachable": "无法连接到文件存储。",
        "file_storage.bucket_missing": "找不到文件存储桶。",
        "file_storage.s3_access_denied": "无法访问文件存储。",
        "integrations.mail_mcp_managed_fields_immutable": (
            "邮件 MCP 集成的运行设置由服务器管理，无法更改。"
        ),
        "mail.mcp_runtime_error": "无法运行邮件 MCP。",
        "mail.not_mail_mcp_integration": "只能修改邮件 MCP 集成。",
        "mail.mcp_null_field": "邮件 MCP 设置值不能为 null。",
    },
    "zh-TW": {
        "invalid_locale": "不支援的語言。",
        "server_locale_conflict": "伺服器語言已變更。請確認最新值。",
        "server_locale_conflict_detail": (
            "伺服器語言已變更為 {current_locale}。請確認最新值。"
        ),
        "server_locale_unavailable": "無法連線到伺服器語言儲存庫。",
        "server_locale_yaml_missing": "找不到安裝設定檔。",
        "server_locale_yaml_invalid": "安裝設定檔格式不正確。",
        "server_locale_write_failed": "無法儲存安裝設定檔。原檔案未被變更。",
        "unsupported_schema_version": "不支援的安裝設定結構版本。",
        "server_locale_invalid_payload": "伺服器語言設定值不正確。",
        "setup_token_invalid": "請確認 Setup Token。",
        "setup_token_expired": (
            "Setup Token 已過期。請重新啟動伺服器以取得新的 Setup Token。"
        ),
        "setup_already_configured": "伺服器設定已儲存。",
        "setup_in_progress": "正在儲存伺服器設定。",
        "invalid_server_config": "請確認伺服器連線資訊。",
        "install_config_invalid": "無法驗證安裝設定。",
        "install_config_write_failed": ("無法儲存安裝設定檔。現有檔案未被變更。"),
        "bootstrap_token_guidance": (
            "Setup Token 已過期。請重新啟動伺服器以取得新的 Setup Token。"
        ),
        "invalid_origin": "請輸入以 HTTPS 開頭的正式伺服器位址。",
        "invalid_timezone": "請輸入有效的 IANA 時區。",
        "invalid_postgres_config": "請確認 PostgreSQL 連線資訊。",
        "invalid_postgres_host": "請確認 PostgreSQL 主機。",
        "invalid_postgres_port": "請確認 PostgreSQL 連接埠。",
        "invalid_postgres_database": "請確認 PostgreSQL 資料庫名稱。",
        "invalid_postgres_username": "請確認 PostgreSQL 使用者名稱。",
        "invalid_postgres_password": "請確認 PostgreSQL 密碼。",
        "invalid_postgres_sslmode": "請確認 PostgreSQL SSL 模式。",
        "invalid_redis_config": "請確認 Redis 連線資訊。",
        "invalid_redis_host": "請確認 Redis 主機。",
        "invalid_redis_port": "請確認 Redis 連接埠。",
        "invalid_redis_database": "請確認 Redis DB 編號。",
        "invalid_redis_username": "請確認 Redis 使用者名稱。",
        "invalid_redis_password": "請確認 Redis 密碼。",
        "invalid_redis_tls": "請確認 Redis TLS 設定。",
        "postgres_unreachable": "無法連線到 PostgreSQL。",
        "redis_unreachable": "無法連線到 Redis。",
        "setup_state_storage_unavailable": "無法連線到初始設定狀態儲存庫。",
        "provider_storage_unavailable": "無法連線到 Provider 儲存庫。",
        "timezone_storage_unavailable": "無法連線到伺服器時區儲存庫。",
        "setup_state_write_failed": "無法儲存初始設定狀態。",
        "setup_already_completed": "初始設定已經完成。",
        "provider_test_required": (
            "至少一個已啟用的 Provider 必須通過最近一次連線與模型測試。"
        ),
        "device_proof_required": "需要裝置證明。",
        "device_proof_invalid": "無法驗證裝置證明。",
        "device_revoked": "裝置已撤銷。",
        "device_trust_expired": "裝置信任已過期。",
        "step_up_required": "需要最近進行使用者驗證。",
        "challenge_invalid": "請求的挑戰無效。",
        "session_expired": "工作階段已過期。",
        "session_idle_expired": "工作階段因閒置而過期。",
        "session_revoked": "工作階段已撤銷。",
        "auth_unavailable": "無法使用驗證儲存庫。",
        "csrf_rejected": "CSRF 權杖無效。",
        "rate_limited": "超出請求限制。",
        "invalid_request": "請確認輸入值。",
        "connection_ticket_required": "需要連線票據。",
        "connection_ticket_invalid": "連線票據無效。",
        "connection_reproof_required": "需要重新證明連線。",
        "auth_storage_unavailable": "無法使用驗證儲存庫。",
        "auth_generic_error": "無法處理請求。",
        "auth_disabled_warning": "應用程式驗證已關閉。需要外部保護層。",
        "attachment.consent_required": "需要同意附件的分析與傳送。",
        "attachment.empty_file": "無法附加空檔案。",
        "attachment.too_large": "附件超出了大小限制。",
        "attachment.unsupported_type": "不支援的附件格式。",
        "attachment.type_mismatch": "檔案副檔名、MIME 類型與實際內容不一致。",
        "attachment.invalid_filename": "請確認附件檔名。",
        "attachment.active_content": "無法附加包含巨集、指令碼或可執行內容的檔案。",
        "attachment.archive_unsafe": "解壓縮路徑或符號連結不安全。",
        "attachment.archive_bomb": "解壓縮後的大小超出了允許範圍。",
        "attachment.encrypted_file": "無法分析加密的檔案。",
        "attachment.parse_failed": "無法分析附件。",
        "attachment.parse_timeout": "附件分析時間超出了限制。",
        "attachment.attachment_limit": "超出了一則訊息可附加的檔案數量。",
        "attachment.attachment_unavailable": "附件無法使用或已過期。",
        "attachment.attachment_not_found": "找不到附件。",
        "tool.immutable_deny": (
            "伺服器變更、郵件刪除與移動、付款、Shell 與 Docker 通訊端工具"
            "依政策一律被拒絕。"
        ),
        "tool.mail_account_access_denied": (
            "此郵件帳戶的 R/W 設定不允許該操作。請確認帳戶設定。"
        ),
        "tool.mail_policy_read_not_allowed": (
            "此郵件帳戶已關閉讀取，無法進行檢視、搜尋與標記已讀。"
        ),
        "tool.mail_policy_write_not_allowed": (
            "此郵件帳戶已關閉寫入，無法傳送。"
        ),
        "tool.mail_account_disabled": "該郵件帳戶已停用。",
        "tool.mail_account_mode_not_supported": "帳戶模式不支援該操作。",
        "tool.mail_recipient_not_allowed": (
            "收件人不在郵件白名單中，無法傳送。請確認白名單。"
        ),
        "tool.mail_allowlist_empty": (
            "收件人白名單為空，無法傳送。請先設定白名單。"
        ),
        "tool.tool_disabled": "該工具已停用。請啟用工具後重試。",
        "tool.tool_scope_denied": (
            "目前角色無法使用此工具。請確認伺服器工具範圍。"
        ),
        "tool.resource_scope_denied": (
            "請求超出了允許的資源範圍。請確認目標資源範圍。"
        ),
        "tool.mail_read_state_not_verified": (
            "郵件檢視與標記已讀僅允許透過 MCP 工具執行。"
        ),
        "tool.tool_arguments_changed": (
            "請求的參數或資源與建立呼叫時不同。請建立新的呼叫。"
        ),
        "tool.tool_call_expired": "呼叫已過期。請建立新的呼叫。",
        "tool.tool_call_already_claimed": (
            "該呼叫已執行或正在執行。不會重複執行。"
        ),
        "tool.idempotency_conflict": (
            "使用相同 Idempotency-Key 接收了不同的請求。請確認請求參數。"
        ),
        "tool.legacy_approval_record_obsolete": (
            "舊的等待核准呼叫已無法執行。請建立新的呼叫。"
        ),
        "tool.policy_changed": "工具政策已變更。請建立新的呼叫。",
        "tool.tool_definition_changed": "工具定義已變更。請建立新的呼叫。",
        "tool.integration_changed": "MCP 整合設定已變更。請建立新的呼叫。",
        "tool.integration_unavailable": (
            "無法連線到 MCP 整合儲存庫。請稍後重試。"
        ),
        "tool.tool_unavailable": "目前無法執行該工具。請稍後重試。",
        "tool.transport_unavailable": (
            "無法使用 MCP 傳輸連線。請確認整合狀態。"
        ),
        "tool.cwd_not_allowed": (
            "不允許使用該工作目錄。請確認 MCP 工作目錄設定。"
        ),
        "tool.command_not_allowed": (
            "不允許使用該 MCP 命令。請確認命令允許清單。"
        ),
        "tool.invalid_arguments": (
            "工具參數格式不正確。請確認參數結構。"
        ),
        "tool.tool_schema_invalid": (
            "MCP 工具結構不正確，無法使用。"
        ),
        "tool.tool_output_invalid": (
            "工具輸出與 MCP outputSchema 不符，無法使用結果。"
            "不會自動重新執行。"
        ),
        "tool.tool_input_required": (
            "工具要求額外輸入，因此未自動執行。"
            "請建立新的呼叫並提供輸入。"
        ),
        "tool.unknown_tool": "未註冊的工具。請確認工具 ID。",
        "tool.tool_storage_unavailable": (
            "無法連線到工具儲存庫。請稍後重試。"
        ),
        "tool.tool_call_missing": "找不到請求的工具呼叫。",
        "tool.principal_changed": "驗證狀態已變更。請重新驗證後再試。",
        "tool.policy_missing": "沒有針對此工具效果的政策。",
        "tool.tool_call_state_conflict": "工具呼叫狀態與執行完成處理衝突。",
        "tool.tool_timeout": (
            "工具執行逾時。由於結果不明確，不會自動重新執行。"
        ),
        "tool.tool_adapter_failed": (
            "工具整合發生錯誤。由於結果不明確，不會自動重新執行。"
        ),
        "tool.permission_filter_denied": (
            "權限篩選器不允許此次使用者註冊的 MCP 工具呼叫。"
            "請確認請求內容與權限範圍。"
        ),
        "tool.permission_filter_invalid": (
            "權限篩選器的判定格式不正確，因此未繼續使用者註冊的 MCP 工具呼叫。"
            "請稍後重試。"
        ),
        "tool.permission_filter_unavailable": (
            "無法執行權限篩選器，因此未繼續使用者註冊的 MCP 工具呼叫。"
            "請稍後重試。"
        ),
        "tool.tool_outcome_unknown": (
            "之前的工具執行結果不明確。不會自動重新執行。"
        ),
        "tool.malformed_tool_call": (
            "模型傳回了格式錯誤或被截斷的工具呼叫。"
        ),
        "tool.model_step_limit_exceeded": "工具呼叫步驟超出了允許上限。",
        "tool.tool_call_limit_exceeded": "工具呼叫次數超出了允許上限。",
        "tool.fallback": "請確認工具政策或執行狀態。",
        "chat.conflict_state": "對話狀態已變更，無法處理。",
        "chat.idempotency_conflict": "該請求 ID 已被使用。",
        "notifications.test_summary": "這是一則測試通知。",
        "notifications.not_found": "找不到請求的項目。",
        "notifications.policy_version_conflict": "請確認通知設定版本。",
        "notifications.mail_unavailable": "無法使用郵件傳送路徑。",
        "notifications.storage_unavailable": "無法連線到通知儲存庫。",
        "notifications.channel_version_conflict": "請確認通知頻道設定版本。",
        "notifications.channel_not_configured": "通知頻道尚未設定。",
        "notifications.target_not_allowed": "不允許的目標位址。",
        "notifications.email_subject": "[PDA] {severity} 通知",
        "memory.not_found": "找不到記憶。",
        "memory.conflict": "請確認記憶版本或狀態。",
        "memory.storage_unavailable": "無法使用記憶儲存庫。",
        "knowledge.not_found": "找不到知識項目。",
        "knowledge.conflict": "請確認知識版本或狀態。",
        "knowledge.forbidden": "沒有知識存取權限。",
        "knowledge.invalid_input": "請確認知識輸入值。",
        "knowledge.ephemeral_disallowed": "無法儲存臨時對話中的知識。",
        "knowledge.index_switch_failed": "無法切換嵌入索引。",
        "knowledge.invalid_dimension": "請確認嵌入維度。",
        "knowledge.embedding_unavailable": "無法使用嵌入提供者。",
        "knowledge.service_unavailable": "無法使用知識服務。",
        "retention.version_conflict": "請確認保留設定版本。",
        "retention.storage_unavailable": "無法連線到保留設定儲存庫。",
        "retention.external_provider_note": (
            "傳送到外部 AI Provider 的請求與回應遵循 Provider 的保留與刪除政策，"
            "伺服器不保證立即刪除 Provider 側的副本。傳送會最小化到目前對話"
            "上下文與已設定的記憶範圍。"
        ),
        "retention.backup_delay_note": (
            "刪除 tombstone 在備份還原後會重新套用，但已建立的備份副本的"
            "實體刪除會依備份週期與保留期間延遲。"
        ),
        "character.conflict": "請確認構成連線、版本或正在處理的對話。",
        "character.bundle_invalid": "無法啟用角色組合。",
        "character_activation.validation_unavailable": "無法預先驗證角色組合。",
        "character_activation.core_version_unsupported": "不支援該角色性格核心版本。",
        "character_activation.tone_invalid": "性格語氣的範圍不正確。",
        "character_activation.system_prompt_too_long": "System prompt 長度超出限制。",
        "character_activation.name_invalid": "角色名稱範圍不正確。",
        "character_activation.live2d_path_invalid": "Live2D 路徑不正確。",
        "character_activation.live2d_path_escape": "Live2D 路徑超出模型目錄。",
        "character_activation.live2d_symlink": "無法使用 Live2D 符號連結。",
        "character_activation.live2d_rig_missing": "找不到 Live2D rig 檔案。",
        "character_activation.live2d_rig_size_invalid": "Live2D rig 檔案大小不正確。",
        "character_activation.live2d_rig_unreadable": "無法讀取 Live2D rig 檔案。",
        "character_activation.live2d_rig_invalid": "Live2D rig 格式不正確。",
        "character_activation.live2d_part_invalid": "Live2D part 格式不正確。",
        "character_activation.live2d_part_missing": "找不到 Live2D part 檔案。",
        "character_activation.live2d_part_size_invalid": "Live2D part 檔案大小不正確。",
        "character_activation.live2d_bundle_too_large": "Live2D 組合容量超出限制。",
        "character_activation.voice_provider_unset": "未設定語音 Provider。",
        "character_activation.tts_provider_unavailable": "無法使用已啟用的 TTS Provider。",
        "character_activation.voice_unavailable": "Provider 無法使用所選語音。",
        "character_activation.speech_profile_missing": "找不到已儲存的語音設定檔。",
        "character_activation.speech_profile_owner_mismatch": (
            "語音設定檔的所屬角色不一致。"
        ),
        "character_activation.fallback_binding_invalid": "備用語音綁定不正確。",
        "character_activation.fallback_provider_unavailable": "無法使用備用語音 Provider。",
        "character_activation.fallback_voice_unavailable": (
            "無法使用備用語音綁定中的語音。"
        ),
        "personality.calibration_in_progress": "校正正在進行中。",
        "personality.calibration_failed": "校正失敗，已保留原有設定。",
        "personality.conflict": "請確認性格版本或正在處理的對話。",
        "personality.storage_unavailable": "無法使用性格儲存庫。",
        "card_fill.provider_unconfigured": (
            "沒有可用作填入模型的已註冊 LLM Provider。"
        ),
        "card_fill.invalid_model_output": "無法將模型回應解析為性格語氣。",
        "card_fill.provider_busy": (
            "正在處理其他 LLM 請求。請稍後重試。"
        ),
        "card_fill.quota_exceeded": "已達到 LLM 使用上限，無法填入。",
        "card_fill.provider_error": "中立模型呼叫失敗，無法填入。",
        "api.invalid_request": "請確認輸入值。",
        "api.auth_required": "需要已驗證的所有者工作階段。",
        "api.origin_denied": "無法從此頁面傳送請求。",
        "api.not_found": "找不到請求的項目。",
        "api.request_error": "無法處理請求。",
        "api.queue_full": "正在處理佇列中的訊息。",
        "api.chat_storage_unavailable": "無法連線到對話儲存庫。",
        "api.context_capture_conflict": (
            "擷取設定已在其他地方變更。請重新確認後儲存。"
        ),
        "api.context_capture_storage_unavailable": "無法使用診斷儲存庫。",
        "emotion.storage_unavailable": "無法連線到情感儲存庫。",
        "speech.preview_in_progress": "試聽正在進行中。",
        "speech.profile_version_conflict": (
            "表達設定檔的版本已變更。請載入最新值後重試。"
        ),
        "speech.binding_provider_unavailable": (
            "找不到已設定的備用語音 Provider。"
        ),
        "speech.binding_provider_disabled": (
            "已停用的 Provider 不能用作備用語音。"
        ),
        "speech.binding_tts_unsupported": "此 Provider 不支援語音合成。",
        "speech.binding_model_mismatch": (
            "與 Provider 中設定的語音模型不一致。"
        ),
        "speech.binding_voice_unavailable": (
            "所選語音在此 Provider 中無法使用。"
        ),
        "providers.not_found": "找不到已註冊的 Provider。",
        "providers.duplicate_key_scope": (
            "相同的 API 金鑰與端點組合不能重複註冊。"
        ),
        "providers.duplicate_key": "該 Provider 識別碼已註冊。",
        "providers.provider_disabled": (
            "無法測試已停用的 Provider。請啟用 Provider 後重新測試。"
        ),
        "providers.storage_unavailable": "無法連線到 Provider 儲存庫。",
        "providers.endpoint_unresolved": (
            "找不到 Provider 主機。請確認端點位址。"
        ),
        "providers.endpoint_blocked": (
            "該端點位址不被安全政策允許。"
        ),
        "providers.slot_release_rejected": (
            "槽位正被作用中程序占用，或請求 ID·epoch 不相符。"
        ),
        "providers.install_apply_failed": (
            "無法套用安裝用 Provider 設定。"
        ),
        "providers.decision_options_only_for_decision": (
            "decision_options 只能為 Decision Provider 設定。"
        ),
        "providers.systemone_evaluate_only": (
            "SystemOne Decision Provider 僅支援 evaluate 模式。"
        ),
        "providers.mtls_file_missing": (
            "找不到 mTLS {label} 檔案：{path}"
        ),
        "providers.decision_capability_only": (
            "Decision Provider 只能使用 decision 功能。"
        ),
        "providers.decision_capability_requires_decision_adapter": (
            "decision 功能只能在 Decision Provider 類型中使用。"
        ),
        "providers.unsupported_capability": (
            "{adapter_type} Provider 不支援 {capabilities} 功能。"
        ),
        "integrations.integration_missing": "找不到請求的 MCP 整合。",
        "integrations.integration_label_conflict": "已存在同名的 MCP 整合。",
        "integrations.command_not_allowed": "不允許的 STDIO 執行命令。",
        "integrations.cwd_not_allowed": "不允許的 STDIO 工作目錄。",
        "integrations.endpoint_not_allowed": "MCP endpoint 必須是 HTTPS 位址。",
        "integrations.auth_not_allowed": "只能為 MCP HTTP 整合設定驗證。",
        "integrations.secret_required": "請輸入驗證方式所需的秘密值。",
        "integrations.auth_header_required": "請確認驗證標頭名稱。",
        "integrations.auth_query_param_required": (
            "請確認驗證查詢參數名稱。"
        ),
        "integrations.oauth2_token_url_required": "請輸入 OAuth2 權杖 URL。",
        "integrations.oauth2_token_url_invalid": (
            "OAuth2 權杖 URL 必須是 HTTPS。"
        ),
        "integrations.oauth2_client_id_required": "請輸入 OAuth2 Client ID。",
        "integrations.oauth2_authorization_url_required": (
            "請輸入 OAuth2 授權 URL。"
        ),
        "integrations.oauth2_authorization_url_invalid": (
            "OAuth2 授權 URL 必須是 HTTPS。"
        ),
        "integrations.oauth_discovery_failed": (
            "無法自動找到 MCP 伺服器的 OAuth 設定。"
        ),
        "integrations.oauth_registration_failed": (
            "無法自動註冊 OAuth 用戶端。"
        ),
        "integrations.oauth_not_configured": (
            "OAuth2 Authorization Code 設定尚未完成。"
        ),
        "integrations.oauth_state_invalid": "OAuth2 驗證狀態無效或已過期。",
        "integrations.oauth_exchange_failed": "OAuth2 權杖交換失敗。",
        "integrations.oauth_not_authorized": (
            "需要 OAuth2 驗證。請在整合頁面開始驗證。"
        ),
        "integrations.oauth_token_refresh_failed": (
            "無法更新 OAuth2 權杖。請重新驗證。"
        ),
        "integrations.secret_missing": (
            "未儲存 MCP 驗證密鑰。請重新輸入秘密值。"
        ),
        "integrations.integration_disabled": "已停用的 MCP 整合。",
        "integrations.discovery_failed": (
            "無法從 MCP 伺服器取得工具清單。"
        ),
        "integrations.template_invalid": "小工具範本格式不正確。",
        "integrations.template_too_large": "小工具範本超出允許大小。",
        "integrations.template_required": "需要小工具範本。",
        "integrations.guideline_required": "需要小工具指引。",
        "integrations.guideline_too_large": "小工具指引超出允許大小。",
        "integrations.params_schema_invalid": "小工具參數結構不正確。",
        "integrations.params_schema_too_large": "小工具參數結構超出允許大小。",
        "integrations.request_timed_out_cf": (
            "請求等待時間已逾時。可能仍在背景繼續處理。"
        ),
        "integrations.request_timed_out_server": (
            "伺服器端請求等待時間已逾時。"
        ),
        "integrations.request_timed_out": "瀏覽器端請求等待時間已逾時。",
        "integrations.integration_storage_unavailable": (
            "無法連線到 MCP 整合儲存庫。"
        ),
        "integrations.fallback": "無法處理 MCP 整合請求。",
        "mail.mail_policy_read_not_allowed": (
            "此帳戶已關閉讀取，無法進行檢視、搜尋與標記已讀。"
        ),
        "mail.mail_policy_write_not_allowed": "此帳戶已關閉寫入，無法傳送。",
        "mail.mail_policy_operation_not_allowed": (
            "側通道通知路徑僅允許傳送。"
        ),
        "mail.mail_account_mode_not_supported": "帳戶模式不支援該操作。",
        "mail.mail_account_disabled": "該郵件帳戶已停用。",
        "mail.mail_recipient_not_allowed": (
            "收件人不在郵件白名單中，無法傳送。"
        ),
        "mail.mail_allowlist_empty": "收件者白名單為空，無法傳送。",
        "mail.not_found": "找不到請求的郵件帳戶。",
        "mail.conflict": "已存在同名的郵件帳戶。",
        "mail.storage_unavailable": "無法連線到郵件儲存庫。",
        "mail.policy_fallback": "郵件政策不允許該操作。",
        "frames.invalid_request": "請確認影格請求格式。",
        "frames.invalid_frame": "無法解析影格影像。",
        "frames.frame_too_large": "影格大小超出限制。",
        "frames.frame_dimensions_too_large": "影格解析度超出限制。",
        "frames.unsupported_frame_type": "不支援的影格格式。",
        "frames.frame_type_mismatch": "宣告的格式與實際影格內容不一致。",
        "frames.frame_rate_limited": "影格分析請求過於頻繁。",
        "frames.frame_out_of_order": "影格順序不正確。",
        "frames.frame_in_progress": "正在分析上一個影格。",
        "frames.capture_cancelled": "已結束的擷取工作階段。",
        "frames.vision_unavailable": "無法使用 Vision 分析功能。",
        "frames.vision_busy": "Vision 分析佇列已滿。",
        "frames.vision_timeout": "Vision 分析逾時。",
        "frames.vision_rate_limited": "Vision 提供者限制了請求。",
        "frames.vision_auth_failed": "Vision 提供者驗證失敗。",
        "frames.vision_failed": "Vision 分析失敗。",
        "frames.client_disconnected": "用戶端連線已結束。",
        "frames.fallback": "無法處理影格請求。",
        "timezone.invalid_timezone": "請輸入有效的 IANA 時區。",
        "timezone.storage_unavailable": "無法連線到伺服器時區儲存庫。",
        "timezone.server_timezone_conflict": "伺服器時區已變更。請確認最新值。",
        "timezone.config_missing": "找不到安裝設定檔。",
        "timezone.config_unreadable": "無法讀取安裝設定檔。",
        "timezone.config_corrupt": "安裝設定檔格式不正確。",
        "timezone.invalid_config": "安裝設定值不正確。",
        "timezone.unsupported_schema_version": "不支援的安裝設定結構版本。",
        "timezone.install_config_failed": "無法處理安裝設定。",
        "timezone.install_config_write_failed": (
            "無法儲存安裝設定檔。現有檔案未被變更。"
        ),
        "jobs.not_found": "找不到請求的項目。",
        "jobs.conflict": "作業狀態已變更，無法處理。",
        "jobs.unavailable": "目前狀態無法處理該作業。",
        "jobs.storage_unavailable": "無法連線到作業儲存庫。",
        "proactive.policy_conflict": "請確認主動通知設定版本。",
        "proactive.unavailable": "無法連線到主動通知設定儲存庫。",
        "operations.audit_unavailable": "無法連線到稽核記錄儲存庫。",
        "briefing.title": "伺服器狀態",
        "briefing.readiness_ready": "正常",
        "briefing.readiness_blocked": "已阻斷",
        "briefing.readiness_stale": "回應延遲",
        "briefing.readiness_missing": "無狀態",
        "file_storage.invalid_config": "請確認檔案儲存設定。",
        "file_storage.root_unwritable": "無法寫入檔案儲存路徑。",
        "file_storage.access_denied": "無法存取檔案儲存路徑。",
        "file_storage.timeout": "檔案儲存檢查逾時。",
        "file_storage.unreachable": "無法連線到檔案儲存。",
        "file_storage.bucket_missing": "找不到檔案儲存桶。",
        "file_storage.s3_access_denied": "無法存取檔案儲存。",
        "integrations.mail_mcp_managed_fields_immutable": (
            "郵件 MCP 整合的執行設定由伺服器管理，無法變更。"
        ),
        "mail.mcp_runtime_error": "無法執行郵件 MCP。",
        "mail.not_mail_mcp_integration": "只能修改郵件 MCP 整合。",
        "mail.mcp_null_field": "郵件 MCP 設定值不能為 null。",
    },
    "en": {
        "invalid_locale": "Unsupported language.",
        "server_locale_conflict": (
            "The server language has changed. Please check the latest value."
        ),
        "server_locale_conflict_detail": (
            "The server language changed to {current_locale}. "
            "Please check the latest value."
        ),
        "server_locale_unavailable": "Cannot connect to the server language store.",
        "server_locale_yaml_missing": "The install configuration file was not found.",
        "server_locale_yaml_invalid": (
            "The install configuration file format is invalid."
        ),
        "server_locale_write_failed": (
            "Cannot save the install configuration file. "
            "The existing file was not changed."
        ),
        "unsupported_schema_version": (
            "Unsupported install configuration schema version."
        ),
        "server_locale_invalid_payload": "The server language setting is invalid.",
        "setup_token_invalid": "Please check the Setup Token.",
        "setup_token_expired": (
            "The Setup Token has expired. "
            "Restart the server to issue a new Setup Token."
        ),
        "setup_already_configured": "Server settings are already saved.",
        "setup_in_progress": "Saving server settings.",
        "invalid_server_config": "Please check the server connection details.",
        "install_config_invalid": "Could not validate the install configuration.",
        "install_config_write_failed": (
            "Cannot save the install configuration file. "
            "The existing file was not changed."
        ),
        "bootstrap_token_guidance": (
            "The Setup Token has expired. "
            "Restart the server to issue a new Setup Token."
        ),
        "invalid_origin": "Enter a canonical server address starting with HTTPS.",
        "invalid_timezone": "Enter a valid IANA timezone.",
        "invalid_postgres_config": "Check the PostgreSQL connection details.",
        "invalid_postgres_host": "Check the PostgreSQL host.",
        "invalid_postgres_port": "Check the PostgreSQL port.",
        "invalid_postgres_database": "Check the PostgreSQL database name.",
        "invalid_postgres_username": "Check the PostgreSQL username.",
        "invalid_postgres_password": "Check the PostgreSQL password.",
        "invalid_postgres_sslmode": "Check the PostgreSQL SSL mode.",
        "invalid_redis_config": "Check the Redis connection details.",
        "invalid_redis_host": "Check the Redis host.",
        "invalid_redis_port": "Check the Redis port.",
        "invalid_redis_database": "Check the Redis DB number.",
        "invalid_redis_username": "Check the Redis username.",
        "invalid_redis_password": "Check the Redis password.",
        "invalid_redis_tls": "Check the Redis TLS setting.",
        "postgres_unreachable": "Cannot connect to PostgreSQL.",
        "redis_unreachable": "Cannot connect to Redis.",
        "setup_state_storage_unavailable": (
            "Cannot connect to the initial setup state store."
        ),
        "provider_storage_unavailable": "Cannot connect to the Provider store.",
        "timezone_storage_unavailable": (
            "Cannot connect to the server timezone store."
        ),
        "setup_state_write_failed": "Cannot save the initial setup state.",
        "setup_already_completed": "Initial setup is already complete.",
        "provider_test_required": (
            "At least one enabled Provider must pass the latest connection "
            "and model test."
        ),
        "device_proof_required": "Device proof is required.",
        "device_proof_invalid": "Cannot verify the device proof.",
        "device_revoked": "This device has been revoked.",
        "device_trust_expired": "Device trust has expired.",
        "step_up_required": "Recent user verification is required.",
        "challenge_invalid": "The request challenge is invalid.",
        "session_expired": "The session has expired.",
        "session_idle_expired": "The session expired due to inactivity.",
        "session_revoked": "The session has been revoked.",
        "auth_unavailable": "The authentication store is unavailable.",
        "csrf_rejected": "The CSRF token is invalid.",
        "rate_limited": "Request limit exceeded.",
        "invalid_request": "Check the input values.",
        "connection_ticket_required": "A connection ticket is required.",
        "connection_ticket_invalid": "The connection ticket is invalid.",
        "connection_reproof_required": "Connection reproof is required.",
        "auth_storage_unavailable": "The authentication store is unavailable.",
        "auth_generic_error": "Cannot process the request.",
        "auth_disabled_warning": (
            "Application authentication is disabled. "
            "An external protection layer is required."
        ),
        "attachment.consent_required": (
            "Consent is required to analyze and send attachments."
        ),
        "attachment.empty_file": "Empty files cannot be attached.",
        "attachment.too_large": "The attachment exceeds the size limit.",
        "attachment.unsupported_type": "This attachment format is not supported.",
        "attachment.type_mismatch": (
            "The file extension, MIME type and actual content do not match."
        ),
        "attachment.invalid_filename": "Check the attachment filename.",
        "attachment.active_content": (
            "Files containing macros, scripts or executable content "
            "cannot be attached."
        ),
        "attachment.archive_unsafe": (
            "The extraction path or symbolic link is not safe."
        ),
        "attachment.archive_bomb": (
            "The extracted size exceeds the allowed limit."
        ),
        "attachment.encrypted_file": "Encrypted files cannot be analyzed.",
        "attachment.parse_failed": "Could not analyze the attachment.",
        "attachment.parse_timeout": (
            "Attachment analysis exceeded the time limit."
        ),
        "attachment.attachment_limit": (
            "The number of files allowed per message was exceeded."
        ),
        "attachment.attachment_unavailable": (
            "The attachment is unavailable or expired."
        ),
        "attachment.attachment_not_found": "The attachment was not found.",
        "tool.immutable_deny": (
            "Server changes, email delete/move, payments, shell and Docker "
            "socket tools are always denied by policy."
        ),
        "tool.mail_account_access_denied": (
            "This operation is not allowed by the mail account's R/W settings. "
            "Check the account settings."
        ),
        "tool.mail_policy_read_not_allowed": (
            "Reading is disabled for this mail account, so viewing, searching "
            "and marking read are unavailable."
        ),
        "tool.mail_policy_write_not_allowed": (
            "Writing is disabled for this mail account, so messages cannot be sent."
        ),
        "tool.mail_account_disabled": "This mail account is disabled.",
        "tool.mail_account_mode_not_supported": (
            "This operation is not supported in account mode."
        ),
        "tool.mail_recipient_not_allowed": (
            "The recipient is not in the mail allowlist, so the message cannot "
            "be sent. Check the allowlist."
        ),
        "tool.mail_allowlist_empty": (
            "The recipient allowlist is empty, so the message cannot be sent. "
            "Set the allowlist first."
        ),
        "tool.tool_disabled": (
            "This tool is disabled. Enable the tool and try again."
        ),
        "tool.tool_scope_denied": (
            "This tool is not available for the current role. "
            "Check the server tool scope."
        ),
        "tool.resource_scope_denied": (
            "The request is outside the allowed resource scope. "
            "Check the target resource scope."
        ),
        "tool.mail_read_state_not_verified": (
            "Email viewing and mark-read are allowed only through MCP tools."
        ),
        "tool.tool_arguments_changed": (
            "The requested arguments or resource differ from when the call "
            "was created. Create a new call."
        ),
        "tool.tool_call_expired": (
            "The call has expired. Create a new call."
        ),
        "tool.tool_call_already_claimed": (
            "This call was already executed or is running. "
            "It will not be executed again."
        ),
        "tool.idempotency_conflict": (
            "A different request was received with the same Idempotency-Key. "
            "Check the request arguments."
        ),
        "tool.legacy_approval_record_obsolete": (
            "Legacy approval-waiting calls can no longer be executed. "
            "Create a new call."
        ),
        "tool.policy_changed": (
            "The tool policy changed. Create a new call."
        ),
        "tool.tool_definition_changed": (
            "The tool definition changed. Create a new call."
        ),
        "tool.integration_changed": (
            "The MCP integration settings changed. Create a new call."
        ),
        "tool.integration_unavailable": (
            "Cannot connect to the MCP integration store. Try again later."
        ),
        "tool.tool_unavailable": (
            "The tool cannot be executed right now. Try again later."
        ),
        "tool.transport_unavailable": (
            "The MCP transport connection is unavailable. "
            "Check the integration status."
        ),
        "tool.cwd_not_allowed": (
            "This working directory is not allowed. "
            "Check the MCP working directory setting."
        ),
        "tool.command_not_allowed": (
            "This MCP command is not allowed. Check the command allowlist."
        ),
        "tool.invalid_arguments": (
            "The tool argument format is invalid. Check the argument schema."
        ),
        "tool.tool_schema_invalid": (
            "The MCP tool schema is invalid, so the tool cannot be used."
        ),
        "tool.tool_output_invalid": (
            "The tool output does not match the MCP outputSchema, so the result "
            "cannot be used. It will not be re-executed automatically."
        ),
        "tool.tool_input_required": (
            "The tool requested additional input, so it was not executed "
            "automatically. Create a new call and provide the input."
        ),
        "tool.unknown_tool": "The tool is not registered. Check the tool ID.",
        "tool.tool_storage_unavailable": (
            "Cannot connect to the tool store. Try again later."
        ),
        "tool.tool_call_missing": "The requested tool call was not found.",
        "tool.principal_changed": (
            "The authentication state changed. Authenticate again and retry."
        ),
        "tool.policy_missing": "No policy exists for this tool effect.",
        "tool.tool_call_state_conflict": (
            "The tool call state conflicts with execution completion."
        ),
        "tool.tool_timeout": (
            "Tool execution timed out. Because the outcome is unknown, "
            "it will not be re-executed automatically."
        ),
        "tool.tool_adapter_failed": (
            "An error occurred in the tool integration. Because the outcome "
            "is unknown, it will not be re-executed automatically."
        ),
        "tool.permission_filter_denied": (
            "The permission filter did not allow this user-registered MCP tool "
            "call. Check the request content and permission scope."
        ),
        "tool.permission_filter_invalid": (
            "The permission filter verdict format was invalid, so the "
            "user-registered MCP tool call was not continued. Try again later."
        ),
        "tool.permission_filter_unavailable": (
            "The permission filter could not run, so the user-registered MCP "
            "tool call was not continued. Try again later."
        ),
        "tool.tool_outcome_unknown": (
            "The previous tool execution outcome is unknown. "
            "It will not be re-executed automatically."
        ),
        "tool.malformed_tool_call": (
            "The model returned a malformed or truncated tool call."
        ),
        "tool.model_step_limit_exceeded": (
            "The tool call step count exceeded the allowed limit."
        ),
        "tool.tool_call_limit_exceeded": (
            "The tool call count exceeded the allowed limit."
        ),
        "tool.fallback": "Check the tool policy or execution state.",
        "chat.conflict_state": (
            "The conversation state changed, so the request cannot be processed."
        ),
        "chat.idempotency_conflict": "This request ID has already been used.",
        "notifications.test_summary": "This is a test notification.",
        "notifications.not_found": "The requested item was not found.",
        "notifications.policy_version_conflict": (
            "Check the notification settings version."
        ),
        "notifications.mail_unavailable": "The mail delivery path is unavailable.",
        "notifications.storage_unavailable": (
            "Cannot connect to the notification store."
        ),
        "notifications.channel_version_conflict": (
            "Check the notification channel settings version."
        ),
        "notifications.channel_not_configured": (
            "The notification channel is not configured."
        ),
        "notifications.target_not_allowed": (
            "The destination address is not allowed."
        ),
        "notifications.email_subject": "[PDA] {severity} notification",
        "memory.not_found": "The memory was not found.",
        "memory.conflict": "Check the memory version or state.",
        "memory.storage_unavailable": "The memory store is unavailable.",
        "knowledge.not_found": "The knowledge item was not found.",
        "knowledge.conflict": "Check the knowledge version or state.",
        "knowledge.forbidden": (
            "You do not have permission to access knowledge."
        ),
        "knowledge.invalid_input": "Check the knowledge input values.",
        "knowledge.ephemeral_disallowed": (
            "Knowledge from ephemeral conversations cannot be saved."
        ),
        "knowledge.index_switch_failed": (
            "The embedding index could not be switched."
        ),
        "knowledge.invalid_dimension": "Check the embedding dimensions.",
        "knowledge.embedding_unavailable": (
            "The embedding provider is unavailable."
        ),
        "knowledge.service_unavailable": "The knowledge service is unavailable.",
        "retention.version_conflict": (
            "Check the retention settings version."
        ),
        "retention.storage_unavailable": (
            "Cannot connect to the retention settings store."
        ),
        "retention.external_provider_note": (
            "Requests and responses sent to an external AI Provider follow the "
            "Provider's retention and deletion policy, and the server does not "
            "guarantee immediate deletion of copies on the Provider side. "
            "Transmission is minimized to the current conversation context and "
            "the configured memory scope."
        ),
        "retention.backup_delay_note": (
            "Deletion tombstones are reapplied after backup restore, but "
            "physical deletion of already created backup copies is delayed "
            "depending on the backup schedule and retention period."
        ),
        "character.conflict": (
            "Check the component bindings, version, or any conversation being "
            "processed."
        ),
        "character.bundle_invalid": "The character bundle cannot be activated.",
        "character_activation.validation_unavailable": (
            "The character bundle cannot be validated in advance."
        ),
        "character_activation.core_version_unsupported": (
            "The character's personality core version is not supported."
        ),
        "character_activation.tone_invalid": "The personality tone is out of range.",
        "character_activation.system_prompt_too_long": (
            "The System prompt exceeds the length limit."
        ),
        "character_activation.name_invalid": "The character name is out of range.",
        "character_activation.live2d_path_invalid": "The Live2D path is invalid.",
        "character_activation.live2d_path_escape": (
            "The Live2D path escapes the model directory."
        ),
        "character_activation.live2d_symlink": (
            "Live2D symbolic links cannot be used."
        ),
        "character_activation.live2d_rig_missing": "The Live2D rig file was not found.",
        "character_activation.live2d_rig_size_invalid": (
            "The Live2D rig file size is invalid."
        ),
        "character_activation.live2d_rig_unreadable": (
            "The Live2D rig file cannot be read."
        ),
        "character_activation.live2d_rig_invalid": "The Live2D rig format is invalid.",
        "character_activation.live2d_part_invalid": "The Live2D part format is invalid.",
        "character_activation.live2d_part_missing": "The Live2D part file was not found.",
        "character_activation.live2d_part_size_invalid": (
            "The Live2D part file size is invalid."
        ),
        "character_activation.live2d_bundle_too_large": (
            "The Live2D bundle size exceeds the limit."
        ),
        "character_activation.voice_provider_unset": "No voice Provider is configured.",
        "character_activation.tts_provider_unavailable": (
            "No enabled TTS Provider is available."
        ),
        "character_activation.voice_unavailable": (
            "The selected voice is not available from the Provider."
        ),
        "character_activation.speech_profile_missing": (
            "The saved speech profile was not found."
        ),
        "character_activation.speech_profile_owner_mismatch": (
            "The character that owns the speech profile does not match."
        ),
        "character_activation.fallback_binding_invalid": (
            "The fallback voice binding is invalid."
        ),
        "character_activation.fallback_provider_unavailable": (
            "The fallback voice Provider is unavailable."
        ),
        "character_activation.fallback_voice_unavailable": (
            "The voice in the fallback binding is unavailable."
        ),
        "personality.calibration_in_progress": "Calibration is in progress.",
        "personality.calibration_failed": (
            "Calibration failed, so the existing settings were kept."
        ),
        "personality.conflict": (
            "Check the personality version or any conversation being processed."
        ),
        "personality.storage_unavailable": (
            "The personality store is unavailable."
        ),
        "card_fill.provider_unconfigured": (
            "No registered LLM Provider is available to fill the model."
        ),
        "card_fill.invalid_model_output": (
            "The model response could not be parsed as a personality tone."
        ),
        "card_fill.provider_busy": (
            "Another LLM request is being processed. Try again later."
        ),
        "card_fill.quota_exceeded": (
            "The LLM usage limit was reached, so the field could not be filled."
        ),
        "card_fill.provider_error": (
            "The neutral model call failed, so the field could not be filled."
        ),
        "api.invalid_request": "Check the input values.",
        "api.auth_required": "An authenticated owner session is required.",
        "api.origin_denied": "Requests cannot be sent from this page.",
        "api.not_found": "The requested item was not found.",
        "api.request_error": "Cannot process the request.",
        "api.queue_full": "Messages in the queue are being processed.",
        "api.chat_storage_unavailable": "Cannot connect to the conversation store.",
        "api.context_capture_conflict": (
            "The capture settings changed elsewhere. "
            "Review them and save again."
        ),
        "api.context_capture_storage_unavailable": (
            "The diagnostics store is unavailable."
        ),
        "emotion.storage_unavailable": "Cannot connect to the emotion store.",
        "speech.preview_in_progress": "A preview is already in progress.",
        "speech.profile_version_conflict": (
            "The expression profile version changed. "
            "Load the latest value and try again."
        ),
        "speech.binding_provider_unavailable": (
            "The configured fallback voice Provider was not found."
        ),
        "speech.binding_provider_disabled": (
            "A disabled Provider cannot be used as a fallback voice."
        ),
        "speech.binding_tts_unsupported": (
            "This Provider does not support speech synthesis."
        ),
        "speech.binding_model_mismatch": (
            "It does not match the voice model configured for the Provider."
        ),
        "speech.binding_voice_unavailable": (
            "The selected voice is not available from this Provider."
        ),
        "providers.not_found": "The registered Provider was not found.",
        "providers.duplicate_key_scope": (
            "The same API key and endpoint combination cannot be registered "
            "more than once."
        ),
        "providers.duplicate_key": (
            "This Provider identifier is already registered."
        ),
        "providers.provider_disabled": (
            "A disabled Provider cannot be tested. "
            "Enable the Provider and test again."
        ),
        "providers.storage_unavailable": "Cannot connect to the Provider store.",
        "providers.endpoint_unresolved": (
            "The Provider host could not be found. Check the endpoint address."
        ),
        "providers.endpoint_blocked": (
            "This endpoint address is not allowed by the security policy."
        ),
        "providers.slot_release_rejected": (
            "The slot is held by an active process, or the request ID and "
            "epoch do not match."
        ),
        "providers.install_apply_failed": (
            "Cannot apply the install Provider configuration."
        ),
        "providers.decision_options_only_for_decision": (
            "decision_options can only be set on a Decision Provider."
        ),
        "providers.systemone_evaluate_only": (
            "The SystemOne Decision Provider supports only the evaluate mode."
        ),
        "providers.mtls_file_missing": (
            "The mTLS {label} file was not found: {path}"
        ),
        "providers.decision_capability_only": (
            "A Decision Provider can use only the decision capability."
        ),
        "providers.decision_capability_requires_decision_adapter": (
            "The decision capability can only be used with a Decision "
            "Provider adapter type."
        ),
        "providers.unsupported_capability": (
            "The {adapter_type} Provider does not support the "
            "{capabilities} capability."
        ),
        "integrations.integration_missing": (
            "The requested MCP integration was not found."
        ),
        "integrations.integration_label_conflict": (
            "An MCP integration with the same name already exists."
        ),
        "integrations.command_not_allowed": (
            "This STDIO execution command is not allowed."
        ),
        "integrations.cwd_not_allowed": (
            "This STDIO working directory is not allowed."
        ),
        "integrations.endpoint_not_allowed": (
            "The MCP endpoint must be an HTTPS address."
        ),
        "integrations.auth_not_allowed": (
            "Authentication can be configured only for MCP HTTP integrations."
        ),
        "integrations.secret_required": (
            "Enter the secret value required by the authentication method."
        ),
        "integrations.auth_header_required": (
            "Check the authentication header name."
        ),
        "integrations.auth_query_param_required": (
            "Check the authentication query parameter name."
        ),
        "integrations.oauth2_token_url_required": (
            "Enter the OAuth2 token URL."
        ),
        "integrations.oauth2_token_url_invalid": (
            "The OAuth2 token URL must use HTTPS."
        ),
        "integrations.oauth2_client_id_required": (
            "Enter the OAuth2 Client ID."
        ),
        "integrations.oauth2_authorization_url_required": (
            "Enter the OAuth2 authorization URL."
        ),
        "integrations.oauth2_authorization_url_invalid": (
            "The OAuth2 authorization URL must use HTTPS."
        ),
        "integrations.oauth_discovery_failed": (
            "Could not automatically find the MCP server's OAuth settings."
        ),
        "integrations.oauth_registration_failed": (
            "Could not automatically register the OAuth client."
        ),
        "integrations.oauth_not_configured": (
            "OAuth2 Authorization Code settings are not complete."
        ),
        "integrations.oauth_state_invalid": (
            "The OAuth2 authorization state is invalid or expired."
        ),
        "integrations.oauth_exchange_failed": "The OAuth2 token exchange failed.",
        "integrations.oauth_not_authorized": (
            "OAuth2 authorization is required. "
            "Start authorization on the integrations screen."
        ),
        "integrations.oauth_token_refresh_failed": (
            "Could not refresh the OAuth2 token. Authorize again."
        ),
        "integrations.secret_missing": (
            "The MCP authentication secret is not saved. "
            "Enter the secret value again."
        ),
        "integrations.integration_disabled": "This MCP integration is disabled.",
        "integrations.discovery_failed": (
            "Could not retrieve the tool list from the MCP server."
        ),
        "integrations.template_invalid": "The widget template format is invalid.",
        "integrations.template_too_large": (
            "The widget template exceeds the allowed size."
        ),
        "integrations.template_required": "A widget template is required.",
        "integrations.guideline_required": "Widget guidelines are required.",
        "integrations.guideline_too_large": (
            "The widget guidelines exceed the allowed size."
        ),
        "integrations.params_schema_invalid": (
            "The widget parameter schema is invalid."
        ),
        "integrations.params_schema_too_large": (
            "The widget parameter schema exceeds the allowed size."
        ),
        "integrations.request_timed_out_cf": (
            "The request timed out while waiting. "
            "It may still be processing in the background."
        ),
        "integrations.request_timed_out_server": (
            "The request timed out while waiting on the server."
        ),
        "integrations.request_timed_out": (
            "The request timed out while waiting in the browser."
        ),
        "integrations.integration_storage_unavailable": (
            "Cannot connect to the MCP integration store."
        ),
        "integrations.fallback": "Cannot process the MCP integration request.",
        "mail.mail_policy_read_not_allowed": (
            "Reading is disabled for this account, so viewing, searching and "
            "marking read are unavailable."
        ),
        "mail.mail_policy_write_not_allowed": (
            "Writing is disabled for this account, so messages cannot be sent."
        ),
        "mail.mail_policy_operation_not_allowed": (
            "The sidechannel notification path allows sending only."
        ),
        "mail.mail_account_mode_not_supported": (
            "This operation is not supported in account mode."
        ),
        "mail.mail_account_disabled": "This mail account is disabled.",
        "mail.mail_recipient_not_allowed": (
            "The recipient is not in the mail allowlist, "
            "so the message cannot be sent."
        ),
        "mail.mail_allowlist_empty": (
            "The recipient allowlist is empty, so the message cannot be sent."
        ),
        "mail.not_found": "The requested mail account was not found.",
        "mail.conflict": "A mail account with the same name already exists.",
        "mail.storage_unavailable": "Cannot connect to the mail store.",
        "mail.policy_fallback": "This operation is not allowed by mail policy.",
        "frames.invalid_request": "Check the frame request format.",
        "frames.invalid_frame": "The frame image could not be decoded.",
        "frames.frame_too_large": "The frame size exceeds the limit.",
        "frames.frame_dimensions_too_large": (
            "The frame resolution exceeds the limit."
        ),
        "frames.unsupported_frame_type": "This frame format is not supported.",
        "frames.frame_type_mismatch": (
            "The declared format does not match the actual frame content."
        ),
        "frames.frame_rate_limited": "Frame analysis requests are too frequent.",
        "frames.frame_out_of_order": "The frame order is invalid.",
        "frames.frame_in_progress": "The previous frame is still being analyzed.",
        "frames.capture_cancelled": "This capture session has ended.",
        "frames.vision_unavailable": "Vision analysis is unavailable.",
        "frames.vision_busy": "The Vision analysis queue is full.",
        "frames.vision_timeout": "Vision analysis timed out.",
        "frames.vision_rate_limited": (
            "The Vision provider rate-limited the request."
        ),
        "frames.vision_auth_failed": "Vision provider authentication failed.",
        "frames.vision_failed": "Vision analysis failed.",
        "frames.client_disconnected": "The client connection was closed.",
        "frames.fallback": "The frame request could not be processed.",
        "timezone.invalid_timezone": "Enter a valid IANA timezone.",
        "timezone.storage_unavailable": (
            "Cannot connect to the server timezone store."
        ),
        "timezone.server_timezone_conflict": (
            "The server timezone has changed. Please check the latest value."
        ),
        "timezone.config_missing": (
            "The install configuration file was not found."
        ),
        "timezone.config_unreadable": (
            "The install configuration file cannot be read."
        ),
        "timezone.config_corrupt": (
            "The install configuration file format is invalid."
        ),
        "timezone.invalid_config": "The install configuration values are invalid.",
        "timezone.unsupported_schema_version": (
            "Unsupported install configuration schema version."
        ),
        "timezone.install_config_failed": (
            "Cannot process the install configuration."
        ),
        "timezone.install_config_write_failed": (
            "Cannot save the install configuration file. "
            "The existing file was not changed."
        ),
        "jobs.not_found": "The requested item was not found.",
        "jobs.conflict": (
            "The job state changed, so the request cannot be processed."
        ),
        "jobs.unavailable": (
            "The job cannot be processed in its current state."
        ),
        "jobs.storage_unavailable": "Cannot connect to the job store.",
        "proactive.policy_conflict": (
            "Check the proactive notification settings version."
        ),
        "proactive.unavailable": (
            "Cannot connect to the proactive notification settings store."
        ),
        "operations.audit_unavailable": (
            "Cannot connect to the audit record store."
        ),
        "briefing.title": "Server status",
        "briefing.readiness_ready": "Healthy",
        "briefing.readiness_blocked": "Blocked",
        "briefing.readiness_stale": "Delayed",
        "briefing.readiness_missing": "No status",
        "file_storage.invalid_config": "Check the file storage settings.",
        "file_storage.root_unwritable": "Cannot write to the file storage path.",
        "file_storage.access_denied": "Cannot access the file storage path.",
        "file_storage.timeout": "The file storage check timed out.",
        "file_storage.unreachable": "Cannot connect to the file storage.",
        "file_storage.bucket_missing": "The file storage bucket was not found.",
        "file_storage.s3_access_denied": "Cannot access the file storage.",
        "integrations.mail_mcp_managed_fields_immutable": (
            "The mail MCP integration run settings are managed by the server "
            "and cannot be changed."
        ),
        "mail.mcp_runtime_error": "Cannot run the mail MCP.",
        "mail.not_mail_mcp_integration": "Only mail MCP integrations can be modified.",
        "mail.mcp_null_field": "Mail MCP settings cannot be null.",
    },
}


def _normalize_locale_tag(value: str) -> str:
    return value.strip().replace("_", "-").lower()


def _map_locale_tag(tag: str) -> str | None:
    normalized = _normalize_locale_tag(tag)
    if not normalized:
        return None
    if normalized == "zh":
        return "zh-CN"
    if normalized.startswith(("zh-hant", "zh-tw", "zh-hk", "zh-mo")):
        return "zh-TW"
    if normalized.startswith(("zh-hans", "zh-cn", "zh-sg")):
        return "zh-CN"
    if normalized.startswith("ja"):
        return "ja"
    if normalized.startswith("en"):
        return "en"
    if normalized.startswith("ko"):
        return "ko"
    return None


def resolve_browser_locale(candidates: Sequence[str]) -> str:
    """Return the first supported locale from ordered browser candidates."""
    for candidate in candidates:
        if not isinstance(candidate, str):
            continue
        mapped = _map_locale_tag(candidate)
        if mapped is not None:
            return mapped
    return DEFAULT_LOCALE


def resolve_accept_language(header: str | None) -> str:
    """Resolve an ``Accept-Language`` header using quality weights."""
    if not header:
        return resolve_browser_locale(())
    weighted: list[tuple[float, str]] = []
    for part in header.split(","):
        entry = part.strip()
        if not entry:
            continue
        pieces = entry.split(";")
        tag = pieces[0].strip()
        if not tag:
            continue
        quality = 1.0
        valid = True
        for param in pieces[1:]:
            name, separator, value = param.partition("=")
            if not separator or name.strip().lower() != "q":
                continue
            try:
                quality = float(value.strip())
            except ValueError:
                valid = False
                break
            if math.isnan(quality):
                valid = False
                break
        if not valid or quality <= 0:
            continue
        quality = min(quality, 1.0)
        weighted.append((quality, tag))
    weighted.sort(key=lambda item: -item[0])
    return resolve_browser_locale([tag for _, tag in weighted])


class _SafeFormatDict(dict[str, object]):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def translate_server_message(
    key: str, locale: str | None = None, **params: object
) -> str:
    """Translate a server message key for the given or default locale."""
    effective = (
        locale
        if isinstance(locale, str) and locale in SERVER_MESSAGES
        else DEFAULT_LOCALE
    )
    catalog = SERVER_MESSAGES.get(effective, SERVER_MESSAGES[DEFAULT_LOCALE])
    template = catalog.get(key)
    if template is None:
        template = SERVER_MESSAGES[DEFAULT_LOCALE].get(key)
    if template is None:
        return key
    if not params:
        return template
    try:
        return template.format_map(_SafeFormatDict(params))
    except KeyError, IndexError, ValueError:
        return template
