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
