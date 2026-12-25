"""Document model shared by editor, version control, merge, DOCX import/export and Yjs.

A revision's content is {"blocks": [Block, ...]}; a Block is

    {"id": "<uuid>",                         # persistent paragraph identity (survives edits/moves)
     "type": "heading"|"paragraph"|"list_item"|"table",
     "level": 1..6,                          # heading only
     "style": "Title",                       # optional DOCX style hint for round-trips
     "list": "bullet"|"ordered", "depth": 0, # list_item only
     "runs": [{"text": "...", "marks": ["bold", "italic", "underline"]}],
     "rows": [[[run, ...], ...], ...]}       # table only: rows → cells → runs

The flat block list is what makes clause-by-clause diff/merge and comment anchoring simple:
every paragraph has an id that the Tiptap editor stores as the `blockId` node attribute.
"""
from __future__ import annotations

import hashlib
import html
import io
import json
import re
import uuid
from typing import Any, Iterable

MARKS = ("bold", "italic", "underline")
DEVANAGARI = re.compile(r"[\u0900-\u097F]")


def new_block_id() -> str:
    return uuid.uuid4().hex[:12]


# ------------------------------------------------------------------ normalisation & hashing
def norm_runs(runs: Iterable[dict]) -> list[dict]:
    out: list[dict] = []
    for r in runs:
        text = r.get("text", "")
        if not text:
            continue
        marks = sorted({m for m in r.get("marks", []) if m in MARKS})
        if out and out[-1]["marks"] == marks:
            out[-1]["text"] += text
        else:
            out.append({"text": text, "marks": marks})
    return out


def norm_block(b: dict) -> dict:
    t = b.get("type", "paragraph")
    out: dict[str, Any] = {"id": str(b.get("id") or new_block_id()), "type": t}
    if t == "heading":
        out["level"] = int(b.get("level", 2))
        if b.get("style"):
            out["style"] = b["style"]
    if t == "list_item":
        out["list"] = "ordered" if b.get("list") == "ordered" else "bullet"
        out["depth"] = int(b.get("depth", 0))
    if t == "table":
        out["rows"] = [[norm_runs(cell) for cell in row] for row in b.get("rows", [])]
        out["runs"] = []
    else:
        out["runs"] = norm_runs(b.get("runs", []))
    return out


def normalize(content: dict) -> dict:
    blocks = [norm_block(b) for b in content.get("blocks", [])]
    seen: set[str] = set()
    for b in blocks:  # ids must be unique within a document
        if b["id"] in seen:
            b["id"] = new_block_id()
        seen.add(b["id"])
    return {"blocks": blocks}


def content_hash(content: dict) -> str:
    canon = json.dumps(normalize_for_hash(content), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canon.encode()).hexdigest()


def normalize_for_hash(content: dict) -> dict:
    return {"blocks": [norm_block(b) for b in content.get("blocks", [])]}


def runs_text(runs: list[dict]) -> str:
    return "".join(r["text"] for r in runs)


def block_text(b: dict) -> str:
    if b.get("type") == "table":
        return "\n".join(" | ".join(runs_text(c) for c in row) for row in b.get("rows", []))
    return runs_text(b.get("runs", []))


def block_signature(b: dict) -> str:
    """Comparable form of a block's content+format (ignores id)."""
    nb = norm_block(b)
    nb.pop("id", None)
    return json.dumps(nb, sort_keys=True, ensure_ascii=False)


def plain_text(content: dict) -> str:
    return "\n".join(block_text(b) for b in content.get("blocks", []))


def block_map(content: dict) -> dict[str, dict]:
    return {b["id"]: b for b in content.get("blocks", [])}


def text_block(text: str, type_: str = "paragraph", **attrs) -> dict:
    return norm_block({"id": new_block_id(), "type": type_, "runs": [{"text": text, "marks": []}], **attrs})


def replace_in_runs(runs: list[dict], offset: int, old: str, new: str) -> list[dict]:
    """Replace `old` at character `offset` with `new`. The new text takes the marks of the first
    replaced character (or of the preceding character for a pure insertion)."""
    chars = [(ch, tuple(r["marks"])) for r in runs for ch in r["text"]]
    text = "".join(c for c, _ in chars)
    if text[offset: offset + len(old)] != old:
        raise ValueError("selection not found at offset")
    if offset < len(chars):
        marks = chars[offset][1]
    else:
        marks = chars[-1][1] if chars else ()
    out = chars[:offset] + [(c, marks) for c in new] + chars[offset + len(old):]
    return norm_runs({"text": c, "marks": list(m)} for c, m in out)


# ------------------------------------------------------------------ DOCX import
def _docx_numfmt(doc, num_id: str, ilvl: str) -> str | None:
    try:
        numbering = doc.part.numbering_part.element
    except Exception:
        return None
    ns = numbering.nsmap.get("w") or "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    W = "{%s}" % ns
    abstract_id = None
    for num in numbering.findall(f"{W}num"):
        if num.get(f"{W}numId") == num_id:
            a = num.find(f"{W}abstractNumId")
            abstract_id = a.get(f"{W}val") if a is not None else None
    if abstract_id is None:
        return None
    for an in numbering.findall(f"{W}abstractNum"):
        if an.get(f"{W}abstractNumId") == abstract_id:
            for lvl in an.findall(f"{W}lvl"):
                if lvl.get(f"{W}ilvl") == ilvl:
                    fmt = lvl.find(f"{W}numFmt")
                    return fmt.get(f"{W}val") if fmt is not None else None
    return None


def _para_runs(p) -> list[dict]:
    runs = []
    for r in p.runs:
        marks = []
        if r.bold:
            marks.append("bold")
        if r.italic:
            marks.append("italic")
        if r.underline:
            marks.append("underline")
        runs.append({"text": r.text, "marks": marks})
    return norm_runs(runs)


def import_docx(data: bytes) -> tuple[dict, list[dict], list[str]]:
    """Returns (content, paragraphs, warnings). `paragraphs[i]` describes source paragraph i and
    corresponds to content block i (same order), which is how citations are created."""
    import docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    d = docx.Document(io.BytesIO(data))
    blocks: list[dict] = []
    paragraphs: list[dict] = []
    warnings: list[str] = []
    heading = ""
    for el in d.element.body.iterchildren():
        tag = el.tag.split("}")[-1]
        if tag == "p":
            p = Paragraph(el, d)
            runs = _para_runs(p)
            text = runs_text(runs)
            style = p.style.name if p.style is not None else "Normal"
            if not text.strip():
                continue
            block: dict[str, Any]
            numpr = p._p.pPr.numPr if p._p.pPr is not None else None
            if style == "Title" or style.startswith("Heading"):
                m = re.search(r"(\d)", style)
                level = 1 if style == "Title" else max(1, min(6, int(m.group(1)) if m else 2))
                block = {"type": "heading", "level": level, "runs": runs}
                if style == "Title":
                    block["style"] = "Title"
                # Headings are bold by style; don't double-store bold marks for whole headings.
                block["runs"] = [{"text": r["text"], "marks": [x for x in r["marks"] if x != "bold"]} for r in runs]
                heading = text
            elif numpr is not None or style.startswith("List"):
                ilvl = "0"
                fmt = None
                if numpr is not None:
                    ilvl = numpr.ilvl.val if numpr.ilvl is not None else 0
                    ilvl = str(ilvl)
                    if numpr.numId is not None:
                        fmt = _docx_numfmt(d, str(numpr.numId.val), ilvl)
                if fmt is None:
                    fmt = "decimal" if "Number" in style else "bullet"
                block = {"type": "list_item", "list": "bullet" if fmt == "bullet" else "ordered",
                         "depth": int(ilvl), "runs": runs}
            else:
                block = {"type": "paragraph", "runs": runs}
            block["id"] = new_block_id()
            blocks.append(norm_block(block))
            paragraphs.append({"index": len(paragraphs), "text": text, "style": style, "clause": heading})
        elif tag == "tbl":
            t = Table(el, d)
            rows = [[_cell_runs(c) for c in row.cells] for row in t.rows]
            block = norm_block({"id": new_block_id(), "type": "table", "rows": rows})
            blocks.append(block)
            paragraphs.append({"index": len(paragraphs), "text": block_text(block), "style": "Table", "clause": heading})
        elif tag == "sectPr":
            continue
        else:
            warnings.append(f"Unsupported Word element <{tag}> skipped")
    return {"blocks": blocks}, paragraphs, warnings


def _cell_runs(cell) -> list[dict]:
    runs: list[dict] = []
    for i, p in enumerate(cell.paragraphs):
        if i:
            runs.append({"text": "\n", "marks": []})
        runs.extend(_para_runs(p))
    return norm_runs(runs)


# ------------------------------------------------------------------ PDF text
def import_pdf_paragraphs(data: bytes) -> list[dict]:
    """Extracts paragraphs from a text PDF (no OCR). Lines are joined into paragraphs; short lines
    without final punctuation are treated as headings, which become the clause label."""
    import pypdf

    reader = pypdf.PdfReader(io.BytesIO(data))
    paragraphs: list[dict] = []
    heading = ""
    for page_no, page in enumerate(reader.pages, start=1):
        lines = [ln.strip() for ln in (page.extract_text() or "").split("\n")]
        lines = [ln for ln in lines if ln]
        buf: list[str] = []

        def flush():
            if buf:
                paragraphs.append({"index": len(paragraphs), "text": " ".join(buf), "style": "Normal",
                                   "clause": heading, "page": page_no})
                buf.clear()

        for i, ln in enumerate(lines):
            nxt = lines[i + 1] if i + 1 < len(lines) else ""
            is_heading = len(ln) < 60 and not re.search(r"[.!?:;,]$", ln) and not buf and (
                not nxt or nxt[:1].isupper()
            )
            if is_heading:
                flush()
                paragraphs.append({"index": len(paragraphs), "text": ln, "style": "Heading", "clause": ln, "page": page_no})
                heading = ln
                continue
            buf.append(ln)
            if re.search(r"[.!?]$", ln):
                flush()
        flush()
    return paragraphs


# ------------------------------------------------------------------ DOCX export
def export_docx(content: dict, title: str | None = None) -> bytes:
    import docx
    from docx.oxml.ns import qn

    d = docx.Document()

    def add_runs(par, runs):
        for r in runs:
            run = par.add_run(r["text"])
            run.bold = "bold" in r["marks"] or None
            run.italic = "italic" in r["marks"] or None
            run.underline = "underline" in r["marks"] or None
            if DEVANAGARI.search(r["text"]):
                rpr = run._r.get_or_add_rPr()
                fonts = rpr.find(qn("w:rFonts"))
                if fonts is None:
                    fonts = rpr.makeelement(qn("w:rFonts"), {})
                    rpr.insert(0, fonts)
                fonts.set(qn("w:cs"), "Nirmala UI")
                fonts.set(qn("w:hint"), "cs")

    for b in content.get("blocks", []):
        t = b.get("type")
        if t == "heading":
            level = 0 if b.get("style") == "Title" else max(1, min(6, b.get("level", 2)))
            par = d.add_heading(level=level)
            add_runs(par, b["runs"])
        elif t == "list_item":
            depth = min(int(b.get("depth", 0)), 2)
            base = "List Number" if b.get("list") == "ordered" else "List Bullet"
            style = base if depth == 0 else f"{base} {depth + 1}"
            par = d.add_paragraph(style=style)
            add_runs(par, b["runs"])
        elif t == "table":
            rows = b.get("rows", [])
            ncols = max((len(r) for r in rows), default=1)
            table = d.add_table(rows=len(rows), cols=ncols)
            table.style = "Table Grid"
            for i, row in enumerate(rows):
                for j, cell_runs in enumerate(row):
                    cell = table.cell(i, j)
                    add_runs(cell.paragraphs[0], cell_runs)
        else:
            par = d.add_paragraph()
            add_runs(par, b["runs"])
    if title:
        d.core_properties.title = title
    out = io.BytesIO()
    d.save(out)
    return out.getvalue()


# ------------------------------------------------------------------ HTML (read-only preview)
def _runs_html(runs: list[dict]) -> str:
    out = []
    for r in runs:
        s = html.escape(r["text"]).replace("\n", "<br/>")
        for m, tag in (("underline", "u"), ("italic", "em"), ("bold", "strong")):
            if m in r["marks"]:
                s = f"<{tag}>{s}</{tag}>"
        out.append(s)
    return "".join(out)


def to_html(content: dict) -> str:
    parts: list[str] = []
    stack: list[str] = []  # open list tags

    def close_lists(to_depth: int = -1):
        while len(stack) > to_depth + 1:
            parts.append(f"</{stack.pop()}>")

    for b in content.get("blocks", []):
        bid = html.escape(b["id"])
        if b["type"] == "list_item":
            depth = b.get("depth", 0)
            tag = "ol" if b.get("list") == "ordered" else "ul"
            close_lists(depth)
            while len(stack) < depth + 1:
                stack.append(tag)
                parts.append(f"<{tag}>")
            if stack[-1] != tag:
                parts.append(f"</{stack.pop()}>")
                stack.append(tag)
                parts.append(f"<{tag}>")
            parts.append(f'<li data-block-id="{bid}">{_runs_html(b["runs"])}</li>')
            continue
        close_lists()
        if b["type"] == "heading":
            lvl = b.get("level", 2)
            parts.append(f'<h{lvl} data-block-id="{bid}">{_runs_html(b["runs"])}</h{lvl}>')
        elif b["type"] == "table":
            rows = "".join("<tr>" + "".join(f"<td>{_runs_html(c)}</td>" for c in row) + "</tr>" for row in b["rows"])
            parts.append(f'<table data-block-id="{bid}">{rows}</table>')
        else:
            parts.append(f'<p data-block-id="{bid}">{_runs_html(b["runs"])}</p>')
    close_lists()
    return "\n".join(parts)
