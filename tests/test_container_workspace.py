import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _workspace_members() -> list[str]:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return list(data["tool"]["uv"]["workspace"]["members"])


def _stages(text: str) -> list[tuple[str | None, list[str]]]:
    stages: list[tuple[str | None, list[str]]] = []
    name: str | None = None
    lines: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if line.upper().startswith("FROM "):
            if lines:
                stages.append((name, lines))
            match = re.search(r"\bAS\s+(\S+)\s*$", line, re.IGNORECASE)
            name = match.group(1).lower() if match else None
            lines = []
        else:
            lines.append(line)
    if lines:
        stages.append((name, lines))
    return stages


def _copied_paths(lines: list[str]) -> list[str]:
    copied: list[str] = []
    for line in lines:
        if not line.upper().startswith("COPY "):
            continue
        parts = [part for part in line.split()[1:] if not part.startswith("--")]
        copied.extend(source.rstrip("/") for source in parts[:-1])
    return copied


def _lines_up_to_uv_sync(lines: list[str], label: str) -> list[str]:
    for index, line in enumerate(lines):
        if "uv sync" in line:
            return lines[: index + 1]
    raise AssertionError(f"{label}: uv sync instruction not found")


def _assert_members_copied(members: list[str], lines: list[str], label: str) -> None:
    copied = _copied_paths(lines)
    for member in members:
        assert any(
            member == source or member.startswith(f"{source}/") for source in copied
        ), f"{label}: workspace member {member} is not copied into the image"


def test_containerfile_copies_workspace_members_before_sync_and_into_runtime():
    members = _workspace_members()
    stages = {
        name: lines
        for name, lines in _stages((ROOT / "Containerfile").read_text(encoding="utf-8"))
        if name is not None
    }
    builder = _lines_up_to_uv_sync(stages["builder"], "Containerfile builder")
    _assert_members_copied(members, builder, "Containerfile builder")
    _assert_members_copied(members, stages["runtime"], "Containerfile runtime")


def test_chat_smoke_dockerfile_copies_workspace_members_before_sync():
    members = _workspace_members()
    text = (ROOT / "deploy" / "chat-smoke.Dockerfile").read_text(encoding="utf-8")
    sync_stages = [
        _lines_up_to_uv_sync(lines, "chat-smoke Dockerfile")
        for _, lines in _stages(text)
        if any("uv sync" in line for line in lines)
    ]
    assert sync_stages, "chat-smoke Dockerfile: no stage runs uv sync"
    for lines in sync_stages:
        _assert_members_copied(members, lines, "chat-smoke Dockerfile")
