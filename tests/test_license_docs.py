"""Root license text and README license/notice link checks (issue #338)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
LICENSE = REPO_ROOT / "LICENSE"
VENDOR_LICENSE = REPO_ROOT / "vendor" / "langcore-live2d-studio" / "LICENSE"
READMES = (REPO_ROOT / "README.md", REPO_ROOT / "README-KR.md")

REQUIRED_AGPL_MARKERS = (
    "GNU AFFERO GENERAL PUBLIC LICENSE",
    "Version 3, 19 November 2007",
    "13. Remote Network Interaction",
    "END OF TERMS AND CONDITIONS",
)

FENCED_CODE = re.compile(r"```.*?```", re.DOTALL)
MD_LINK = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
HTML_ATTR = re.compile(r"""(?:src|srcset|href)\s*=\s*["']([^"']+)["']""")


def _read_normalized(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _relative_links(markdown: str) -> list[str]:
    text = FENCED_CODE.sub("", markdown)
    raw = [match.group(1) for match in MD_LINK.finditer(text)]
    raw.extend(match.group(1) for match in HTML_ATTR.finditer(text))
    links: list[str] = []
    for item in raw:
        target = item.strip().split()[0].strip("<>")
        if not target or target.startswith(("#", "http://", "https://", "mailto:")):
            continue
        target = target.split("#", 1)[0]
        if target:
            links.append(target)
    return links


def _link_resolves(target: str) -> bool:
    candidate = (REPO_ROOT / target).resolve()
    return candidate.is_file() or candidate.is_dir()


def test_root_license_contains_full_agpl_text() -> None:
    text = _read_normalized(LICENSE)
    for marker in REQUIRED_AGPL_MARKERS:
        assert marker in text, f"missing AGPL marker: {marker}"


def test_root_license_matches_vendor_license() -> None:
    assert VENDOR_LICENSE.is_file(), (
        "Initialize submodules with: git submodule update --init --recursive"
    )
    assert _read_normalized(LICENSE) == _read_normalized(VENDOR_LICENSE)


@pytest.mark.parametrize("readme", READMES, ids=lambda path: path.name)
def test_readme_relative_links_resolve(readme: Path) -> None:
    links = _relative_links(readme.read_text(encoding="utf-8"))
    broken = [target for target in links if not _link_resolves(target)]
    assert not broken, f"{readme.name} has broken relative links: {broken}"


@pytest.mark.parametrize("readme", READMES, ids=lambda path: path.name)
def test_readme_license_notices(readme: Path) -> None:
    text = readme.read_text(encoding="utf-8")
    links = _relative_links(text)
    assert "LICENSE" in links
    assert "vendor/ASSET_MANIFEST.md" in links
    assert "docs/srs/references.md" in links
    assert "AGPL-3.0" in text
    assert "Corresponding Source" in text


def test_readme_kr_uses_korean_corresponding_source_notice() -> None:
    text = (REPO_ROOT / "README-KR.md").read_text(encoding="utf-8")
    assert "대응 소스" in text
