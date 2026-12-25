"""Task 04: immutable revisions, branches, diff, three-way merge, review states, exact-version approval,
idempotent approve/merge, repeated merges with a newer base."""
from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app import docmodel as dm
from app.db import SessionLocal

from .helpers import CollabClient, World


def edit(client, w, who, branch, needle, new_text):
    c = CollabClient(client, w.tokens[who], branch)
    blk = w.block_by_text(branch, needle)
    c.send_update(c.edit_block(blk["id"], new_text))
    assert c.recv_until("ack")["status"] == "saved"
    c.close()
    return blk["id"]


def text_of(content, block_id):
    return dm.block_text(next(b for b in content["blocks"] if b["id"] == block_id))


def test_revisions_are_immutable_in_the_database(client):
    w = World(client)
    edit(client, w, "arjun", w.team, "INR 3,000,000", "Cap INR 4,000,000.")
    w.commit(w.team, "arjun", "r2")  # creates a revision with a parent link
    with SessionLocal() as db:
        with pytest.raises(DBAPIError):
            db.execute(text("UPDATE revisions SET message = 'tampered'"))
            db.commit()
        db.rollback()
        with pytest.raises(DBAPIError):
            db.execute(text("DELETE FROM revision_parents"))
            db.commit()


def test_worked_example_restore_creates_new_version(client):
    """draft 1 (3M) → draft 2 (4M) → draft 3 (restore draft 1's text). Drafts 1 and 2 unchanged."""
    w = World(client)
    r1 = w.head(w.team)
    bid = edit(client, w, "arjun", w.team, "INR 3,000,000", "The Seller’s aggregate liability under this agreement shall not exceed INR 4,000,000.")
    r2 = w.commit(w.team, "arjun", "Liability cap INR 4,000,000")["revision"]
    assert r2["parents"] == [r1] and r2["author"]["name"] == "Arjun Rao" and r2["message"] == "Liability cap INR 4,000,000"
    r3 = w.post(f"/api/branches/{w.team}/restore", "arjun", {"revision_id": r1})["revision"]
    assert r3["parents"] == [r2["id"]] and r3["kind"] == "restore" and r3["restored_from_id"] == r1
    c1 = w.get(f"/api/revisions/{r1}", "maya")["content"]
    c2 = w.get(f"/api/revisions/{r2['id']}", "maya")["content"]
    c3 = w.get(f"/api/revisions/{r3['id']}", "maya")["content"]
    assert "INR 3,000,000" in text_of(c1, bid) and "INR 4,000,000" in text_of(c2, bid) and "INR 3,000,000" in text_of(c3, bid)
    assert "INR 3,000,000" in text_of(w.working(w.team), bid)  # live text follows the restore
    diff = w.get(f"/api/documents/{w.draft['id']}/compare?from={r1}&to={r2['id']}", "maya")
    assert diff["summary"]["modified"] == 1 and any(x["op"] == "ins" and "4,000,000" in x["text"] for x in
                                                    next(r for r in diff["rows"] if r["op"] == "modified")["words"])


def _setup_example(client, w):
    """Arjun: effective date 1 July + liability 4M; Nisha: liability 5M + notice clause, moves the
    confidentiality clause, deletes the commented 'Prepared for review' paragraph."""
    r1 = w.head(w.main)
    arj = w.new_branch("arjun-terms", r1, "arjun")
    nis = w.new_branch("nisha-notice", r1, "nisha")
    date_id = edit(client, w, "arjun", arj, "takes effect on 15 June", "This agreement takes effect on 1 July 2027. A later change must be recorded in an approved revision.")
    cap_id = edit(client, w, "arjun", arj, "INR 3,000,000", "The Seller’s aggregate liability under this agreement shall not exceed INR 4,000,000.")
    w.commit(arj, "arjun", "Effective date 1 July; cap 4M")
    edit(client, w, "nisha", nis, "INR 3,000,000", "The Seller’s aggregate liability under this agreement shall not exceed INR 5,000,000.")
    # Kabir comments on a paragraph that Nisha then deletes, and on the liability clause
    prep = w.block_by_text(nis, "Prepared for review")
    cm_deleted = w.post(f"/api/branches/{nis}/comments", "kabir", {"block_id": prep["id"], "quote": "Partner approval is pending", "body": "Keep this note?"})
    cm_cap = w.post(f"/api/branches/{nis}/comments", "kabir", {"block_id": cap_id, "quote": "INR 5,000,000", "body": "Commercial terms propose 5M; agreement says 3M"})
    # Nisha adds notice clause, moves confidentiality up, deletes the 'Prepared…' paragraph (via Yjs)
    c = CollabClient(client, w.tokens["nisha"], nis)
    blocks = w.working(nis)["blocks"]
    conf_h = next(b for b in blocks if dm.block_text(b) == "3. Confidentiality")
    conf_p = next(b for b in blocks if dm.block_text(b).startswith("Each party shall protect"))
    new = []
    for b in blocks:
        if b["id"] in (conf_h["id"], conf_p["id"], prep["id"]):
            continue
        if dm.block_text(b) == "2. Liability cap":
            new += [conf_h, conf_p]
        new.append(b)
    new += [dm.text_block("4. Notice period", "heading", level=2),
            dm.text_block("Written notice must be given at least 30 days before termination.")]
    from app import ydoc
    sv = c.doc.get_state()
    ydoc.write_blocks(c.doc, {"blocks": new})
    c.send_update(c.doc.get_update(sv))
    c.recv_until("ack")
    c.close()
    w.commit(nis, "nisha", "Cap 5M, notice 30 days, move confidentiality, drop note")
    return r1, arj, nis, date_id, cap_id, cm_deleted, cm_cap


def test_branches_isolated_and_comment_anchors(client):
    w = World(client)
    r1, arj, nis, date_id, cap_id, cm_deleted, cm_cap = _setup_example(client, w)
    assert "15 June 2027" in text_of(w.working(nis), date_id)          # Arjun's change not in Nisha's branch
    assert "15 June 2027" in text_of(w.working(w.main), date_id)       # nor in main
    comments = {c["id"]: c for c in w.get(f"/api/branches/{nis}/comments", "kabir")}
    assert comments[cm_deleted["id"]]["anchor"]["state"] == "unresolved"   # paragraph deleted: kept, flagged
    assert comments[cm_cap["id"]]["anchor"]["state"] == "anchored"
    refs = w.get(f"/api/branches/{nis}/references", "maya")
    states = {c["block_id"]: c["draft"]["state"] for c in refs["citations"]}
    assert states[cm_deleted["block_id"]] == "unresolved" and states[cap_id] == "edited"
    moved = next(c for c in refs["citations"] if c["quote"] == "3. Confidentiality")
    assert moved["draft"]["state"] == "same"                               # moved clause: citation still valid


def test_review_conflict_approval_invalidation_and_merge(client):
    w = World(client)
    r1, arj, nis, date_id, cap_id, *_ = _setup_example(client, w)
    # 1) Arjun's branch into main
    rv1 = w.post(f"/api/documents/{w.draft['id']}/reviews", "arjun",
                 {"source_branch_id": arj, "target_branch_id": w.main, "title": "Arjun terms", "reviewer_ids": [w.ids["maya"]]})
    assert rv1["status"] == "in_review"
    rv1 = w.post(f"/api/reviews/{rv1['id']}/preview", "arjun")
    assert rv1["preview"]["conflicts"] == [] and rv1["preview"]["base"]["id"] == r1
    w.post(f"/api/reviews/{rv1['id']}/approve", "arjun", {"preview_id": rv1["preview"]["id"]}, status=403)  # editor cannot approve
    w.post(f"/api/reviews/{rv1['id']}/approve", "kabir", {"preview_id": rv1["preview"]["id"]}, status=403)  # reviewer cannot approve
    rv1 = w.post(f"/api/reviews/{rv1['id']}/approve", "maya", {"preview_id": rv1["preview"]["id"]})
    assert rv1["status"] == "approved"
    m1 = w.post(f"/api/reviews/{rv1['id']}/merge", "arjun", {"idempotency_key": "m1"})
    assert not m1["already_merged"] and m1["review"]["status"] == "merged"
    again = w.post(f"/api/reviews/{rv1['id']}/merge", "arjun", {"idempotency_key": "m1"})
    assert again["already_merged"]                                                     # no double merge
    main_head = w.head(w.main)
    assert len(w.get(f"/api/revisions/{main_head}", "maya")["parents"]) == 2

    # 2) Nisha's branch into main: three-way with base r1 → liability conflict
    rv = w.post(f"/api/documents/{w.draft['id']}/reviews", "nisha",
                {"source_branch_id": nis, "target_branch_id": w.main, "title": "Nisha notice"})
    rv = w.post(f"/api/reviews/{rv['id']}/preview", "maya")
    p = rv["preview"]
    assert p["base"]["id"] == r1
    assert [c["block_id"] for c in p["conflicts"]] == [cap_id]
    c = p["conflicts"][0]
    assert "4,000,000" in c["target"] and "5,000,000" in c["source"] and c["open_comments"]  # Kabir's comment shown
    decisions = {r["block_id"]: r["decision"] for r in p["rows"]}
    assert decisions[date_id] == "unchanged" or decisions[date_id] == "from_target"
    w.post(f"/api/reviews/{rv['id']}/approve", "maya", {"preview_id": p["id"]}, status=409)  # unresolved conflict
    rv = w.post(f"/api/previews/{p['id']}/resolve", "arjun", {"conflict_id": c["id"], "choice": "target", "reason": "Client instruction: INR 4,000,000"})
    p = rv["preview"]
    assert p["merged_hash"]
    merged_text = " ".join(b["text"] for b in p["merged_blocks"])
    assert "1 July 2027" in merged_text and "30 days" in merged_text and "INR 4,000,000" in merged_text
    rv = w.post(f"/api/reviews/{rv['id']}/approve", "maya", {"preview_id": p["id"]})
    assert rv["status"] == "approved"
    rv_twice = w.post(f"/api/reviews/{rv['id']}/approve", "maya", {"preview_id": p["id"]})  # repeat: no 2nd approval
    assert len(rv_twice["approvals"]) == 1

    # 3) change a branch after approval → old approval rejected
    edit(client, w, "nisha", nis, "30 days", "Written notice must be given at least 45 days before termination.")
    w.commit(nis, "nisha", "Notice 45 days")
    rv = w.get(f"/api/reviews/{rv['id']}", "maya")
    assert rv["status"] == "in_review"
    assert rv["approvals"][0]["status"] == "invalidated" and "changed after approval" in rv["approvals"][0]["invalidated_reason"]
    w.post(f"/api/reviews/{rv['id']}/merge", "arjun", {}, status=409)
    w.post(f"/api/reviews/{rv['id']}/approve", "maya", {"preview_id": p["id"]}, status=409)  # stale preview

    # 4) fresh preview, resolve again, fresh approval, merge
    rv = w.post(f"/api/reviews/{rv['id']}/preview", "maya")
    p2 = rv["preview"]
    assert p2["id"] != p["id"] and p2["fresh"] and p2["conflicts"][0]["resolution"] is None
    rv = w.post(f"/api/previews/{p2['id']}/resolve", "maya", {"conflict_id": p2["conflicts"][0]["id"], "choice": "custom",
                                                            "text": "The Seller’s aggregate liability under this agreement shall not exceed INR 4,500,000.",
                                                            "reason": "Negotiated midpoint"})
    rv = w.post(f"/api/reviews/{rv['id']}/approve", "maya", {"preview_id": p2["id"]})
    res = w.post(f"/api/reviews/{rv['id']}/merge", "nisha", {"idempotency_key": "m2"})["review"]
    assert res["status"] == "merged" and len(res["approvals"]) == 2
    assert [a["status"] for a in res["approvals"]] == ["invalidated", "used"]           # history kept
    final = w.working(w.main)
    t = " ".join(dm.block_text(b) for b in final["blocks"])
    assert "INR 4,500,000" in t and "45 days" in t and "1 July 2027" in t
    # open comments carried to main
    assert any(c["origin_comment_id"] for c in w.get(f"/api/branches/{w.main}/comments", "maya"))
    # exact approved version exportable
    docx = w.c.get(f"/api/revisions/{res['merge']['merge_revision']['id']}/export.docx", headers=w.h("maya"))
    assert docx.status_code == 200 and docx.content[:2] == b"PK"

    # 5) later merge of the same branch: newer base, old changes not re-applied
    edit(client, w, "nisha", nis, "Each party shall protect", "Each party shall protect confidential transaction information for five years from the effective date.")
    w.commit(nis, "nisha", "Confidentiality five years")
    rv3 = w.post(f"/api/documents/{w.draft['id']}/reviews", "nisha", {"source_branch_id": nis, "target_branch_id": w.main, "title": "Follow-up"})
    rv3 = w.post(f"/api/reviews/{rv3['id']}/preview", "maya")
    p3 = rv3["preview"]
    assert p3["base"]["id"] != r1 and p3["base"]["message"] == "Notice 45 days"         # newer shared starting version
    assert p3["conflicts"] == []                                                       # 5M vs 4.5M not re-raised
    from_source = [r for r in p3["rows"] if r["decision"] in ("from_source", "added_in_source", "deleted_in_source")]
    assert len(from_source) == 1 and "five years" in from_source[0]["source"]          # only the new change comes in


def test_changed_resolution_invalidates_approval(client):
    """Q8: combined wording changes but neither branch does → old approval cannot be used."""
    w = World(client)
    r1 = w.head(w.main)
    a = w.new_branch("a", r1, "arjun")
    edit(client, w, "arjun", a, "INR 3,000,000", "Cap INR 4,000,000.")
    w.commit(a, "arjun", "a")
    b = w.new_branch("b", r1, "nisha")
    edit(client, w, "nisha", b, "INR 3,000,000", "Cap INR 5,000,000.")
    w.commit(b, "nisha", "b")
    rv = w.post(f"/api/documents/{w.draft['id']}/reviews", "arjun", {"source_branch_id": b, "target_branch_id": a, "title": "b into a"})
    rv = w.post(f"/api/reviews/{rv['id']}/preview", "maya")
    p = rv["preview"]
    cid = p["conflicts"][0]["id"]
    w.post(f"/api/previews/{p['id']}/resolve", "arjun", {"conflict_id": cid, "choice": "target", "reason": "first choice"})
    rv = w.post(f"/api/reviews/{rv['id']}/approve", "maya", {"preview_id": p["id"]})
    assert rv["status"] == "approved"
    rv = w.post(f"/api/previews/{p['id']}/resolve", "arjun", {"conflict_id": cid, "choice": "source", "reason": "changed my mind"})
    assert rv["status"] == "in_review"
    assert rv["approvals"][0]["status"] == "invalidated" and "combined wording changed" in rv["approvals"][0]["invalidated_reason"]
    w.post(f"/api/reviews/{rv['id']}/merge", "arjun", {}, status=409)


def test_request_changes_flow_and_permissions(client):
    w = World(client)
    r1 = w.head(w.main)
    a = w.new_branch("a", r1, "arjun")
    edit(client, w, "arjun", a, "INR 3,000,000", "Cap INR 4,000,000.")
    w.commit(a, "arjun", "a")
    w.post(f"/api/documents/{w.draft['id']}/reviews", "kabir", {"source_branch_id": a, "target_branch_id": w.main, "title": "x"}, status=403)
    rv = w.post(f"/api/documents/{w.draft['id']}/reviews", "arjun", {"source_branch_id": a, "target_branch_id": w.main, "title": "x", "submit": False})
    assert rv["status"] == "draft"
    rv = w.post(f"/api/reviews/{rv['id']}/submit", "arjun", {"body": ""})
    rv = w.post(f"/api/reviews/{rv['id']}/request-changes", "kabir", {"body": "Please cite the client instruction"})
    assert rv["status"] == "changes_requested"
    rv = w.post(f"/api/reviews/{rv['id']}/submit", "arjun", {"body": "Done"})
    assert rv["status"] == "in_review" and any(e["action"] == "resubmitted" for e in rv["events"])
    w.get(f"/api/reviews/{rv['id']}", "leena", status=404)


def test_branches_of_other_documents_cannot_be_paired(client):
    w = World(client)
    other = w.post(f"/api/matters/{w.sah}/drafts", "arjun", {"name": "Unrelated"})
    ob = w.get(f"/api/documents/{other['id']}/branches", "arjun")[0]["id"]
    # branches of different documents cannot even be paired
    w.post(f"/api/documents/{w.draft['id']}/reviews", "arjun", {"source_branch_id": ob, "target_branch_id": w.main, "title": "x"}, status=404)


def test_discard_returns_live_text_to_last_saved_version(client):
    w = World(client)
    edit(client, w, "arjun", w.team, "INR 3,000,000", "Unsaved scribble")
    assert w.get(f"/api/branches/{w.team}", "arjun")["dirty"] is True
    w.post(f"/api/branches/{w.team}/discard", "kabir", {"confirm": True}, status=403)
    w.post(f"/api/branches/{w.team}/discard", "arjun", {"confirm": True})
    assert w.get(f"/api/branches/{w.team}", "arjun")["dirty"] is False
    assert "Unsaved scribble" not in str(w.working(w.team))
