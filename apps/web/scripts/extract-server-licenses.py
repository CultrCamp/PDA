#!/usr/bin/env python3
"""Generate server-runtime license notices from uv.lock and installed wheels.

This script intentionally uses only the Python standard library. It evaluates
the uv.lock dependency graph for the fixed Linux/CPython server target, reads
the installed distributions' METADATA and license files, and writes the
generated TypeScript entries plus verbatim license texts under
apps/web/src/licenses/.
"""

import hashlib
import importlib.metadata
import json
import re
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

# Fixed target used when evaluating uv.lock environment markers. The server
# container runs Linux on CPython 3.15; this keeps the closure independent of
# the machine that runs the extraction script.
SERVER_TARGET = {
    "sys_platform": "linux",
    "platform_system": "Linux",
    "os_name": "posix",
    "implementation_name": "cpython",
    "platform_python_implementation": "CPython",
    "python_version": "3.15",
    "python_full_version": "3.15.0",
}

LICENSE_OVERRIDES = {
    "aiosqlite": "MIT",
    "exceptiongroup": "MIT",
    "fido2": "BSD-2-Clause OR Apache-2.0 OR MPL-2.0",
    "jinja2": "BSD-3-Clause",
    "markdown-it-py": "MIT",
    "mdurl": "MIT",
    "pyperclip": "BSD-3-Clause",
}

SOURCE_URL_OVERRIDES = {
    "py-key-value-aio": "https://github.com/strawgate/py-key-value",
}

EXPECTED_EXCLUDED: frozenset[str] = frozenset(
    {
        "colorama",
        "execnet",
        "fakeredis",
        "httpx2-jsfetch",
        "iniconfig",
        "pluggy",
        "pytest",
        "pytest-xdist",
        "pywin32",
        "ruff",
        "sortedcontainers",
        "ty",
    }
)

_FASTMCP_SLIM_NOTE = (
    "fastmcp과 동일 저장소·버전이며, 배포 휠에 별도 LICENSE 파일이 없어 "
    "fastmcp의 라이선스 원문(Apache-2.0)을 사용합니다."
)

_SPDX_LIKE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9.+-]*(?: (?:AND|OR|WITH) [A-Za-z0-9][A-Za-z0-9.+-]*)*$"
)
# A bare license family name is not a specific SPDX identifier. pyperclip's
# METADATA says only "BSD"; the verified SPDX expression lives in the override.
_NON_SPDX_LICENSE_HEADERS = frozenset({"BSD"})

_COPYRIGHT_LINE = re.compile(r"^Copyright\s*(?:\(c\)|©|\(C\)|\d{4})")
_COPYRIGHT_PLACEHOLDERS = (
    "[yyyy]",
    "CURRENT_YEAR",
    "YOUR_NAME",
    "name of copyright owner",
)
_ANGLE_SEGMENT = re.compile(r"<([^<>]*)>")
_WHITESPACE = re.compile(r"\s+")
_SPACE_BEFORE_PUNCTUATION = re.compile(r"\s+([.,;])")
_HTML_TAG = re.compile(r"</?[A-Za-z][A-Za-z0-9-]*(?=[\s/>]|$)")
_HTML_DECLARATION = re.compile(r"<[!?]")
_JAVASCRIPT_SCHEME = re.compile(r"javascript\s*:", re.IGNORECASE)
_GITHUB_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")
_VERSION_PART = re.compile(r"^[0-9]+$")
_GITHUB_RESERVED_OWNERS = frozenset(
    {
        "about",
        "apps",
        "collections",
        "codespaces",
        "copilot",
        "enterprise",
        "events",
        "explore",
        "features",
        "issues",
        "login",
        "marketplace",
        "notifications",
        "orgs",
        "pricing",
        "pulls",
        "security",
        "settings",
        "site",
        "sponsors",
        "topics",
    }
)
_PREFERRED_URL_LABELS = frozenset(
    {
        "code",
        "github",
        "home",
        "home-page",
        "homepage",
        "repo",
        "repository",
        "source",
        "source code",
        "source-code",
    }
)


def _load_lock(lock_path: str | Path) -> dict:
    with Path(lock_path).open("rb") as lock_file:
        return tomllib.load(lock_file)


def _packages_by_name(lock: dict) -> dict[str, dict]:
    packages = lock.get("package")
    if not isinstance(packages, list):
        raise TypeError("uv.lock is missing [package] entries")
    by_name: dict[str, dict] = {}
    for package in packages:
        if not isinstance(package, dict):
            raise TypeError("uv.lock package entry must be an object")
        name = package.get("name")
        if not isinstance(name, str) or not name:
            raise ValueError("uv.lock package is missing a name")
        if name in by_name:
            raise ValueError(f"uv.lock contains duplicate package {name!r}")
        by_name[name] = package
    return by_name


def _is_registry_package(package: dict) -> bool:
    source = package.get("source")
    return isinstance(source, dict) and "registry" in source


def _version_key(value: str) -> tuple[int, ...] | None:
    parts = value.split(".")
    if not parts or not all(_VERSION_PART.fullmatch(part) for part in parts):
        return None
    return tuple(int(part) for part in parts)


def _compare_marker_values(left: str, operator: str, right: str) -> bool:
    if operator == "==":
        return left == right
    if operator == "!=":
        return left != right
    if operator == "in":
        return left in right
    if operator == "not in":
        return left not in right
    if operator in {"<", "<=", ">", ">="}:
        left_key = _version_key(left)
        right_key = _version_key(right)
        if left_key is not None and right_key is not None:
            if operator == "<":
                return left_key < right_key
            if operator == "<=":
                return left_key <= right_key
            if operator == ">":
                return left_key > right_key
            return left_key >= right_key
        if operator == "<":
            return left < right
        if operator == "<=":
            return left <= right
        if operator == ">":
            return left > right
        return left >= right
    raise ValueError(f"unsupported marker operator {operator!r}")


def _tokenize_marker(marker: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    position = 0
    while position < len(marker):
        character = marker[position]
        if character.isspace():
            position += 1
            continue
        if character == "(":
            tokens.append(("lparen", character))
            position += 1
            continue
        if character == ")":
            tokens.append(("rparen", character))
            position += 1
            continue
        two_characters = marker[position : position + 2]
        if two_characters in {"==", "!=", "<=", ">="}:
            tokens.append(("op", two_characters))
            position += 2
            continue
        if character in {"<", ">"}:
            tokens.append(("op", character))
            position += 1
            continue
        if character in {"'", '"'}:
            end = marker.find(character, position + 1)
            if end == -1:
                raise ValueError(f"unterminated marker string: {marker!r}")
            tokens.append(("string", marker[position + 1 : end]))
            position = end + 1
            continue
        word_match = re.match(r"[A-Za-z_][A-Za-z0-9_]*", marker[position:])
        if word_match is not None:
            word = word_match.group(0)
            position += len(word)
            if word in {"and", "or", "not", "in"}:
                tokens.append(("word", word))
            else:
                tokens.append(("ident", word))
            continue
        raise ValueError(f"unsupported marker syntax: {marker!r}")
    return tokens


class _MarkerParser:
    def __init__(self, marker: str, tokens: list[tuple[str, str]]) -> None:
        self.marker = marker
        self.tokens = tokens
        self.position = 0

    def parse(self) -> bool:
        result = self._parse_or()
        if self.position != len(self.tokens):
            raise ValueError(f"unsupported marker syntax: {self.marker!r}")
        return result

    def _peek(self) -> tuple[str, str] | None:
        if self.position >= len(self.tokens):
            return None
        return self.tokens[self.position]

    def _peek_word(self, word: str) -> bool:
        token = self._peek()
        return token is not None and token == ("word", word)

    def _next(self) -> tuple[str, str]:
        token = self._peek()
        if token is None:
            raise ValueError(f"unexpected end of marker: {self.marker!r}")
        self.position += 1
        return token

    def _parse_or(self) -> bool:
        result = self._parse_and()
        while self._peek_word("or"):
            self.position += 1
            right = self._parse_and()
            result = result or right
        return result

    def _parse_and(self) -> bool:
        result = self._parse_not()
        while self._peek_word("and"):
            self.position += 1
            right = self._parse_not()
            result = result and right
        return result

    def _parse_not(self) -> bool:
        if self._peek_word("not"):
            self.position += 1
            return not self._parse_not()
        token = self._peek()
        if token is not None and token[0] == "lparen":
            self.position += 1
            result = self._parse_or()
            closing = self._next()
            if closing[0] != "rparen":
                raise ValueError(f"unbalanced marker parentheses: {self.marker!r}")
            return result
        return self._parse_comparison()

    def _parse_comparison(self) -> bool:
        left = self._parse_operand()
        operator = self._read_operator()
        if operator is None:
            raise ValueError(f"unsupported marker comparison: {self.marker!r}")
        right = self._parse_operand()
        return _compare_marker_values(left, operator, right)

    def _parse_operand(self) -> str:
        token = self._next()
        kind, value = token
        if kind == "string":
            return value
        if kind == "ident":
            if value not in SERVER_TARGET:
                raise ValueError(f"unknown marker variable {value!r}: {self.marker!r}")
            return SERVER_TARGET[value]
        raise ValueError(f"unsupported marker operand: {self.marker!r}")

    def _read_operator(self) -> str | None:
        token = self._peek()
        if token is None:
            return None
        if token[0] == "op":
            self.position += 1
            return token[1]
        if token == ("word", "in"):
            self.position += 1
            return "in"
        if token == ("word", "not"):
            next_token = (
                self.tokens[self.position + 1]
                if self.position + 1 < len(self.tokens)
                else None
            )
            if next_token == ("word", "in"):
                self.position += 2
                return "not in"
        return None


def _marker_matches(marker: object) -> bool:
    if marker is None:
        return True
    if not isinstance(marker, str):
        raise TypeError(f"marker must be a string, got {type(marker).__name__}")
    if not marker.strip():
        return True
    tokens = _tokenize_marker(marker)
    return _MarkerParser(marker, tokens).parse()


def _enqueue_dependency(
    dependency: object, pending: list[tuple[str, str | None]]
) -> None:
    if not isinstance(dependency, dict):
        raise TypeError("uv.lock dependency entry must be an object")
    if not _marker_matches(dependency.get("marker")):
        return
    name = dependency.get("name")
    if not isinstance(name, str) or not name:
        raise ValueError("uv.lock dependency entry is missing a name")
    pending.append((name, None))
    extras = dependency.get("extra", [])
    if isinstance(extras, str):
        extras = [extras]
    if not isinstance(extras, list):
        raise TypeError(f"dependency extras for {name!r} must be a list")
    for extra in extras:
        if not isinstance(extra, str) or not extra:
            raise ValueError(f"dependency extra for {name!r} must be a string")
        pending.append((name, extra))


def compute_runtime_closure(lock_path: str | Path) -> set[str]:
    """Return the reachable third-party runtime package names from uv.lock.

    Traversal starts at [manifest].members, follows [package].dependencies and
    requested [package.optional-dependencies] extras, and never follows
    [package.dev-dependencies]. Markers are evaluated against SERVER_TARGET.
    """
    lock = _load_lock(lock_path)
    packages = _packages_by_name(lock)
    manifest = lock.get("manifest")
    if not isinstance(manifest, dict):
        raise TypeError("uv.lock is missing [manifest]")
    members = manifest.get("members")
    if not isinstance(members, list) or not all(isinstance(m, str) for m in members):
        raise ValueError("uv.lock [manifest].members must be a list of names")

    pending: list[tuple[str, str | None]] = [(member, None) for member in members]
    visited: set[str] = set()
    processed_extras: dict[str, set[str]] = {}

    while pending:
        name, extra = pending.pop()
        package = packages.get(name)
        if package is None:
            raise ValueError(f"uv.lock is missing package {name!r}")
        if extra is not None:
            done = processed_extras.setdefault(name, set())
            if extra in done:
                continue
            done.add(extra)
            optional_dependencies = package.get("optional-dependencies", {})
            if not isinstance(optional_dependencies, dict):
                raise ValueError(
                    f"optional-dependencies for {name!r} must be an object"
                )
            dependencies = optional_dependencies.get(extra)
            if dependencies is None:
                raise ValueError(f"uv.lock is missing extra {name}[{extra}]")
            if not isinstance(dependencies, list):
                raise ValueError(f"extra {name}[{extra}] must be a list")
            for dependency in dependencies:
                _enqueue_dependency(dependency, pending)
            continue
        if name in visited:
            continue
        visited.add(name)
        dependencies = package.get("dependencies", [])
        if dependencies is None:
            dependencies = []
        if not isinstance(dependencies, list):
            raise TypeError(f"dependencies for {name!r} must be a list")
        for dependency in dependencies:
            _enqueue_dependency(dependency, pending)

    return {name for name in visited if _is_registry_package(packages[name])}


def _canonical_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _license_source_distribution(
    dist: importlib.metadata.Distribution,
) -> importlib.metadata.Distribution:
    metadata = dist.metadata
    name = metadata.get("Name") if metadata is not None else None
    if name is not None and _canonical_name(name) == "fastmcp-slim":
        return importlib.metadata.distribution("fastmcp")
    return dist


def _candidate_license_relative_paths(
    dist: importlib.metadata.Distribution,
) -> list[str]:
    files = dist.files
    candidates: list[str] = []
    if files is not None:
        for file_path in files:
            relative = str(file_path).replace("\\", "/")
            parts = relative.split("/")
            if len(parts) < 2 or not parts[0].lower().endswith(".dist-info"):
                continue
            if len(parts) >= 3 and parts[1].lower() == "licenses":
                basename = parts[-1].upper()
                if basename.startswith(("AUTHORS", "README", "NOTICE")):
                    continue
                candidates.append(relative)
                continue
            if len(parts) == 2:
                basename = parts[1].upper()
                if basename.startswith(("LICENSE", "LICENCE", "COPYING")):
                    candidates.append(relative)
        return sorted(set(candidates))

    # Fallback for distributions that do not expose RECORD file lists.
    dist_path = getattr(dist, "_path", None)
    if dist_path is None:
        return []
    dist_info = Path(dist_path)
    if not dist_info.is_dir():
        return []
    for file_path in dist_info.rglob("*"):
        if not file_path.is_file():
            continue
        relative = file_path.relative_to(dist_info.parent).as_posix()
        parts = relative.split("/")
        if len(parts) >= 3 and parts[1].lower() == "licenses":
            basename = parts[-1].upper()
            if basename.startswith(("AUTHORS", "README", "NOTICE")):
                continue
            candidates.append(relative)
        elif len(parts) == 2:
            basename = parts[1].upper()
            if basename.startswith(("LICENSE", "LICENCE", "COPYING")):
                candidates.append(relative)
    return sorted(set(candidates))


def select_license_files(dist: importlib.metadata.Distribution) -> list[Path]:
    """Select license files for a distribution, sorted by POSIX path."""
    source_dist = _license_source_distribution(dist)
    relative_paths = _candidate_license_relative_paths(source_dist)
    paths: list[Path] = []
    for relative in relative_paths:
        located = Path(source_dist.locate_file(relative))
        if located.is_file():
            paths.append(located)
    if not paths:
        name = source_dist.metadata.get("Name", "<unknown>")
        raise ValueError(f"no license files found for distribution {name!r}")
    return paths


def package_text_bytes(dist: importlib.metadata.Distribution) -> bytes:
    """Return the distinct license file bytes joined with a blank line."""
    chunks: list[bytes] = []
    seen_hashes: set[str] = set()
    for path in select_license_files(dist):
        content = path.read_bytes()
        digest = hashlib.sha256(content).hexdigest()
        if digest in seen_hashes:
            continue
        seen_hashes.add(digest)
        chunks.append(content)
    if not chunks:
        raise ValueError("license files are empty")
    return b"\n\n".join(chunks)


def _is_email_segment(value: str) -> bool:
    stripped = value.strip()
    return (
        stripped == value
        and "@" in stripped
        and not any(character.isspace() for character in stripped)
    )


def _normalize_text(value: str) -> str:
    text = _ANGLE_SEGMENT.sub(
        lambda match: match.group(0) if _is_email_segment(match.group(1)) else "",
        value.strip(),
    )
    text = _WHITESPACE.sub(" ", text).strip()
    return _SPACE_BEFORE_PUNCTUATION.sub(r"\1", text)


def _ensure_safe_text(value: str, label: str) -> str:
    if not value or value != value.strip():
        raise ValueError(f"{label}: must not be empty or have surrounding whitespace")
    if (
        _HTML_TAG.search(value)
        or _HTML_DECLARATION.search(value)
        or _JAVASCRIPT_SCHEME.search(value)
    ):
        raise ValueError(f"{label}: contains HTML, script, or javascript: text")
    return value


def _resolve_license(name: str, metadata: importlib.metadata.PackageMetadata) -> str:
    expression = metadata.get("License-Expression")
    if expression is not None and expression.strip():
        candidate = expression.strip()
    else:
        header = (metadata.get("License") or "").strip()
        if (
            header
            and header not in _NON_SPDX_LICENSE_HEADERS
            and _SPDX_LIKE.fullmatch(header)
        ):
            candidate = header
        elif name in LICENSE_OVERRIDES:
            candidate = LICENSE_OVERRIDES[name]
        else:
            raise ValueError(f"no SPDX license identifier found for {name!r}")
    if not _SPDX_LIKE.fullmatch(candidate):
        raise ValueError(
            f"license identifier for {name!r} is not SPDX-like: {candidate!r}"
        )
    return candidate


def _copyright_lines(dist: importlib.metadata.Distribution) -> list[str]:
    lines: list[str] = []
    seen_hashes: set[str] = set()
    for path in select_license_files(dist):
        content = path.read_bytes()
        digest = hashlib.sha256(content).hexdigest()
        if digest in seen_hashes:
            continue
        seen_hashes.add(digest)
        decoded = content.decode("utf-8", errors="replace")
        for raw_line in decoded.splitlines():
            line = raw_line.strip()
            if not _COPYRIGHT_LINE.match(line):
                continue
            lowered = line.lower()
            if any(marker.lower() in lowered for marker in _COPYRIGHT_PLACEHOLDERS):
                continue
            normalized = _normalize_text(line)
            if normalized:
                lines.append(normalized)
    return lines


def _fallback_copyright_detail(
    name: str, metadata: importlib.metadata.PackageMetadata
) -> str:
    for field in ("Author", "Author-email", "Maintainer", "Maintainer-email"):
        value = metadata.get(field)
        if value is None:
            continue
        normalized = _normalize_text(value)
        if normalized:
            return _ensure_safe_text(
                f"METADATA {field}: {normalized}",
                f"{name} copyright detail",
            )
    raise ValueError(f"no copyright notice or author metadata found for {name!r}")


def _resolve_copyright(
    name: str, dist: importlib.metadata.Distribution
) -> tuple[str, str | None]:
    lines = _copyright_lines(dist)
    if not lines:
        return "", _fallback_copyright_detail(name, dist.metadata)
    unique: list[str] = []
    seen: set[str] = set()
    for line in lines:
        key = line.lower()
        if key in seen:
            continue
        seen.add(key)
        unique.append(line)
    return _ensure_safe_text("; ".join(unique), f"{name} copyright"), None


def _normalize_github_repo_url(raw: str) -> str | None:
    value = raw.strip()
    if not value:
        return None
    try:
        parsed = urlsplit(value)
    except ValueError:
        return None
    if parsed.scheme != "https":
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    try:
        if parsed.port is not None:
            return None
    except ValueError:
        return None
    if (parsed.hostname or "").lower() != "github.com":
        return None
    segments = [segment for segment in parsed.path.split("/") if segment]
    if len(segments) < 2:
        return None
    owner = segments[0]
    repo = segments[1]
    if repo.lower().endswith(".git"):
        repo = repo[:-4]
    if not owner or not repo:
        return None
    if owner.lower() in _GITHUB_RESERVED_OWNERS:
        return None
    if not _GITHUB_NAME.fullmatch(owner) or not _GITHUB_NAME.fullmatch(repo):
        return None
    if owner in {".", ".."} or repo in {".", ".."}:
        return None
    return f"https://github.com/{owner}/{repo}"


def _source_url_candidates(
    metadata: importlib.metadata.PackageMetadata,
) -> list[str]:
    candidates: list[tuple[int, int, str]] = []
    order = 0
    home_page = metadata.get("Home-page")
    if home_page:
        candidates.append((0, order, home_page))
        order += 1
    for project_url in metadata.get_all("Project-URL") or []:
        label, separator, url = project_url.partition(",")
        if separator:
            label = label.strip().lower()
            url = url.strip()
        else:
            label = ""
            url = project_url.strip()
        priority = 0 if label in _PREFERRED_URL_LABELS else 1
        candidates.append((priority, order, url))
        order += 1
    candidates.sort(key=lambda item: (item[0], item[1]))
    return [url for _, _, url in candidates]


def _resolve_source_url(name: str, metadata: importlib.metadata.PackageMetadata) -> str:
    override = SOURCE_URL_OVERRIDES.get(name)
    if override is not None:
        normalized_override = _normalize_github_repo_url(override)
        if normalized_override != override:
            raise ValueError(f"invalid source URL override for {name!r}: {override!r}")
        return override
    for candidate in _source_url_candidates(metadata):
        normalized = _normalize_github_repo_url(candidate)
        if normalized is not None:
            return normalized
    raise ValueError(f"no verified GitHub source URL found for {name!r}")


def _installed_distribution(
    name: str, expected_version: str
) -> importlib.metadata.Distribution:
    try:
        dist = importlib.metadata.distribution(name)
    except importlib.metadata.PackageNotFoundError as error:
        raise ValueError(f"distribution {name!r} is not installed") from error
    if dist.version != expected_version:
        raise ValueError(
            f"installed {name} version {dist.version!r} does not match "
            f"uv.lock version {expected_version!r}"
        )
    return dist


def _ts_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _camel_identifier(text_id: str) -> str:
    parts = [part for part in re.split(r"[^A-Za-z0-9]+", text_id) if part]
    if not parts:
        raise ValueError(f"cannot build identifier for {text_id!r}")
    identifier = parts[0].lower() + "".join(
        part[:1].upper() + part[1:] for part in parts[1:]
    )
    if identifier[0].isdigit():
        identifier = f"text{identifier}"
    return identifier


def _render_entries(entries: list[dict[str, str]]) -> str:
    lines = [
        'import { t } from "../../i18n/store.ts";',
        'import type { LicenseEntry } from "../types.ts";',
        "",
        "function noCopyrightNotice(detail: string): string {",
        '  return t("licenses.copyright.noneWithDetail", { detail });',
        "}",
        "",
        "// Generated by apps/web/scripts/extract-server-licenses.py from uv.lock and",
        "// installed distribution metadata. Do not edit by hand.",
        "export const SERVER_RUNTIME_ENTRIES: readonly LicenseEntry[] = Object.freeze([",
    ]
    field_order = (
        "id",
        "category",
        "name",
        "version",
        "license",
        "copyright",
        "licenseTextId",
        "sourceUrl",
        "notes",
    )
    for entry in entries:
        lines.append("  Object.freeze({")
        for field in field_order:
            if field == "copyright" and "copyrightDetail" in entry:
                detail = _ts_string(entry["copyrightDetail"])
                lines.append("    get copyright() {")
                lines.append(f"      return noCopyrightNotice({detail});")
                lines.append("    },")
                continue
            if field not in entry:
                continue
            lines.append(f"    {field}: {_ts_string(entry[field])},")
        lines.append("  }),")
    lines.append("]);")
    return "\n".join(lines) + "\n"


def _render_server_texts(text_ids: list[str]) -> str:
    identifiers: dict[str, str] = {}
    used_identifiers: set[str] = set()
    for text_id in sorted(text_ids):
        identifier = _camel_identifier(text_id)
        if identifier in used_identifiers:
            raise ValueError(f"duplicate TypeScript identifier {identifier!r}")
        used_identifiers.add(identifier)
        identifiers[text_id] = identifier
    lines: list[str] = []
    for text_id in sorted(text_ids):
        lines.append(
            f'import {identifiers[text_id]} from "./texts/server/{text_id}.txt?raw";'
        )
    if lines:
        lines.append("")
    lines.append(
        "export const SERVER_LICENSE_TEXTS: Readonly<Record<string, string>> = "
        "Object.freeze({"
    )
    for text_id in sorted(text_ids):
        lines.append(f"  {_ts_string(text_id)}: {identifiers[text_id]},")
    lines.append("});")
    return "\n".join(lines) + "\n"


def _write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as output:
        output.write(content)


def _write_bytes(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def generate() -> dict[str, int]:
    """Generate server-runtime entries and license texts."""
    repo_root = Path(__file__).resolve().parents[3]
    lock_path = repo_root / "uv.lock"
    license_dir = repo_root / "apps" / "web" / "src" / "licenses"
    texts_dir = license_dir / "texts"
    server_texts_dir = texts_dir / "server"

    lock = _load_lock(lock_path)
    packages = _packages_by_name(lock)
    closure = compute_runtime_closure(lock_path)
    all_registry = {
        name for name, package in packages.items() if _is_registry_package(package)
    }
    excluded = all_registry - closure
    if excluded != set(EXPECTED_EXCLUDED):
        raise ValueError(
            "unexpected excluded package set: "
            f"expected {sorted(EXPECTED_EXCLUDED)!r}, got {sorted(excluded)!r}"
        )

    existing_text_ids: dict[str, str] = {}
    for text_path in sorted(texts_dir.glob("*.txt")):
        if not text_path.is_file():
            continue
        digest = hashlib.sha256(text_path.read_bytes()).hexdigest()
        existing_text_ids.setdefault(digest, text_path.stem)

    generated_text_ids: dict[str, str] = {}
    server_texts: dict[str, bytes] = {}
    entries: list[dict[str, str]] = []
    reused_texts = 0

    for name in sorted(closure):
        lock_package = packages[name]
        version = lock_package.get("version")
        if not isinstance(version, str) or not version:
            raise ValueError(f"uv.lock package {name!r} is missing a version")
        dist = _installed_distribution(name, version)
        license_id = _resolve_license(name, dist.metadata)
        copyright_text, copyright_detail = _resolve_copyright(name, dist)
        source_url = _resolve_source_url(name, dist.metadata)
        text_bytes = package_text_bytes(dist)
        digest = hashlib.sha256(text_bytes).hexdigest()

        if digest in existing_text_ids:
            license_text_id = existing_text_ids[digest]
            reused_texts += 1
        elif digest in generated_text_ids:
            license_text_id = generated_text_ids[digest]
            reused_texts += 1
        else:
            license_text_id = f"server-{name}"
            generated_text_ids[digest] = license_text_id
            server_texts[license_text_id] = text_bytes

        entry = {
            "id": f"server-{name}",
            "category": "server-runtime",
            "name": name,
            "version": version,
            "license": license_id,
            "copyright": copyright_text,
            "licenseTextId": license_text_id,
            "sourceUrl": source_url,
        }
        if copyright_detail is not None:
            entry["copyrightDetail"] = copyright_detail
        if name == "fastmcp-slim":
            entry["notes"] = _FASTMCP_SLIM_NOTE
        entries.append(entry)

    server_texts_dir.mkdir(parents=True, exist_ok=True)
    desired_server_texts = set(server_texts)
    for text_path in server_texts_dir.glob("*.txt"):
        if text_path.is_file() and text_path.stem not in desired_server_texts:
            text_path.unlink()
    for text_id, content in sorted(server_texts.items()):
        _write_bytes(server_texts_dir / f"{text_id}.txt", content)

    _write_text(
        license_dir / "entries" / "serverRuntime.ts",
        _render_entries(entries),
    )
    _write_text(
        license_dir / "serverTexts.ts",
        _render_server_texts(sorted(server_texts)),
    )

    return {
        "entries": len(entries),
        "newTexts": len(server_texts),
        "reusedTexts": reused_texts,
        "excluded": len(excluded),
    }


def main() -> None:
    result = generate()
    print(f"Generated {result['entries']} server-runtime entries.")
    print(
        f"Server license texts: {result['newTexts']} new, "
        f"{result['reusedTexts']} reused."
    )
    print(f"Excluded packages: {result['excluded']}.")


if __name__ == "__main__":
    main()
