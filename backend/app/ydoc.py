"""Bridge between the Yjs document used by Tiptap/y-prosemirror and our block model.

y-prosemirror stores a ProseMirror document in the Y.XmlFragment named "default":
  XmlElement(nodeName = node type, attributes = node attrs) → children (elements or XmlText)
  marks are XmlText formatting attributes, e.g. {"bold": {}}.
The server decodes this structure to blocks (to save revisions, detect conflicts, check AI
selections) and writes it (when a merge/restore/AI acceptance changes a branch). Editors run
the same schema (see frontend/src/lib/editorSchema.ts).
"""
from __future__ import annotations

import pycrdt as Y

from . import docmodel as dm

FRAGMENT = "default"
LIST_TAGS = {"bulletList": "bullet", "orderedList": "ordered"}


def load_doc(snapshot: bytes | None, updates: list[bytes] = ()) -> Y.Doc:
    doc = Y.Doc()
    doc.get(FRAGMENT, type=Y.XmlFragment)
    if snapshot:
        doc.apply_update(snapshot)
    for u in updates:
        doc.apply_update(u)
    return doc


def fragment(doc: Y.Doc) -> Y.XmlFragment:
    return doc.get(FRAGMENT, type=Y.XmlFragment)


# ------------------------------------------------------------------ decode
def _attrs(el) -> dict:
    try:
        return dict(el.attributes)
    except Exception:
        return {}


def _inline_runs(el) -> list[dict]:
    runs: list[dict] = []
    for child in el.children:
        if isinstance(child, Y.XmlText):
            for text, attrs in child.diff():
                if not isinstance(text, str):
                    continue
                marks = [k for k in (attrs or {}).keys() if k in dm.MARKS]
                runs.append({"text": text, "marks": marks})
        elif isinstance(child, Y.XmlElement):
            if child.tag == "hardBreak":
                runs.append({"text": "\n", "marks": []})
            else:
                runs.extend(_inline_runs(child))
    return dm.norm_runs(runs)


def _block_id(el, fallback: str) -> str:
    bid = _attrs(el).get("blockId")
    return str(bid) if bid else fallback


def _decode_list(el, depth: int, out: list[dict]) -> None:
    kind = LIST_TAGS[el.tag]
    for item in el.children:
        if not isinstance(item, Y.XmlElement) or item.tag != "listItem":
            continue
        for child in item.children:
            if not isinstance(child, Y.XmlElement):
                continue
            if child.tag in LIST_TAGS:
                _decode_list(child, depth + 1, out)
            else:
                out.append({"id": _block_id(child, f"anon-{len(out)}"), "type": "list_item", "list": kind,
                            "depth": depth, "runs": _inline_runs(child)})


def to_blocks(doc: Y.Doc) -> dict:
    out: list[dict] = []
    for el in fragment(doc).children:
        if not isinstance(el, Y.XmlElement):
            continue
        tag = el.tag
        if tag in LIST_TAGS:
            _decode_list(el, 0, out)
        elif tag == "heading":
            a = _attrs(el)
            b = {"id": _block_id(el, f"anon-{len(out)}"), "type": "heading", "level": int(float(a.get("level", 2))),
                 "runs": _inline_runs(el)}
            if a.get("docxStyle"):
                b["style"] = a["docxStyle"]
            out.append(b)
        elif tag == "table":
            rows = []
            for row in el.children:
                if isinstance(row, Y.XmlElement) and row.tag == "tableRow":
                    rows.append([_inline_runs(cell) for cell in row.children if isinstance(cell, Y.XmlElement)])
            out.append({"id": _block_id(el, f"anon-{len(out)}"), "type": "table", "rows": rows})
        else:  # paragraph and anything paragraph-like
            out.append({"id": _block_id(el, f"anon-{len(out)}"), "type": "paragraph", "runs": _inline_runs(el)})
    return dm.normalize({"blocks": out})


# ------------------------------------------------------------------ encode
def _fill_text(el: Y.XmlElement, runs: list[dict]) -> None:
    t = el.children.append(Y.XmlText())
    pos = 0
    for r in runs:
        attrs = {m: {} for m in r["marks"]} or None
        t.insert(pos, r["text"], attrs)
        pos += len(r["text"])


def _append_paragraph(parent, runs: list[dict], attrs: dict) -> Y.XmlElement:
    el = parent.children.append(Y.XmlElement("paragraph", attrs))
    _fill_text(el, runs)
    return el


def _append_block_group(frag, blocks: list[dict], i: int) -> int:
    """Append blocks[i] (and for lists, the following list items of the same list) and return
    the next index."""
    b = blocks[i]
    if b["type"] == "heading":
        attrs = {"level": int(b.get("level", 2)), "blockId": b["id"]}
        if b.get("style"):
            attrs["docxStyle"] = b["style"]
        el = frag.children.append(Y.XmlElement("heading", attrs))
        _fill_text(el, b["runs"])
        return i + 1
    if b["type"] == "table":
        tbl = frag.children.append(Y.XmlElement("table", {"blockId": b["id"]}))
        for row in b.get("rows", []):
            tr = tbl.children.append(Y.XmlElement("tableRow", {}))
            for cell in row:
                td = tr.children.append(Y.XmlElement("tableCell", {"colspan": 1, "rowspan": 1}))
                _append_paragraph(td, cell, {"blockId": dm.new_block_id()})
        return i + 1
    if b["type"] == "list_item":
        return _append_list(frag, blocks, i, b.get("depth", 0))
    _append_paragraph(frag, b["runs"], {"blockId": b["id"]})
    return i + 1


def _append_list(parent, blocks: list[dict], i: int, depth: int) -> int:
    kind = blocks[i].get("list", "bullet")
    tag = "orderedList" if kind == "ordered" else "bulletList"
    lst = parent.children.append(Y.XmlElement(tag, {"start": 1} if tag == "orderedList" else {}))
    last_item = None
    while i < len(blocks) and blocks[i]["type"] == "list_item":
        b = blocks[i]
        d = b.get("depth", 0)
        if d < depth:
            break
        if d > depth:
            if last_item is None:
                last_item = lst.children.append(Y.XmlElement("listItem", {}))
            i = _append_list(last_item, blocks, i, d)
            continue
        if b.get("list", "bullet") != kind:
            break
        last_item = lst.children.append(Y.XmlElement("listItem", {}))
        _append_paragraph(last_item, b["runs"], {"blockId": b["id"]})
        i += 1
    return i


def write_blocks(doc: Y.Doc, content: dict) -> None:
    """Replace the whole document with `content` (used by merge/restore/import)."""
    frag = fragment(doc)
    blocks = dm.normalize(content)["blocks"]
    with doc.transaction(origin="server"):
        for _ in range(len(frag.children)):
            del frag.children[0]
        i = 0
        while i < len(blocks):
            i = _append_block_group(frag, blocks, i)


def doc_from_blocks(content: dict) -> Y.Doc:
    doc = load_doc(None)
    write_blocks(doc, content)
    return doc


def _find_block_element(node, block_id: str):
    for child in node.children:
        if not isinstance(child, Y.XmlElement):
            continue
        if child.tag in ("paragraph", "heading") and _attrs(child).get("blockId") == block_id:
            return child
        if child.tag in ("bulletList", "orderedList", "listItem"):
            found = _find_block_element(child, block_id)
            if found is not None:
                return found
    return None


def set_block_runs(doc: Y.Doc, block_id: str, runs: list[dict]) -> bool:
    """Replace the inline content of one paragraph/heading (surgical edit, keeps everything else)."""
    el = _find_block_element(fragment(doc), block_id)
    if el is None:
        return False
    with doc.transaction(origin="server"):
        for _ in range(len(el.children)):
            del el.children[0]
        _fill_text(el, dm.norm_runs(runs))
    return True


def clone(doc: Y.Doc) -> Y.Doc:
    return load_doc(doc.get_update())
