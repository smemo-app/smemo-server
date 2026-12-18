"""Dokument-Exporte für KI-Auswertungen: Markdown, Klartext, DOCX (Word) und PDF.

Bewusst **ohne Zusatz-Abhängigkeiten**:

* **DOCX** ist ein ZIP-Container mit OOXML (ISO/IEC 29500) – Word, LibreOffice
  und Pages öffnen die Datei direkt. Es wird nur ``zipfile`` benötigt.
* **PDF** wird mit den Base-14-Schriften (Helvetica/Helvetica-Bold) und
  WinAnsi-Kodierung direkt geschrieben – kein reportlab, kein Ghostscript.

Dadurch funktioniert der Export auch im schlanken, read-only Container.
"""

from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass
from typing import Any
from xml.sax.saxutils import escape as _xml_escape

from ..utils import human_duration, ms_to_timestamp


@dataclass(slots=True, frozen=True)
class DocumentFormat:
    key: str
    label: str
    extension: str
    media_type: str


DOCX_MEDIA_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)

DOCUMENT_FORMATS: dict[str, DocumentFormat] = {
    "markdown": DocumentFormat("markdown", "Markdown", "md", "text/markdown; charset=utf-8"),
    "text": DocumentFormat("text", "Klartext", "txt", "text/plain; charset=utf-8"),
    "docx": DocumentFormat("docx", "Word (DOCX)", "docx", DOCX_MEDIA_TYPE),
    "pdf": DocumentFormat("pdf", "PDF", "pdf", "application/pdf"),
}


@dataclass(slots=True)
class Block:
    """Eine Zeile des fertigen Dokuments (schon ohne Markdown-Zeichen)."""

    kind: str  # title | heading | meta | text | bullet | number | rule
    text: str = ""
    level: int = 1


_MARK_INLINE = re.compile(r"\*\*([^*]+)\*\*|`([^`]+)`|\*([^*]+)\*")
_CHECKBOX = re.compile(r"^\[( |x|X)\]\s+(.*)$")
_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_NUMBERED = re.compile(r"^(\d+)[.)]\s+(.*)$")


def strip_inline(text: str) -> str:
    """Entfernt einfache Markdown-Auszeichnungen für PDF/Klartext."""

    def _pick(match: re.Match[str]) -> str:
        return match.group(1) or match.group(2) or match.group(3) or ""

    return _MARK_INLINE.sub(_pick, text).strip()


def parse_markdown_blocks(text: str) -> list[Block]:
    """Wandelt LLM-Markdown in einfache Blöcke (Überschriften, Listen, Text)."""
    blocks: list[Block] = []
    for raw in str(text or "").splitlines():
        stripped = raw.strip()
        if not stripped:
            continue
        match = _HEADING.match(stripped)
        if match:
            blocks.append(Block("heading", strip_inline(match.group(2)), len(match.group(1))))
            continue
        if re.fullmatch(r"(-{3,}|\*{3,})", stripped):
            blocks.append(Block("rule"))
            continue
        if stripped.startswith("|"):
            cells = [cell.strip() for cell in stripped.strip("|").split("|")]
            if all(re.fullmatch(r":?-{2,}:?", cell) for cell in cells if cell):
                continue
            text_line = " · ".join(cell for cell in cells if cell)
            if text_line:
                blocks.append(Block("text", strip_inline(text_line)))
            continue
        match = re.match(r"^[-*]\s+(.*)$", stripped)
        if match:
            item = match.group(1)
            box = _CHECKBOX.match(item)
            if box:
                item = ("☑ " if box.group(1).lower() == "x" else "☐ ") + box.group(2)
            blocks.append(Block("bullet", strip_inline(item)))
            continue
        match = _NUMBERED.match(stripped)
        if match:
            blocks.append(Block("number", f"{match.group(1)}. {strip_inline(match.group(2))}"))
            continue
        blocks.append(Block("text", strip_inline(stripped)))
    return blocks


def _analysis_title(analysis: dict[str, Any]) -> str:
    return (
        str(analysis.get("title") or "").strip()
        or str(analysis.get("template_key") or "").strip()
        or "Auswertung"
    )


def analysis_blocks(session: dict[str, Any], analysis: dict[str, Any]) -> list[Block]:
    """Kopf (Metadaten) + Inhalt einer Auswertung als Blöcke."""
    blocks: list[Block] = [
        Block("title", str(session.get("title") or "Aufnahme")),
        Block("heading", _analysis_title(analysis), 1),
        Block(
            "meta",
            "Datum: " + str(session.get("created_at") or "")[:19].replace("T", " "),
        ),
        Block("meta", f"Dauer: {human_duration(session.get('duration_ms') or 0)}"),
        Block(
            "meta",
            "Provider: "
            + str(analysis.get("provider") or "–")
            + " · Modell: "
            + str(analysis.get("model") or "–"),
        ),
        Block("rule"),
    ]
    content = str(analysis.get("content") or "").strip()
    if not content:
        content = str(analysis.get("error") or "kein Inhalt").strip()
    blocks.extend(parse_markdown_blocks(content))
    return blocks


# --- Markdown / Klartext ----------------------------------------------------
def analysis_markdown(session: dict[str, Any], analysis: dict[str, Any]) -> str:
    title = str(session.get("title") or "Aufnahme")
    lines = [f"# {title} – {_analysis_title(analysis)}", ""]
    lines.append(
        "- **Datum:** " + str(session.get("created_at") or "")[:19].replace("T", " ")
    )
    lines.append(f"- **Dauer:** {human_duration(session.get('duration_ms') or 0)}")
    lines.append(f"- **Provider:** {analysis.get('provider') or '–'}")
    lines.append(f"- **Modell:** {analysis.get('model') or '–'}")
    lines.extend(["", "## Inhalt", ""])
    lines.append(str(analysis.get("content") or analysis.get("error") or "").strip())
    return "\n".join(lines).strip() + "\n"


def analysis_text(session: dict[str, Any], analysis: dict[str, Any]) -> str:
    lines = [
        str(session.get("title") or "Aufnahme"),
        _analysis_title(analysis),
        "Datum: " + str(session.get("created_at") or "")[:19].replace("T", " "),
        f"Dauer: {human_duration(session.get('duration_ms') or 0)}",
        f"Provider: {analysis.get('provider') or '–'} · Modell: {analysis.get('model') or '–'}",
        "-" * 60,
    ]
    content = str(analysis.get("content") or analysis.get("error") or "")
    for block in parse_markdown_blocks(content):
        if block.kind == "heading":
            lines.extend(["", block.text.upper(), ""])
        elif block.kind == "rule":
            lines.append("-" * 60)
        else:
            lines.append(block.text)
    return "\n".join(lines).strip() + "\n"


# --- DOCX (Word, OOXML) -----------------------------------------------------
_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
_OFFICE_DOC_REL = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"
)
_STYLES_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles"

_CONTENT_TYPES = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="{_CT_NS}">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
</Types>"""

_ROOT_RELS = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="{_PKG_REL_NS}">
<Relationship Id="rId1" Type="{_OFFICE_DOC_REL}" Target="word/document.xml"/>
</Relationships>"""

_DOC_RELS = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="{_PKG_REL_NS}">
<Relationship Id="rId1" Type="{_STYLES_REL}" Target="styles.xml"/>
</Relationships>"""

_STYLES = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="{_W_NS}">
<w:docDefaults><w:rPrDefault><w:rPr>
<w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri"/><w:sz w:val="22"/><w:color w:val="1F2933"/>
</w:rPr></w:rPrDefault><w:pPrDefault><w:pPr>
<w:spacing w:after="140" w:line="276" w:lineRule="auto"/>
</w:pPr></w:pPrDefault></w:docDefaults>
<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>
<w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/>
<w:basedOn w:val="Normal"/><w:pPr><w:spacing w:after="200" w:before="60"/></w:pPr>
<w:rPr><w:b/><w:sz w:val="40"/><w:color w:val="1F3A5F"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Meta"><w:name w:val="Meta"/>
<w:basedOn w:val="Normal"/><w:pPr><w:spacing w:after="40"/></w:pPr>
<w:rPr><w:color w:val="6B7280"/><w:sz w:val="18"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/>
<w:basedOn w:val="Normal"/><w:pPr><w:spacing w:before="320" w:after="120"/>
<w:outlineLvl w:val="0"/></w:pPr><w:rPr><w:b/><w:sz w:val="30"/><w:color w:val="2E5B9A"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/>
<w:basedOn w:val="Normal"/><w:pPr><w:spacing w:before="260" w:after="100"/>
<w:outlineLvl w:val="1"/></w:pPr><w:rPr><w:b/><w:sz w:val="26"/><w:color w:val="3A4A5F"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading3"><w:name w:val="heading 3"/>
<w:basedOn w:val="Normal"/><w:pPr><w:spacing w:before="200" w:after="80"/>
<w:outlineLvl w:val="2"/></w:pPr><w:rPr><w:b/><w:sz w:val="24"/><w:color w:val="4A5568"/></w:rPr></w:style>
</w:styles>"""


def _w_write(archive: zipfile.ZipFile, name: str, content: str) -> None:
    info = zipfile.ZipInfo(name, date_time=(2024, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    archive.writestr(info, content.encode("utf-8"))


def _w_paragraph(block: Block) -> str:
    style = ""
    indent = ""
    prefix = ""
    if block.kind == "title":
        style = '<w:pStyle w:val="Title"/>'
    elif block.kind == "heading":
        style = f'<w:pStyle w:val="Heading{min(3, max(1, block.level))}"/>'
    elif block.kind == "meta":
        style = '<w:pStyle w:val="Meta"/>'
    elif block.kind == "bullet":
        indent = '<w:ind w:left="360" w:hanging="180"/>'
        prefix = "• "
    elif block.kind == "number":
        indent = '<w:ind w:left="360" w:hanging="180"/>'
    properties = style + indent
    header = f"<w:pPr>{properties}</w:pPr>" if properties else ""
    text = _xml_escape(prefix + block.text)
    return f'<w:p>{header}<w:r><w:t xml:space="preserve">{text}</w:t></w:r></w:p>'


DOCX_RULE = (
    '<w:p><w:pPr><w:pBdr><w:bottom w:val="single" w:sz="6" w:space="1" '
    'w:color="C8CCD4"/></w:pBdr></w:pPr></w:p>'
)


def analysis_docx(session: dict[str, Any], analysis: dict[str, Any]) -> bytes:
    """Auswertung als Word-Dokument (DOCX/OOXML, ISO/IEC 29500)."""
    body: list[str] = []
    for block in analysis_blocks(session, analysis):
        body.append(DOCX_RULE if block.kind == "rule" else _w_paragraph(block))
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{_W_NS}" xmlns:r="{_R_NS}"><w:body>'
        + "".join(body)
        + '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
        '<w:pgMar w:top="1134" w:right="1134" w:bottom="1134" w:left="1134" '
        'w:header="708" w:footer="708" w:gutter="0"/></w:sectPr></w:body></w:document>'
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        _w_write(archive, "[Content_Types].xml", _CONTENT_TYPES)
        _w_write(archive, "_rels/.rels", _ROOT_RELS)
        _w_write(archive, "word/document.xml", document)
        _w_write(archive, "word/_rels/document.xml.rels", _DOC_RELS)
        _w_write(archive, "word/styles.xml", _STYLES)
    return buffer.getvalue()


# --- PDF (Base-14-Schriften, WinAnsi) --------------------------------------
_PAGE_WIDTH = 595.28  # A4 in Punkt
_PAGE_HEIGHT = 841.89
_MARGIN = 56.0

# Zeichenbreiten (1/1000 em) für ASCII 32..126, Helvetica (AFM).
_WIDTH_TABLE = " ".join(
    (
        "278 278 355 556 556 889 667 191 333 333",
        "389 584 278 333 278 278 556 556 556 556",
        "556 556 556 556 556 278 278 584 584 584",
        "556 1015 667 667 722 722 667 611 778 722",
        "278 500 667 556 833 722 778 667 778 722",
        "667 611 722 667 944 667 667 611 278 278",
        "278 469 556 333 556 556 500 556 556 278",
        "556 556 222 222 500 222 833 556 556 556",
        "556 333 500 278 556 500 722 500 500 500",
        "334 260 334 584",
    )
).split()
_HELVETICA_WIDTHS = {chr(32 + index): int(value) for index, value in enumerate(_WIDTH_TABLE)}


def _text_width(text: str, size: float, bold: bool = False) -> float:
    total = sum(_HELVETICA_WIDTHS.get(char, 556) for char in text)
    return total * size / 1000.0 * (1.04 if bold else 1.0)


def _wrap_pdf(text: str, size: float, bold: bool, max_width: float) -> list[str]:
    words = text.split()
    if not words:
        return [""]
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = word if not current else current + " " + word
        if not current or _text_width(candidate, size, bold) <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def _pdf_literal(text: str) -> str:
    """Text als PDF-String (WinAnsi-Kodierung, 1 Zeichen = 1 Byte)."""
    escaped: list[str] = []
    for byte in text.encode("cp1252", "replace"):
        if byte in (0x28, 0x29, 0x5C):  # ( ) \
            escaped.append("\\" + chr(byte))
        elif byte < 0x20 or byte == 0x7F:
            escaped.append(" ")
        else:
            escaped.append(chr(byte))
    return "".join(escaped)


def _pdf_from_blocks(blocks: list[Block]) -> bytes:
    """Rendert Dokument-Blöcke als PDF (A4, Helvetica, Farben, Seitenfuß)."""
    pages: list[list[str]] = []
    ops: list[str] = []
    y = _PAGE_HEIGHT - _MARGIN

    def flush() -> None:
        nonlocal ops, y
        pages.append(ops)
        ops = []
        y = _PAGE_HEIGHT - _MARGIN

    def write(
        text: str,
        size: float,
        bold: bool,
        *,
        color: tuple[float, float, float] = (0.12, 0.16, 0.21),
        x: float = _MARGIN,
        gap: float = 0.0,
    ) -> None:
        nonlocal y
        leading = size * 1.45
        red, green, blue = color
        for index, line in enumerate(_wrap_pdf(text, size, bold, _PAGE_WIDTH - _MARGIN - x)):
            if index == 0 and gap:
                y -= gap
            if y - leading < _MARGIN:
                flush()
            font = "F2" if bold else "F1"
            ops.append(f"{red:.3f} {green:.3f} {blue:.3f} rg")
            ops.append(
                f"BT /{font} {size:.1f} Tf 1 0 0 1 {x:.2f} {y:.2f} "
                f"Tm ({_pdf_literal(line)}) Tj ET"
            )
            y -= leading

    for block in blocks:
        if block.kind == "title":
            write(block.text, 20.0, True, color=(0.12, 0.23, 0.37))
            y -= 4
            ops.append("0.36 0.62 1.0 RG 1.2 w")
            ops.append(f"{_MARGIN:.2f} {y:.2f} m {_PAGE_WIDTH - _MARGIN:.2f} {y:.2f} l S")
            y -= 16
        elif block.kind == "heading":
            y -= 10
            write(
                block.text,
                14.0 if block.level <= 1 else 12.0,
                True,
                color=(0.18, 0.36, 0.60),
            )
            y -= 2
        elif block.kind == "meta":
            write(block.text, 9.5, False, color=(0.42, 0.45, 0.50))
        elif block.kind in {"bullet", "number"}:
            prefix = "\u2022  " if block.kind == "bullet" else ""
            write(prefix + block.text, 11.0, False, x=_MARGIN + 16)
        elif block.kind == "rule":
            if y - 16 < _MARGIN:
                flush()
            ops.append("0.82 0.84 0.86 RG 0.6 w")
            ops.append(f"{_MARGIN:.2f} {y:.2f} m {_PAGE_WIDTH - _MARGIN:.2f} {y:.2f} l S")
            y -= 16
        else:
            write(block.text, 11.0, False)
            y -= 2
    if ops or not pages:
        pages.append(ops)

    total = len(pages)
    for index, page in enumerate(pages):
        footer = f"Smemo \u00b7 Seite {index + 1} von {total}"
        page.append("0.50 0.53 0.56 rg")
        page.append(
            f"BT /F1 8 Tf 1 0 0 1 {_MARGIN:.2f} 30 Tm ({_pdf_literal(footer)}) Tj ET"
        )
    return _pdf_objects(["\n".join(page) for page in pages])


def analysis_pdf(session: dict[str, Any], analysis: dict[str, Any]) -> bytes:
    """Auswertung als PDF (A4, Helvetica, automatischer Seitenumbruch)."""
    return _pdf_from_blocks(analysis_blocks(session, analysis))


# --- Aufnahme/Transkript als Dokument ---------------------------------------
def _participants(segments: list[dict[str, Any]]) -> str:
    labels: list[str] = []
    for segment in segments:
        label = str(segment.get("speaker_label") or "").strip()
        if label and label not in labels:
            labels.append(label)
    return ", ".join(labels) if labels else "nicht erkannt"


def transcript_blocks(
    session: dict[str, Any],
    segments: list[dict[str, Any]],
    analyses: list[dict[str, Any]] | None = None,
) -> list[Block]:
    """Kopf, Transkript und (optional) Auswertungen als Dokument-Blöcke."""
    blocks: list[Block] = [
        Block("title", str(session.get("title") or "Aufnahme")),
        Block(
            "meta",
            "Datum: " + str(session.get("created_at") or "")[:19].replace("T", " "),
        ),
        Block("meta", f"Dauer: {human_duration(session.get('duration_ms') or 0)}"),
        Block(
            "meta",
            "Sprechertrennung: "
            + ("aktiv" if session.get("diarization_used") else "inaktiv"),
        ),
        Block("meta", "Teilnehmende: " + _participants(segments)),
    ]
    if session.get("original_filename"):
        blocks.append(Block("meta", "Datei: " + str(session["original_filename"])))
    blocks.extend([Block("rule"), Block("heading", "Transkript", 1)])
    if not segments:
        blocks.append(Block("text", "Kein Transkript vorhanden."))
    for segment in segments:
        speaker = str(segment.get("speaker_label") or "Sprecher")
        stamp = ms_to_timestamp(segment.get("start_ms") or 0)
        text = str(segment.get("text") or "").strip()
        blocks.append(Block("text", f"[{stamp}] {speaker}: {text}"))
    if analyses:
        blocks.extend([Block("rule"), Block("heading", "Auswertungen", 1)])
        for analysis in analyses:
            blocks.append(Block("heading", _analysis_title(analysis), 2))
            content = str(analysis.get("content") or analysis.get("error") or "").strip()
            if content:
                blocks.extend(parse_markdown_blocks(content))
    return blocks


def transcript_pdf(
    session: dict[str, Any],
    segments: list[dict[str, Any]],
    analyses: list[dict[str, Any]] | None = None,
) -> bytes:
    """Komplette Aufnahme (Kopf + Transkript + Auswertungen) als PDF."""
    return _pdf_from_blocks(transcript_blocks(session, segments, analyses))


def _pdf_objects(pages: list[str]) -> bytes:
    """Baut eine PDF-Datei aus den Seiten-Inhalten (Objekte, xref, trailer)."""
    objects: list[bytes] = []

    def add(payload: bytes) -> int:
        objects.append(payload)
        return len(objects)

    font_regular = add(
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
    )
    font_bold = add(
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold "
        b"/Encoding /WinAnsiEncoding >>"
    )
    kids: list[str] = []
    for content in pages:
        stream = content.encode("latin-1", "replace")
        content_id = add(
            f"<< /Length {len(stream)} >>\nstream\n".encode("latin-1")
            + stream
            + b"\nendstream"
        )
        page_id = add(
            (
                f"<< /Type /Page /Parent __PAGES__ 0 R "
                f"/MediaBox [0 0 {_PAGE_WIDTH} {_PAGE_HEIGHT}] "
                f"/Resources << /Font << /F1 {font_regular} 0 R /F2 {font_bold} 0 R >> >> "
                f"/Contents {content_id} 0 R >>"
            ).encode("latin-1")
        )
        kids.append(f"{page_id} 0 R")
    pages_id = add(
        f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>".encode("latin-1")
    )
    for index, payload in enumerate(objects):
        if b"__PAGES__" in payload:
            objects[index] = payload.replace(b"__PAGES__", str(pages_id).encode("latin-1"))
    catalog_id = add(f"<< /Type /Catalog /Pages {pages_id} 0 R >>".encode("latin-1"))

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = []
    for index, payload in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{index} 0 obj\n".encode("latin-1") + payload + b"\nendobj\n"
    xref_at = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode("latin-1")
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode("latin-1")
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root {catalog_id} 0 R >>\n"
        f"startxref\n{xref_at}\n%%EOF\n"
    ).encode("latin-1")
    return bytes(out)


_BUILDERS: dict[str, Any] = {
    "markdown": analysis_markdown,
    "text": analysis_text,
    "docx": analysis_docx,
    "pdf": analysis_pdf,
}


def build_analysis_export(
    format_key: str, session: dict[str, Any], analysis: dict[str, Any]
) -> tuple[bytes, DocumentFormat]:
    """Rendert eine Auswertung als Dokument (Bytes + Format-Metadaten)."""
    builder = _BUILDERS.get(format_key)
    doc_format = DOCUMENT_FORMATS.get(format_key)
    if builder is None or doc_format is None:
        raise KeyError(f"Unbekanntes Dokumentformat '{format_key}'.")
    payload = builder(session, analysis)
    if isinstance(payload, str):
        payload = payload.encode("utf-8")
    return payload, doc_format


__all__ = [
    "DOCUMENT_FORMATS",
    "DocumentFormat",
    "analysis_blocks",
    "analysis_docx",
    "analysis_markdown",
    "analysis_pdf",
    "analysis_text",
    "build_analysis_export",
    "parse_markdown_blocks",
    "transcript_blocks",
    "transcript_pdf",
]
