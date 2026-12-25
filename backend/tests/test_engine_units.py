"""Pure unit tests (no database): merge base, three-way merge, diff, document model, Yjs bridge."""
from __future__ import annotations

import copy

import pytest

from app import docmodel as dm
from app import vcs, ydoc
from app.config import settings


def agreement():
    c, _, _ = dm.import_docx((settings.sample_data_dir / "sources/01_acquisition_agreement_v1.docx").read_bytes())
    return c


def set_text(c, needle, text):
    b = next(b for b in c["blocks"] if needle in dm.block_text(b))
    b["runs"] = [{"text": text, "marks": []}]
    return b["id"]


def test_merge_base_simple_newer_none_and_ambiguous():
    p = {"r2": ["r1"], "r3": ["r1"], "r4": ["r2", "r3"], "r5": ["r3"]}
    assert vcs.merge_base_of(p, "r2", "r3") == "r1"
    assert vcs.merge_base_of(p, "r4", "r5") == "r3"          # newer than the first draft
    with pytest.raises(vcs.MergeError, match="no shared starting version"):
        vcs.merge_base_of({"x2": ["x1"], "y2": ["y1"]}, "x2", "y2")
    criss = {"a": ["r"], "b": ["r"], "m1": ["a", "b"], "m2": ["b", "a"]}
    with pytest.raises(vcs.MergeError, match="more than one"):
        vcs.merge_base_of(criss, "m1", "m2")


def test_three_way_merge_worked_example():
    base = agreement()
    arjun, nisha = copy.deepcopy(base), copy.deepcopy(base)
    date = set_text(arjun, "takes effect", "This agreement takes effect on 1 July 2027.")
    cap = set_text(arjun, "INR 3,000,000", "Cap INR 4,000,000.")
    set_text(nisha, "INR 3,000,000", "Cap INR 5,000,000.")
    nisha["blocks"] += [dm.text_block("4. Notice period", "heading", level=2), dm.text_block("30 days notice.")]
    m = vcs.three_way_merge(base, arjun, nisha)
    dec = {r["block_id"]: r["decision"] for r in m["rows"]}
    assert dec[date] == "from_target" and dec[cap] == "conflict"
    assert sum(1 for r in m["rows"] if r["decision"] == "added_in_source") == 2
    with pytest.raises(vcs.MergeError):
        vcs.apply_resolutions(m, {})
    out = vcs.apply_resolutions(m, {f"c-{cap}": {"choice": "custom", "text": "Cap INR 4,500,000.", "reason": "x"}})
    texts = [dm.block_text(b) for b in out["blocks"]]
    assert "This agreement takes effect on 1 July 2027." in texts and "Cap INR 4,500,000." in texts and "30 days notice." in texts


def test_delete_vs_edit_is_a_conflict_and_moves_are_kept():
    base = agreement()
    a, b = copy.deepcopy(base), copy.deepcopy(base)
    last = a["blocks"][-1]["id"]
    a["blocks"] = a["blocks"][:-1]                                          # deleted on one side
    set_text(b, "Prepared for review", "Prepared for review — edited.")     # edited on the other
    conf = [x for x in b["blocks"] if "Confidentiality" in dm.block_text(x) or dm.block_text(x).startswith("Each party")]
    b["blocks"] = [x for x in b["blocks"] if x not in conf]
    b["blocks"][4:4] = conf                                                 # move clause up
    m = vcs.three_way_merge(base, a, b)
    assert [c["kind"] for c in m["conflicts"]] == ["deleted_in_target_edited_in_source"]  # never silently lost
    out = vcs.apply_resolutions(m, {f"c-{last}": {"choice": "source", "reason": "keep"}})
    order = [dm.block_text(x) for x in out["blocks"]]
    assert order.index("3. Confidentiality") < order.index("2. Liability cap")


def test_diff_detects_moves_and_word_changes():
    base = agreement()
    new = copy.deepcopy(base)
    set_text(new, "INR 3,000,000", "The Seller’s aggregate liability under this agreement shall not exceed INR 4,000,000.")
    rows = vcs.diff_contents(base, new)
    mod = next(r for r in rows if r["op"] == "modified")
    assert {"op": "ins", "text": "4,000,000."} in mod["words"]
    assert any(w["op"] == "del" and w["text"].startswith("3,000,000.") for w in mod["words"])
    assert mod["words"][0] == {"op": "eq", "text": "The Seller’s aggregate liability under this agreement shall not exceed INR "}


def test_block_ids_and_marks_survive_yjs_round_trip():
    data = (settings.sample_data_dir / "sources/03_bilingual_client_note.docx").read_bytes()
    c, _, _ = dm.import_docx(data)
    back = ydoc.to_blocks(ydoc.doc_from_blocks(c))
    assert dm.content_hash(back) == dm.content_hash(c)
    d = ydoc.doc_from_blocks(c)
    bid = c["blocks"][2]["id"]
    assert ydoc.set_block_runs(d, bid, [{"text": "changed", "marks": ["bold"]}])
    after = ydoc.to_blocks(d)
    assert next(b for b in after["blocks"] if b["id"] == bid)["runs"] == [{"text": "changed", "marks": ["bold"]}]


def test_replace_in_runs_keeps_formatting_and_checks_offset():
    runs = [{"text": "Bold ", "marks": ["bold"]}, {"text": "plain text", "marks": []}]
    assert dm.replace_in_runs(runs, 5, "plain", "simple") == [{"text": "Bold ", "marks": ["bold"]}, {"text": "simple text", "marks": []}]
    with pytest.raises(ValueError):
        dm.replace_in_runs(runs, 0, "plain", "x")


def test_access_log_redacts_search_terms():
    """Operational logs must not contain what users searched for (client names, reference numbers)."""
    import logging

    from app.main import RedactSearchTerms

    rec = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                            ("127.0.0.1:1", "GET", "/api/matters/abc/search?q=Aravali%20Research&limit=5", "1.1", 200), None)
    assert RedactSearchTerms().filter(rec) is True
    line = rec.getMessage()
    assert "Aravali" not in line and "q=<redacted>&limit=5" in line and "/api/matters/abc/search" in line
