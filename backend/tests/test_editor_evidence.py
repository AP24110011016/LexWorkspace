"""Task 02: DOCX import/export with Hindi, review table with sources, corrections, source replacement."""
from __future__ import annotations

import io

import docx
from sqlalchemy import select

from app import docmodel as dm
from app.config import settings
from app.db import SessionLocal
from app.models import FileVersion

from .helpers import CollabClient, World

EXACT_HINDI = "Preserve this exact line: सूचना की अवधि अभी तय नहीं हुई है।"


def test_bilingual_note_import_edit_export_reopen(client):
    w = World(client)
    note = w.by_key["SRC-CLIENT-NOTE"]
    draft = w.post(f"/api/documents/{note['id']}/import-draft", "arjun", {"name": "Client note (draft)"})
    main = draft["branches"][0]["id"]
    br = w.post(f"/api/documents/{draft['id']}/branches", "arjun", {"name": "edit", "from_revision_id": w.head(main)})["id"]
    c = CollabClient(client, w.tokens["arjun"], br)
    blk = next(b for b in w.working(br)["blocks"] if dm.block_text(b).startswith("Preserve the confidentiality clause"))
    c.send_update(c.edit_block(blk["id"], dm.block_text(blk) + " Small edit by Arjun."))
    c.recv_until("ack")
    c.close()
    rev = w.commit(br, "arjun", "Small edit")["revision"]
    out = w.c.get(f"/api/revisions/{rev['id']}/export.docx", headers=w.h("arjun")).content
    d = docx.Document(io.BytesIO(out))
    paras = [(p.style.name, p.text) for p in d.paragraphs]
    texts = [t for _, t in paras]
    assert EXACT_HINDI in texts
    assert any("Small edit by Arjun." in t for t in texts)
    assert ("Title", "Client instructions / ग्राहक के निर्देश") in paras
    assert ("Heading 2", "हिन्दी") in paras
    assert [s for s, t in paras if t.startswith("Preserve English and Hindi")] == ["List Bullet"]
    assert [s for s, t in paras if t.startswith("Review the liability clause")] == ["List Number"]
    fmt = next(p for p in d.paragraphs if p.text.startswith("Confidentiality / गोपनीयता"))
    assert fmt.runs[0].bold and any(r.italic for r in fmt.runs[1:])
    # Reopen through the importer: same blocks as the edited revision
    reimported, _, warnings = dm.import_docx(out)
    original = w.get(f"/api/revisions/{rev['id']}", "arjun")["content"]
    sig = lambda c: [dm.block_signature(b) for b in c["blocks"]]  # noqa: E731
    assert sig(reimported) == sig(original) and warnings == []
    # Source file itself is unchanged
    with SessionLocal() as db:
        fv = db.scalar(select(FileVersion).where(FileVersion.document_id == note["id"]))
        assert fv.sha256 == "7280a8885ca71931559aa13119d35225fe3617a9d8f19c429cbd8af9a185bb4b"


def test_review_table_matches_worked_example(client):
    w = World(client)
    t = w.get(f"/api/matters/{w.sah}/review-table", "kabir")
    rows = {r["field"]: r for r in t["rows"]}
    eff = rows["effective_date"]
    assert eff["status"] == "conflict" and eff["status_label"].startswith("Different values")
    vals = {(f["source"]["document_name"], f["display"], f["kind"], f["clause_label"]) for f in eff["findings"]}
    assert ("01_acquisition_agreement_v1.docx", "15 June 2027", "stated", "clause 1 (Effective date)") in vals
    assert ("02_commercial_terms.pdf", "1 July 2027", "proposed", "Proposed effective date") in vals
    cap = rows["liability_cap"]
    assert cap["status"] == "conflict" and {f["display"] for f in cap["findings"] if f["kind"] != "absent"} == {"INR 3,000,000", "INR 5,000,000"}
    notice = rows["notice_period"]
    assert notice["status"] == "unknown" and "not 0" in notice["status_label"]
    assert all(f["value"] is None for f in notice["findings"])            # never "0 days"
    # each value links to the exact sentence of that version
    v1 = next(f for f in eff["findings"] if f["display"] == "15 June 2027")
    paras = w.get(f"/api/file-versions/{v1['source']['file_version_id']}/paragraphs", "kabir")["paragraphs"]
    assert paras[v1["paragraph_index"]]["text"].startswith("This agreement takes effect on 15 June 2027")


def test_correction_is_labelled_and_needs_partner_approval(client):
    w = World(client)
    w.post(f"/api/matters/{w.sah}/corrections", "kabir", {"field": "liability_cap", "value": "INR 4,000,000", "reason": "reviewer try"}, status=403)
    cid = w.post(f"/api/matters/{w.sah}/corrections", "arjun", {"field": "liability_cap", "value": "INR 4,000,000",
                                                               "reason": "Requested amendments 19 June 2027"})["id"]
    row = next(r for r in w.get(f"/api/matters/{w.sah}/review-table", "maya")["rows"] if r["field"] == "liability_cap")
    assert row["corrections"][0]["status"] == "proposed" and row["corrections"][0]["created_by"]["name"] == "Arjun Rao"
    assert "not approved" in row["status_label"] and len(row["findings"]) >= 2        # originals still visible
    w.post(f"/api/corrections/{cid}/approve", "arjun", status=403)
    w.post(f"/api/corrections/{cid}/approve", "maya")
    row = next(r for r in w.get(f"/api/matters/{w.sah}/review-table", "maya")["rows"] if r["field"] == "liability_cap")
    assert row["corrections"][0]["approved_by"]["name"] == "Maya Sen" and "approved by partner" in row["status_label"]


def test_source_replacement_keeps_old_links_and_flags_review(client):
    w = World(client)
    v1_id = w.by_key["SRC-AGREEMENT"]["current_version"]["id"]
    data = (settings.sample_data_dir / "sources/07_acquisition_agreement_v2.docx").read_bytes()
    w.c.post(f"/api/documents/{w.by_key['SRC-AGREEMENT']['id']}/versions", headers=w.h("maya"),
             files={"file": ("07_acquisition_agreement_v2.docx", data, "application/octet-stream")})
    t = w.get(f"/api/matters/{w.sah}/review-table", "maya")
    eff = next(r for r in t["rows"] if r["field"] == "effective_date")
    old = next(f for f in eff["older_findings"] if f["display"] == "15 June 2027")
    assert old["source"]["file_version_id"] == v1_id and old["source"]["state"] == "older"    # link not redirected
    new = next(f for f in eff["findings"] if f["source"]["document_name"].startswith("01_"))
    assert new["display"] == "1 July 2027" and new["source"]["version_no"] == 2
    notice = next(r for r in t["rows"] if r["field"] == "notice_period")
    assert any(f["display"] == "30 days" for f in notice["findings"]) and notice["status"] == "conflict"
    # draft citations: still point at v1, labelled older; changed clauses need another review
    refs = w.get(f"/api/branches/{w.team}/references", "maya")
    assert all(c["file_version_id"] == v1_id and c["source"]["state"] == "older" for c in refs["citations"])
    by_quote = {c["quote"]: c for c in refs["citations"]}
    assert by_quote["3. Confidentiality"]["later_version"]["state"] == "changed"          # renumbered in v2
    assert by_quote["2. Liability cap"]["later_version"]["state"] == "changed"
    conf = next(c for q, c in by_quote.items() if q.startswith("Each party shall protect"))
    assert conf["later_version"]["state"] == "unchanged"
    # "Source unavailable" when the stored file is gone
    with SessionLocal() as db:
        fv = db.get(FileVersion, v1_id)
        p = settings.storage_dir / "blobs" / f"{fv.storage_key}.bin"
    p.rename(p.with_suffix(".bak"))
    try:
        t = w.get(f"/api/matters/{w.sah}/review-table", "maya")
        eff = next(r for r in t["rows"] if r["field"] == "effective_date")
        assert next(f for f in eff["older_findings"] if f["display"] == "15 June 2027")["source"]["label"] == "Source unavailable"
        assert w.get(f"/api/file-versions/{v1_id}/paragraphs", "maya")["available"] is False
        refs = w.get(f"/api/branches/{w.team}/references", "maya")
        assert refs["citations"][0]["source"]["label"] == "Source unavailable"
    finally:
        p.with_suffix(".bak").rename(p)
