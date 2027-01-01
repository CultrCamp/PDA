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
