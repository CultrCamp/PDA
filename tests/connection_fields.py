"""Test helpers converting DSN/URL fixtures to individual connection fields."""

from __future__ import annotations

from urllib.parse import parse_qs, unquote, urlsplit


def postgres_fields(dsn: str) -> dict[str, object]:
    parsed = urlsplit(dsn)
    sslmode = parse_qs(parsed.query).get("sslmode", [None])[0]
    return {
        "postgres_host": parsed.hostname or "",
        "postgres_port": parsed.port or 5432,
        "postgres_database": parsed.path.lstrip("/"),
        "postgres_username": unquote(parsed.username or "postgres"),
        "postgres_password": unquote(parsed.password) if parsed.password else None,
        "postgres_sslmode": sslmode,
    }


def postgres_input(dsn: str) -> dict[str, object]:
    parsed = urlsplit(dsn)
    sslmode = parse_qs(parsed.query).get("sslmode", [None])[0]
    return {
        "host": parsed.hostname or "",
        "port": parsed.port or 5432,
        "database": parsed.path.lstrip("/"),
        "username": unquote(parsed.username or "postgres"),
        "password": unquote(parsed.password) if parsed.password else None,
        "sslmode": sslmode,
    }


def redis_fields(url: str | None) -> dict[str, object]:
    if not url:
        return {
            "redis_host": None,
            "redis_port": 6379,
            "redis_db": 0,
            "redis_username": None,
            "redis_password": None,
            "redis_tls": False,
        }
    parsed = urlsplit(url)
    return {
        "redis_host": parsed.hostname,
        "redis_port": parsed.port or 6379,
        "redis_db": int(parsed.path.lstrip("/") or 0),
        "redis_username": unquote(parsed.username) if parsed.username else None,
        "redis_password": unquote(parsed.password) if parsed.password else None,
        "redis_tls": parsed.scheme == "rediss",
    }


def redis_input(url: str | None) -> dict[str, object] | None:
    if not url:
        return None
    parsed = urlsplit(url)
    return {
        "host": parsed.hostname,
        "port": parsed.port or 6379,
        "database": int(parsed.path.lstrip("/") or 0),
        "username": unquote(parsed.username) if parsed.username else None,
        "password": unquote(parsed.password) if parsed.password else None,
        "tls": parsed.scheme == "rediss",
    }
