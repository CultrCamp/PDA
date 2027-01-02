"""Server runtime license manifest coverage and verbatim text checks (#143)."""

from __future__ import annotations

import importlib.metadata
import importlib.util
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = ROOT / "apps" / "web" / "scripts" / "extract-server-licenses.py"
ENTRIES_PATH = (
    ROOT / "apps" / "web" / "src" / "licenses" / "entries" / "serverRuntime.ts"
)
TEXTS_DIR = ROOT / "apps" / "web" / "src" / "licenses" / "texts"

REQUIRED_ENTRY_FIELDS = (
    "id",
    "category",
    "name",
    "version",
    "license",
    "copyright",
    "licenseTextId",
    "sourceUrl",
)


class TsParseError(ValueError):
    """Raised when serverRuntime.ts does not match the expected literal shape."""


def _skip_ts_whitespace(source: str, index: int) -> int:
    while index < len(source) and source[index].isspace():
        index += 1
    return index


def _parse_ts_string(source: str, index: int) -> tuple[str, int]:
    quote = source[index]
    if quote not in "\"'`":
        raise TsParseError(f"expected string at offset {index}")
    index += 1
    chars: list[str] = []
    while index < len(source):
        current = source[index]
        if quote == "`" and current == "$" and source.startswith("${", index):
            raise TsParseError("template interpolation is not supported")
        if current == "\\":
            index += 1
            if index >= len(source):
                raise TsParseError("unterminated string escape")
            escaped = source[index]
            escapes = {
                "n": "\n",
                "r": "\r",
                "t": "\t",
                "b": "\b",
                "f": "\f",
                "v": "\v",
                "0": "\0",
                "\\": "\\",
                "'": "'",
                '"': '"',
                "`": "`",
            }
            if escaped in escapes:
                chars.append(escapes[escaped])
                index += 1
                continue
            if escaped == "u":
                digits = source[index + 1 : index + 5]
                if len(digits) != 4 or not re.fullmatch(r"[0-9A-Fa-f]{4}", digits):
                    raise TsParseError("invalid unicode escape")
                chars.append(chr(int(digits, 16)))
                index += 5
                continue
            if escaped == "x":
                digits = source[index + 1 : index + 3]
                if len(digits) != 2 or not re.fullmatch(r"[0-9A-Fa-f]{2}", digits):
                    raise TsParseError("invalid hex escape")
                chars.append(chr(int(digits, 16)))
                index += 3
                continue
            chars.append(escaped)
            index += 1
            continue
        if current == quote:
            return "".join(chars), index + 1
        chars.append(current)
        index += 1
    raise TsParseError("unterminated string")


def _parse_ts_object(source: str, index: int) -> tuple[dict[str, str], int]:
    if source[index] != "{":
        raise TsParseError(f"expected object at offset {index}")
    index += 1
    result: dict[str, str] = {}
    while True:
        index = _skip_ts_whitespace(source, index)
        if index >= len(source):
            raise TsParseError("unterminated object literal")
        if source[index] == "}":
            return result, index + 1
        if source.startswith("get", index) and (
            index + 3 >= len(source)
            or not (source[index + 3].isalnum() or source[index + 3] in "_$")
        ):
            index = _skip_ts_whitespace(source, index + 3)
            start = index
            while index < len(source) and (
                source[index].isalnum() or source[index] in "_$"
            ):
                index += 1
            if index == start:
                raise TsParseError(f"expected accessor name at offset {index}")
            key = source[start:index]
            index = _skip_ts_whitespace(source, index)
            if not source.startswith("()", index):
                raise TsParseError(f"expected '()' after accessor {key!r}")
            index = _skip_ts_whitespace(source, index + 2)
            if index >= len(source) or source[index] != "{":
                raise TsParseError(f"expected '{{' after accessor {key!r}")
            index += 1
            depth = 1
            value = ""
            while index < len(source) and depth > 0:
                char = source[index]
                if char in "\"'`":
                    literal, index = _parse_ts_string(source, index)
                    if not value:
                        value = literal
                    continue
                if char == "{":
                    depth += 1
                elif char == "}":
                    depth -= 1
                index += 1
            if depth != 0:
                raise TsParseError(f"unterminated accessor {key!r}")
            if not value:
                value = "<getter>"
            if key in result:
                raise TsParseError(f"duplicate key {key!r} in entry")
            result[key] = value
            index = _skip_ts_whitespace(source, index)
            if index < len(source) and source[index] == ",":
                index += 1
                continue
            if index < len(source) and source[index] == "}":
                return result, index + 1
            raise TsParseError(f"expected ',' or '}}' at offset {index}")
        if source[index] in "\"'`":
            key, index = _parse_ts_string(source, index)
        else:
            start = index
            while index < len(source) and (
                source[index].isalnum() or source[index] in "_$"
            ):
                index += 1
            if index == start:
                raise TsParseError(f"expected object key at offset {index}")
            key = source[start:index]
        index = _skip_ts_whitespace(source, index)
        if index >= len(source) or source[index] != ":":
            raise TsParseError(f"expected ':' after key {key!r}")
        index = _skip_ts_whitespace(source, index + 1)
        if index >= len(source):
            raise TsParseError(f"missing value for key {key!r}")
        if source[index] in "\"'`":
            value, index = _parse_ts_string(source, index)
        else:
            start = index
            while index < len(source) and (
                source[index].isalnum() or source[index] in "._+-"
            ):
                index += 1
            if index == start:
                raise TsParseError(f"expected value for key {key!r}")
            token = source[start:index]
            if token not in {"true", "false", "null"} and not re.fullmatch(
                r"-?\d+(?:\.\d+)?", token
            ):
                raise TsParseError(f"unsupported value token {token!r}")
            value = token
        if key in result:
            raise TsParseError(f"duplicate key {key!r} in entry")
        result[key] = value
        index = _skip_ts_whitespace(source, index)
        if index < len(source) and source[index] == ",":
            index += 1
            continue
        if index < len(source) and source[index] == "}":
            return result, index + 1
        raise TsParseError(f"expected ',' or '}}' at offset {index}")


def _parse_server_runtime_entries(source: str) -> list[dict[str, str]]:
    assignment = re.search(r"SERVER_RUNTIME_ENTRIES\b[^=]*=", source)
    if assignment is None:
        raise TsParseError("SERVER_RUNTIME_ENTRIES declaration not found")
    index = _skip_ts_whitespace(source, assignment.end())
    if source.startswith("Object.freeze", index):
        paren = source.find("(", index)
        if paren < 0:
            raise TsParseError("Object.freeze call is missing '('")
        index = _skip_ts_whitespace(source, paren + 1)
    if index >= len(source) or source[index] != "[":
        raise TsParseError("SERVER_RUNTIME_ENTRIES must be an array literal")
    index += 1
    entries: list[dict[str, str]] = []
    while index < len(source):
        current = source[index]
        if current == "]":
            return entries
        if current == "{":
            entry, index = _parse_ts_object(source, index)
            entries.append(entry)
            continue
        index += 1
    raise TsParseError("unterminated SERVER_RUNTIME_ENTRIES array")


def _validate_entries(entries: list[dict[str, str]]) -> set[str]:
    assert entries, "serverRuntime.ts must define at least one entry"
    names: set[str] = set()
    ids: set[str] = set()
    for entry in entries:
        for field in REQUIRED_ENTRY_FIELDS:
            value = entry.get(field, "")
            assert value.strip(), (
                f"entry {entry.get('id', '<unknown>')} missing {field}"
            )
        name = entry["name"]
        entry_id = entry["id"]
        assert entry["category"] == "server-runtime", entry_id
        assert entry_id == f"server-{name}", entry_id
        assert name not in names, f"duplicate server-runtime entry for {name}"
        assert entry_id not in ids, f"duplicate server-runtime entry id {entry_id}"
        names.add(name)
        ids.add(entry_id)
        if "notes" in entry:
            assert entry["notes"].strip(), f"{entry_id} notes must not be empty"
    return names


def _local_text_path(license_text_id: str) -> Path:
    server_candidate = TEXTS_DIR / "server" / f"{license_text_id}.txt"
    if server_candidate.is_file():
        return server_candidate
    return TEXTS_DIR / f"{license_text_id}.txt"


def _assert_valid_github_source_url(url: str, name: str) -> None:
    assert url and not any(ch.isspace() for ch in url), (
        f"{name} sourceUrl must be a non-empty URL without whitespace"
    )
    parsed = urlparse(url)
    assert parsed.scheme == "https", f"{name} sourceUrl must use https: {url}"
    assert parsed.netloc == "github.com", (
        f"{name} sourceUrl host must be github.com: {url}"
    )
    assert parsed.username is None and parsed.password is None, (
        f"{name} sourceUrl must not contain credentials: {url}"
    )
    try:
        port = parsed.port
    except ValueError as exc:  # pragma: no cover - defensive
        raise AssertionError(f"{name} sourceUrl has an invalid port: {url}") from exc
    assert port is None, f"{name} sourceUrl must not specify a port: {url}"
    segments = [segment for segment in parsed.path.split("/") if segment]
    assert len(segments) >= 2, (
        f"{name} sourceUrl must point at a GitHub repository: {url}"
    )


@pytest.fixture(scope="module")
def extract_server_licenses() -> Any:
    spec = importlib.util.spec_from_file_location(
        "_extract_server_licenses", SCRIPT_PATH
    )
    assert spec is not None and spec.loader is not None, f"cannot load {SCRIPT_PATH}"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def entries() -> list[dict[str, str]]:
    parsed = _parse_server_runtime_entries(ENTRIES_PATH.read_text(encoding="utf-8"))
    _validate_entries(parsed)
    return parsed


def test_server_runtime_entries_cover_uv_lock_runtime_closure(
    extract_server_licenses: Any,
    entries: list[dict[str, str]],
) -> None:
    closure = extract_server_licenses.compute_runtime_closure(ROOT / "uv.lock")
    assert isinstance(closure, set), "compute_runtime_closure must return a set"
    names = {entry["name"] for entry in entries}
    assert names == closure
    assert len(entries) == len(closure)
    assert "httpx2" in names
    assert "pywin32" not in names
    assert "httpx2-jsfetch" not in names


def test_server_runtime_entries_match_installed_distributions(
    extract_server_licenses: Any,
    entries: list[dict[str, str]],
) -> None:
    for entry in entries:
        name = entry["name"]
        dist_name = "fastmcp" if name == "fastmcp-slim" else name
        distribution = importlib.metadata.distribution(dist_name)
        assert distribution.version == entry["version"], (
            f"{name} manifest version {entry['version']} != installed "
            f"{dist_name} {distribution.version}"
        )
        _assert_valid_github_source_url(entry["sourceUrl"], name)
        text_path = _local_text_path(entry["licenseTextId"])
        assert text_path.is_file(), (
            f"{name} references missing license text {text_path}"
        )
        expected = extract_server_licenses.package_text_bytes(distribution)
        assert isinstance(expected, (bytes, bytearray)), (
            f"package_text_bytes({dist_name}) must return bytes"
        )
        assert text_path.read_bytes() == bytes(expected), (
            f"{name} stored license text differs from package_text_bytes({dist_name})"
        )


def test_fastmcp_entries_reuse_apache_text_and_exclusions_stay_out(
    extract_server_licenses: Any,
    entries: list[dict[str, str]],
) -> None:
    by_name = {entry["name"]: entry for entry in entries}
    apache_path = TEXTS_DIR / "apache-2.0.txt"
    assert apache_path.is_file(), "base apache-2.0.txt must exist"
    for name in ("fastmcp", "fastmcp-slim"):
        entry = by_name[name]
        assert entry["licenseTextId"] == "apache-2.0", name
        assert _local_text_path(entry["licenseTextId"]) == apache_path, name
    assert apache_path.read_bytes() == bytes(
        extract_server_licenses.package_text_bytes(
            importlib.metadata.distribution("fastmcp")
        )
    )
    assert "pywin32" not in by_name
    assert "httpx2-jsfetch" not in by_name
