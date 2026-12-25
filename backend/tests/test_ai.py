"""Task 05: one selected-text rewrite action, demo provider, all eight ai_cases.json scenarios.
The scenarios only script *timing*; every outcome below comes from the generic checks."""
from __future__ import annotations

from sqlalchemy import select

from app import docmodel as dm
from app.db import SessionLocal
from app.models import Matter

from .helpers import CollabClient, World, wait_for

SEL = "The Seller’s aggregate liability under this agreement shall not exceed INR 3,000,000."


def start(w, who, branch, scenario, selection=SEL, needle="INR 3,000,000", status=200):
    blk = w.block_by_text(branch, needle)
    off = max(dm.block_text(blk).find(selection), 0)
    return w.post(f"/api/branches/{branch}/ai/rewrite", who, {
        "block_id": blk["id"], "selection": selection, "offset": off, "scenario": scenario,
        "instruction": "Make this clause clearer without changing the liability amount."}, status=status)


def req(w, rid, who="arjun"):
    return w.get(f"/api/ai/requests/{rid}", who)


def wait_status(w, rid, *statuses, who="arjun"):
    return wait_for(lambda: (r := req(w, rid, who)) and r["status"] in statuses and r)


def wait_running_held(w, rid):
    return wait_for(lambda: (r := req(w, rid)) and r["status"] == "running" and r["progress"] >= 50 and r)


def test_normal_accept_is_a_normal_revision_then_undo(client):
    w = World(client)
    head0 = w.head(w.team)
    r = start(w, "arjun", w.team, "NORMAL")
    assert r["status"] == "queued" and r["input_revision"]["id"] == head0  # input version recorded
    r = wait_status(w, r["id"], "waiting_for_review")
    assert r["proposal"] == "The Seller’s total liability under this agreement is limited to INR 3,000,000."
    assert "3,000,000" in r["proposal"]  # amount preserved
    assert w.head(w.team) == head0       # nothing applied without acceptance
    assert SEL in dm.block_text(w.block_by_text(w.team, "INR 3,000,000"))
    out = w.post(f"/api/ai/requests/{r['id']}/accept", "arjun", {"idempotency_key": "acc-1"})
    rev = out["revision"]
    assert rev["kind"] == "ai" and rev["parents"] == [head0] and rev["author"]["name"] == "Arjun Rao"
    assert "is limited to INR 3,000,000" in dm.block_text(w.block_by_text(w.team, "INR 3,000,000"))
    again = w.post(f"/api/ai/requests/{r['id']}/accept", "arjun", {"idempotency_key": "acc-1"})
    assert again["already_applied"] and w.head(w.team) == rev["id"]   # no repeated effect
    w.post(f"/api/ai/requests/{r['id']}/undo", "arjun")
    assert SEL in dm.block_text(w.block_by_text(w.team, "INR 3,000,000"))
    revs = w.get(f"/api/documents/{w.draft['id']}/revisions", "arjun")
    assert [x["kind"] for x in revs[:2]] == ["ai", "ai"]               # undo is a new version too
    r2 = wait_status(w, start(w, "arjun", w.team, "NORMAL")["id"], "waiting_for_review")
    assert w.post(f"/api/ai/requests/{r2['id']}/reject", "arjun")["outcome"] == "rejected"
    w.post(f"/api/ai/requests/{r2['id']}/feedback", "arjun", {"rating": "down", "note": "too informal"})


def test_delayed_result_does_not_overwrite_newer_text(client):
    w = World(client)
    r = start(w, "arjun", w.team, "DELAYED_RESULT")
    wait_running_held(w, r["id"])
    # meanwhile the lawyer edits that sentence and saves
    c = CollabClient(client, w.tokens["arjun"], w.team)
    blk = w.block_by_text(w.team, "INR 3,000,000")
    newer = "The Seller’s aggregate liability under this agreement shall not exceed INR 4,000,000."
    c.send_update(c.edit_block(blk["id"], newer))
    c.recv_until("ack"); c.close()
    w.commit(w.team, "arjun", "Cap 4M")
    w.post(f"/api/ai/requests/{r['id']}/demo/deliver", "arjun")       # the earlier reply arrives now
    r = wait_status(w, r["id"], "waiting_for_review")
    assert r["outcome"] == "stale"
    w.post(f"/api/ai/requests/{r['id']}/accept", "arjun", {}, status=409)
    assert dm.block_text(w.block_by_text(w.team, "INR 4,000,000")) == newer   # newer draft untouched
    # fresh proposal from the current text
    r = w.post(f"/api/ai/requests/{r['id']}/retry", "arjun", {"refresh_input": True})
    assert r["selection"] == newer and r["current_attempt_no"] == 2
    w.post(f"/api/ai/requests/{r['id']}/demo/deliver", "arjun")
    r = wait_status(w, r["id"], "waiting_for_review")
    assert r["outcome"] is None and "INR 4,000,000" in r["proposal"]


def test_duplicate_result_applied_once(client):
    w = World(client)
    r = start(w, "arjun", w.team, "DUPLICATE_RESULT")
    r = wait_for(lambda: (x := req(w, r["id"])) and x["duplicates_ignored"] == 1 and x)
    assert r["status"] == "waiting_for_review" and len(r["replies"]) == 1
    head0 = w.head(w.team)
    a1 = w.post(f"/api/ai/requests/{r['id']}/accept", "arjun", {})
    a2 = w.post(f"/api/ai/requests/{r['id']}/accept", "arjun", {})
    assert not a1["already_applied"] and a2["already_applied"]
    revs = [x for x in w.get(f"/api/documents/{w.draft['id']}/revisions", "arjun") if x["kind"] == "ai"]
    assert len(revs) == 1 and revs[0]["parents"] == [head0]


def test_cancelled_reply_is_ignored(client):
    w = World(client)
    head0 = w.head(w.team)
    r = start(w, "arjun", w.team, "CANCELLED")
    wait_running_held(w, r["id"])
    assert w.post(f"/api/ai/requests/{r['id']}/cancel", "arjun")["status"] == "cancelled"
    w.post(f"/api/ai/requests/{r['id']}/demo/deliver", "arjun")
    r = wait_for(lambda: (x := req(w, r["id"])) and x["replies"] and x)
    assert r["replies"][0]["decision"] == "ignored_after_cancel" and r["proposal"] is None and r["status"] == "cancelled"
    assert w.head(w.team) == head0


def test_retry_old_reply_is_not_the_new_attempt(client):
    w = World(client)
    r = start(w, "arjun", w.team, "RETRY_OLD_REPLY")
    wait_running_held(w, r["id"])                                          # attempt 1 hangs
    r = w.post(f"/api/ai/requests/{r['id']}/retry", "arjun", {})           # attempt 2
    r = wait_status(w, r["id"], "waiting_for_review")
    assert r["proposal_attempt_no"] == 2
    w.post(f"/api/ai/requests/{r['id']}/demo/deliver", "arjun")           # attempt 1's reply arrives late
    r = wait_for(lambda: (x := req(w, r["id"])) and len(x["replies"]) == 2 and x)
    old = next(x for x in r["replies"] if x["attempt_no"] == 1)
    assert old["decision"] == "ignored_old_attempt"                        # same text, but wrong attempt identity
    assert r["proposal_attempt_no"] == 2 and r["status"] == "waiting_for_review"
    assert [a["status"] for a in r["attempts"]] == ["superseded", "succeeded"]


def test_access_removed_blocks_reply_and_acceptance(client):
    w = World(client)
    r = start(w, "nisha", w.team, "ACCESS_REMOVED")
    rid = r["id"]
    wait_for(lambda: req(w, rid, "maya")["status"] == "running" and req(w, rid, "maya")["progress"] >= 50)
    w.remove("maya", w.sah, "nisha")
    w.post(f"/api/ai/requests/{rid}/demo/deliver", "maya")
    r = wait_status(w, rid, "failed", who="maya")
    assert r["outcome"] == "blocked" and r["proposal"] is None              # reply discarded unseen
    w.post(f"/api/ai/requests/{rid}/accept", "nisha", {}, status=404)      # fresh permission check
    w.get(f"/api/ai/requests/{rid}", "nisha", status=404)


def test_context_removed_is_visible_and_not_applied(client):
    w = World(client)
    ctx = w.get(f"/api/matters/{w.sah}/ai-context", "arjun")["items"]
    assert {c["title"] for c in ctx} >= {"Preserve confidentiality clause"}
    assert not any("negotiation position" in c["title"].lower() for c in ctx)  # Aravali context never leaks in
    r = start(w, "arjun", w.team, "CONTEXT_REMOVED")
    assert any(c["title"] == "Keep liability amount unless instructed" for c in r["context_used"])
    wait_running_held(w, r["id"])
    target = next(c for c in ctx if c["title"] == "Keep liability amount unless instructed")
    w.delete(f"/api/ai-context/{target['id']}", "maya")                     # instruction withdrawn meanwhile
    w.post(f"/api/ai/requests/{r['id']}/demo/deliver", "arjun")
    r = wait_status(w, r["id"], "waiting_for_review")
    assert r["outcome"] == "context_changed" and r["context_changed_now"]
    w.post(f"/api/ai/requests/{r['id']}/accept", "arjun", {}, status=409)
    r = w.post(f"/api/ai/requests/{r['id']}/retry", "arjun", {"refresh_input": True})
    assert all(c["title"] != target["title"] for c in r["context_used"])
    w.post(f"/api/ai/requests/{r['id']}/demo/deliver", "arjun")
    r = wait_status(w, r["id"], "waiting_for_review")
    assert r["outcome"] is None
    w.post(f"/api/ai/requests/{r['id']}/accept", "arjun", {})


def test_failed_then_retry(client):
    w = World(client)
    head0 = w.head(w.team)
    r = wait_status(w, start(w, "arjun", w.team, "FAILED")["id"], "failed")
    assert "503" in r["status_reason"] and w.head(w.team) == head0
    r = w.post(f"/api/ai/requests/{r['id']}/retry", "arjun", {})
    r = wait_status(w, r["id"], "waiting_for_review")
    assert r["proposal_attempt_no"] == 2


def test_ai_permissions_and_provider_policy(client):
    w = World(client)
    start(w, "kabir", w.team, "NORMAL", status=403)
    start(w, "maya", w.main, "NORMAL", status=403)                         # protected branch
    w.post(f"/api/branches/{w.team}/ai/rewrite", "leena", {"block_id": "x", "selection": "x", "offset": 0, "instruction": "x"}, status=404)
    start(w, "arjun", w.team, "NORMAL", selection="text that is not there", status=409)
    with SessionLocal() as db:
        m = db.scalar(select(Matter).where(Matter.code == "A-ACQ-001"))
        m.ai_allowed_providers = []
        db.commit()
    start(w, "arjun", w.team, "NORMAL", status=403)                        # case does not allow this AI service
