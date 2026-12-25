"""Task 03: real-time editing over the authenticated WebSocket, saves/acks, retries, revocation."""
from __future__ import annotations

import json
import time

from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import CollabConflict, CollabUpdate

from .helpers import CollabClient, World


def test_two_users_see_each_others_edits_and_presence(client):
    w = World(client)
    a = CollabClient(client, w.tokens["arjun"], w.team)
    n = CollabClient(client, w.tokens["nisha"], w.team)
    assert a.welcome["can_edit"] and n.welcome["can_edit"]
    pres = a.recv_until("presence")  # Arjun is told Nisha joined
    blk = w.block_by_text(w.team, "takes effect on 15 June 2027")
    t0 = time.perf_counter()
    uid = a.send_update(a.edit_block(blk["id"], "This agreement takes effect on 1 July 2027."))
    n.recv_until("update")  # applied to Nisha's copy on receipt
    latency_ms = (time.perf_counter() - t0) * 1000
    assert n.texts()[blk["id"]] == "This agreement takes effect on 1 July 2027."
    ack = a.recv_until("ack")
    assert ack == {"t": "ack", "id": uid, "status": "saved"}
    # the edit is in the database (ack is only sent after the commit)
    assert "1 July 2027" in w.block_by_text(w.team, "takes effect")["runs"][0]["text"]
    assert pres["t"] == "presence"
    print(f"\n[latency] edit → other user (in-process test client): {latency_ms:.1f} ms")
    a.close(); n.close()


def test_branches_are_isolated(client):
    w = World(client)
    other = w.new_branch("isolated", w.head(w.team))
    a = CollabClient(client, w.tokens["arjun"], w.team)
    blk = w.block_by_text(w.team, "INR 3,000,000")
    a.send_update(a.edit_block(blk["id"], "Team branch text"))
    a.recv_until("ack")
    assert "INR 3,000,000" in [b for b in w.working(other)["blocks"] if b["id"] == blk["id"]][0]["runs"][0]["text"]
    a.close()


def test_lost_ack_retry_is_applied_once(client):
    w = World(client)
    a = CollabClient(client, w.tokens["arjun"], w.team)
    blk = w.block_by_text(w.team, "INR 3,000,000")
    upd = a.edit_block(blk["id"], "The Seller’s aggregate liability shall not exceed INR 4,000,000.")
    uid = a.send_update(upd)
    assert a.recv_until("ack")["status"] == "saved"
    # pretend that ack was lost: the browser sends the same change (same id) again
    a.send_update(upd, uid)
    assert a.recv_until("ack")["status"] == "duplicate"
    with SessionLocal() as db:
        n = db.scalar(select(func.count()).select_from(CollabUpdate).where(CollabUpdate.client_update_id == uid))
    assert n == 1
    # and saving a version twice with the same key creates one revision
    r1 = w.commit(w.team, "arjun", "Liability to 4M", key="k-123")
    r2 = w.commit(w.team, "arjun", "Liability to 4M", key="k-123")
    assert r1["created"] and not r2["created"] and r1["revision"]["id"] == r2["revision"]["id"]
    a.close()


def test_reviewer_is_read_only(client):
    w = World(client)
    k = CollabClient(client, w.tokens["kabir"], w.team)
    assert k.welcome["can_edit"] is False
    blk = w.block_by_text(w.team, "INR 3,000,000")
    uid = k.send_update(k.edit_block(blk["id"], "Kabir tried to edit"))
    nack = k.recv_until("nack")
    assert nack["id"] == uid and nack["code"] == "read_only"
    assert "Kabir" not in json.dumps(w.working(w.team))
    k.close()


def test_outsider_cannot_join_room(client):
    w = World(client)
    lee = CollabClient(client, w.tokens["leena"], w.team)
    assert lee.welcome["t"] == "error" and lee.welcome["code"] == "revoked"
    bad = CollabClient(client, "garbage", w.team)
    assert bad.welcome["t"] == "error" and bad.welcome["code"] == "auth"


def test_access_removed_while_connected_blocks_updates(client):
    w = World(client)
    n = CollabClient(client, w.tokens["nisha"], w.team)
    w.remove("maya", w.sah, "nisha")
    err = n.recv_until("error")
    assert err["code"] == "revoked"
    w.get(f"/api/branches/{w.team}", "nisha", status=404)
    assert "Nisha pending" not in json.dumps(w.working(w.team))
    n.close()


def test_access_removed_while_offline_pending_edit_not_saved(client):
    w = World(client)
    n = CollabClient(client, w.tokens["nisha"], w.team)
    blk = w.block_by_text(w.team, "INR 3,000,000")
    n.edit_block(blk["id"], "Nisha offline edit — INR 5,000,000")            # typed while offline, never acked
    n.close()                                                                 # offline
    w.remove("maya", w.sah, "nisha")                                          # Maya removes access
    again = CollabClient(client, w.tokens["nisha"], w.team)                   # reconnect, old login
    assert again.welcome["t"] == "error" and again.welcome["code"] == "revoked"
    assert "Nisha offline edit" not in json.dumps(w.working(w.team))
    with SessionLocal() as db:  # nothing from Nisha stored after removal
        assert db.scalar(select(func.count()).select_from(CollabUpdate)
                         .where(CollabUpdate.user_id == w.ids["nisha"])) == 0


def test_offline_same_sentence_edits_keep_both(client):
    """Arjun and Nisha both change the same sentence offline. CRDT converges; the conflict record
    keeps both intended texts for a lawyer to choose."""
    w = World(client)
    a = CollabClient(client, w.tokens["arjun"], w.team)
    n = CollabClient(client, w.tokens["nisha"], w.team)
    blk = w.block_by_text(w.team, "takes effect on 15 June 2027")
    base = a.texts()[blk["id"]]
    ua = a.edit_block(blk["id"], "This agreement takes effect on 1 July 2027.")
    un = n.edit_block(blk["id"], "This agreement takes effect on 15 July 2027.")
    # Arjun reconnects first (his edit arrives first)
    a.send_update(ua)
    a.recv_until("ack")
    # Nisha reconnects later: server text differs from her base and from her edit -> conflict
    server_text = w.block_by_text(w.team, "takes effect")
    n.ws.send_text(json.dumps({"t": "conflicts", "items": [{"block_id": blk["id"], "base": base,
                                                           "mine": "This agreement takes effect on 15 July 2027.",
                                                           "theirs": "".join(r["text"] for r in server_text["runs"])}]}))
    n.send_update(un)
    n.recv_until("ack")
    c = n.recv_until("conflict")["conflict"]
    assert {v["text"] for v in c["versions"]} == {"This agreement takes effect on 15 July 2027.",
                                                 "This agreement takes effect on 1 July 2027."}
    # Both copies converge to the same text
    a.recv_until("update")
    assert a.texts()[blk["id"]] == n.texts()[blk["id"]] == "".join(
        r["text"] for r in w.block_by_text(w.team, "takes effect")["runs"])
    # Resolve: chosen text replaces the paragraph for everyone
    w.post(f"/api/conflicts/{c['id']}/resolve", "arjun", {"text": "This agreement takes effect on 1 July 2027.", "choice": "use Arjun"})
    assert w.block_by_text(w.team, "takes effect")["runs"][0]["text"] == "This agreement takes effect on 1 July 2027."
    with SessionLocal() as db:
        assert db.get(CollabConflict, c["id"]).status == "resolved"
    a.close(); n.close()
