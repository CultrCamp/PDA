"""OOXML (docx/xlsx/pptx) archive inspection and text extraction.

ZIP entries are checked before decompression for path traversal, symlinks,
special files, encryption, expansion limits and unsafe active content.
"""

from __future__ import annotations

import re
import stat
import zipfile
from io import BytesIO
from xml.etree import ElementTree

from pda_attachments.formats import DOCX_MIME, PPTX_MIME, XLSX_MIME
from pda_attachments.model import AttachmentError, AttachmentLimits
from pda_attachments.text import clean_text

_BLOCKED_SEGMENTS = frozenset({"activex", "embeddings", "externallinks", "customui"})
_BLOCKED_NAMES = frozenset({"vbaproject.bin", "vbadata.xml"})
_BLOCKED_SUFFIXES = frozenset(
    {
        ".exe",
        ".dll",
        ".com",
        ".scr",
        ".msi",
        ".bat",
        ".cmd",
        ".ps1",
        ".vbs",
        ".vbe",
        ".js",
        ".jse",
        ".jar",
        ".hta",
        ".lnk",
        ".sh",
        ".py",
        ".rb",
        ".pl",
        ".php",
    }
)
_OOXML_MARKERS = {
    DOCX_MIME: ("word/document.xml",),
    XLSX_MIME: ("xl/workbook.xml",),
    PPTX_MIME: ("ppt/presentation.xml",),
}
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_SLIDE_NUMBER = re.compile(r"(\d+)\.xml$")
_MAX_SHEET_ROWS = 2_000


def _check_entry_name(name: str) -> None:
    if not name or "\x00" in name or "\\" in name:
        raise AttachmentError("archive_unsafe")
    if name.startswith("/") or (len(name) >= 2 and name[1] == ":"):
        raise AttachmentError("archive_unsafe")
    segments = name[:-1].split("/") if name.endswith("/") else name.split("/")
    for segment in segments:
        if segment in ("", ".", "..") or segment != segment.strip():
            raise AttachmentError("archive_unsafe")


def _check_active_content(name: str) -> None:
    lowered = name.lower()
    segments = lowered.split("/")
    if any(segment in _BLOCKED_SEGMENTS for segment in segments):
        raise AttachmentError("active_content")
    if segments[-1] in _BLOCKED_NAMES:
        raise AttachmentError("active_content")
    if any(segments[-1].endswith(suffix) for suffix in _BLOCKED_SUFFIXES):
        raise AttachmentError("active_content")


def _check_entry_type(info: zipfile.ZipInfo) -> None:
    mode = (info.external_attr >> 16) & 0xFFFF
    if mode == 0:
        return
    file_type = stat.S_IFMT(mode)
    if file_type == stat.S_IFLNK:
        raise AttachmentError("archive_unsafe")
    if file_type not in (0, stat.S_IFREG, stat.S_IFDIR):
        raise AttachmentError("archive_unsafe")


def _is_parsed_entry(kind_mime: str, name: str) -> bool:
    lowered = name.lower()
    if lowered in ("[content_types].xml",):
        return True
    if kind_mime == DOCX_MIME:
        return lowered == "word/document.xml"
    if kind_mime == XLSX_MIME:
        return lowered in ("xl/workbook.xml", "xl/sharedstrings.xml") or (
            lowered.startswith("xl/worksheets/sheet") and lowered.endswith(".xml")
        )
    return lowered == "ppt/presentation.xml" or (
        lowered.startswith("ppt/slides/slide") and lowered.endswith(".xml")
    )


def read_entries(data: bytes, mime: str, limits: AttachmentLimits) -> dict[str, bytes]:
    """Validate the OOXML ZIP container and return only the entries we parse."""
    if mime not in _OOXML_MARKERS:
        raise AttachmentError("unsupported_type", status=415)
    try:
        archive = zipfile.ZipFile(BytesIO(data))
    except zipfile.BadZipFile, ValueError:
        raise AttachmentError("parse_failed") from None
    with archive:
        infos = archive.infolist()
        if len(infos) > limits.max_zip_entries:
            raise AttachmentError("archive_bomb")
        declared_total = 0
        selected: list[zipfile.ZipInfo] = []
        for info in infos:
            name = info.filename
            _check_entry_name(name)
            _check_active_content(name)
            if info.flag_bits & 0x1:
                raise AttachmentError("archive_unsafe")
            _check_entry_type(info)
            if info.is_dir():
                continue
            if info.file_size < 0 or info.compress_size < 0:
                raise AttachmentError("archive_unsafe")
            declared_total += info.file_size
            if declared_total > limits.max_zip_uncompressed_bytes:
                raise AttachmentError("archive_bomb")
            if info.file_size > 0 and info.compress_size == 0:
                raise AttachmentError("archive_bomb")
            if (
                info.compress_size > 0
                and info.file_size > info.compress_size * limits.max_compression_ratio
            ):
                raise AttachmentError("archive_bomb")
            if _is_parsed_entry(mime, name):
                selected.append(info)

        entries: dict[str, bytes] = {}
        budget = limits.max_zip_uncompressed_bytes
        for info in selected:
            name = info.filename
            try:
                with archive.open(info) as handle:
                    content = handle.read(info.file_size + 1)
            except (
                zipfile.BadZipFile,
                zipfile.LargeZipFile,
                NotImplementedError,
                RuntimeError,
                OSError,
                ValueError,
            ):
                raise AttachmentError("parse_failed") from None
            if len(content) > info.file_size:
                raise AttachmentError("archive_unsafe")
            budget -= len(content)
            if budget < 0:
                raise AttachmentError("archive_bomb")
            entries[name.lower()] = content
    return entries


def _decode_xml(data: bytes, limits: AttachmentLimits) -> str:
    if len(data) > limits.max_xml_bytes:
        raise AttachmentError("archive_bomb")
    try:
        if data.startswith((b"\xff\xfe", b"\xfe\xff")):
            text = data.decode("utf-16")
        else:
            text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise AttachmentError("parse_failed") from None
    lowered = text.lower()
    if "<!doctype" in lowered or "<!entity" in lowered:
        raise AttachmentError("archive_unsafe")
    return text


def _parse_xml(data: bytes, limits: AttachmentLimits) -> ElementTree.Element:
    text = _decode_xml(data, limits)
    try:
        return ElementTree.fromstring(text)
    except ElementTree.ParseError:
        raise AttachmentError("parse_failed") from None


def _require(entries: dict[str, bytes], mime: str) -> None:
    for marker in _OOXML_MARKERS[mime]:
        if marker not in entries:
            raise AttachmentError("type_mismatch", status=415)


def _natural_key(name: str) -> tuple[int, str]:
    match = _SLIDE_NUMBER.search(name)
    return (int(match.group(1)) if match else 0, name)


def parse_office(data: bytes, mime: str, limits: AttachmentLimits) -> str:
    entries = read_entries(data, mime, limits)
    _require(entries, mime)
    if mime == DOCX_MIME:
        text = _docx_text(entries["word/document.xml"], limits)
    elif mime == XLSX_MIME:
        text = _xlsx_text(entries, limits)
    else:
        text = _pptx_text(entries, limits)
    return clean_text(text, limits.max_extracted_chars)


def _docx_text(xml: bytes, limits: AttachmentLimits) -> str:
    root = _parse_xml(xml, limits)
    lines: list[str] = []
    for paragraph in root.iter(_W + "p"):
        pieces: list[str] = []
        for node in paragraph.iter():
            if node.tag == _W + "t" and node.text:
                pieces.append(node.text)
            elif node.tag == _W + "tab":
                pieces.append("\t")
            elif node.tag == _W + "br":
                pieces.append("\n")
        lines.append("".join(pieces))
    return "\n".join(lines)


def _shared_strings(entries: dict[str, bytes], limits: AttachmentLimits) -> list[str]:
    raw = entries.get("xl/sharedstrings.xml")
    if raw is None:
        return []
    root = _parse_xml(raw, limits)
    values: list[str] = []
    for item in root.iter(_S + "si"):
        values.append("".join(node.text or "" for node in item.iter(_S + "t")))
    return values


def _xlsx_text(entries: dict[str, bytes], limits: AttachmentLimits) -> str:
    shared = _shared_strings(entries, limits)
    sheets = sorted(
        (
            name
            for name in entries
            if name.startswith("xl/worksheets/sheet") and name.endswith(".xml")
        ),
        key=_natural_key,
    )
    sections: list[str] = []
    for name in sheets:
        root = _parse_xml(entries[name], limits)
        rows: list[str] = []
        for row in root.iter(_S + "row"):
            cells: list[str] = []
            for cell in row.findall(_S + "c"):
                cell_type = cell.get("t")
                if cell_type == "inlineStr":
                    inline = cell.find(_S + "is")
                    value = (
                        "".join(node.text or "" for node in inline.iter(_S + "t"))
                        if inline is not None
                        else ""
                    )
                else:
                    node = cell.find(_S + "v")
                    raw_value = node.text if node is not None and node.text else ""
                    if cell_type == "s":
                        try:
                            index = int(raw_value)
                        except ValueError:
                            raise AttachmentError("parse_failed") from None
                        value = shared[index] if 0 <= index < len(shared) else ""
                    else:
                        value = raw_value
                cells.append(value)
            rows.append("\t".join(cells))
            if len(rows) >= _MAX_SHEET_ROWS:
                break
        label = name.rsplit("/", 1)[-1].removesuffix(".xml")
        sections.append(f"[{label}]\n" + "\n".join(rows))
    return "\n".join(sections)


def _pptx_text(entries: dict[str, bytes], limits: AttachmentLimits) -> str:
    slides = sorted(
        (
            name
            for name in entries
            if name.startswith("ppt/slides/slide") and name.endswith(".xml")
        ),
        key=_natural_key,
    )
    sections: list[str] = []
    for number, name in enumerate(slides, start=1):
        root = _parse_xml(entries[name], limits)
        pieces = [node.text for node in root.iter(_A + "t") if node.text]
        sections.append(f"[Slide {number}]\n" + "\n".join(pieces))
    return "\n".join(sections)
