"""Shared timezone validation fixtures for bootstrap and setup API tests."""

INVALID_TIMEZONE_ERROR = {
    "field": "timezone",
    "code": "invalid_timezone",
    "message": "유효한 IANA 시간대를 입력해 주세요.",
}

INVALID_TIMEZONES = (
    "",
    "   ",
    "+09:00",
    "KST",
    "Mars/Phobos",
    "../Asia/Seoul",
    "Asia/Seoul\x00",
    "A" * 65,
)
