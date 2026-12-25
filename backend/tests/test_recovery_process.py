"""Recovery with a real server process: restart after a confirmed save, lost 'Saved' reply + retry,
and a crash in the middle of saving a merge. Also measures edit→other-user latency over real
WebSockets on localhost."""
from __future__ import annotations

import base64
import json
import os
import statistics
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx
import pytest
from websockets.sync.client import connect

from app import docmodel as dm
from app import ydoc

from .helpers import EMAILS

PORT = int(os.environ.get("LEX_TEST_PORT", "8765"))
BASE = f"http://127.0.0.1:{PORT}"
BACKEND = Path(__file__).resolve().parents[1]


def start_server(extra_env: dict | None = None) -> subprocess.Popen:
    env = {**os.environ, **(extra_env or {})}
    p = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(PORT), "--log-level", "warning"],
                         cwd=BACKEND, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(100):
        try:
            if httpx.get(f"{BASE}/api/health", timeout=0.5).status_code == 200:
                return p
        except httpx.HTTPError:
            pass
        time.sleep(0.1)
    p.kill()
    raise RuntimeError("server did not start")


def kill(p: subprocess.Popen) -> None:
    if p.poll() is None:
        p.kill()  # cross-platform hard stop, used to simulate a crash or power loss
    p.wait(10)


def token(who: str) -> str:
    e, pw = EMAILS[who]
    return httpx.post(f"{BASE}/api/auth/login", json={"email": e, "password": pw}).json()["access_token"]


def H(t):
    return {"Authorization": f"Bearer {t}"}


class WsClient:
    def __init__(self, tok, branch):
        self.ws = connect(f"ws://127.0.0.1:{PORT}/ws/collab/{branch}")
        self.doc = ydoc.load_doc(None)
        self.ws.send(json.dumps({"t": "auth", "token": tok}))
        self.until("welcome")
        self.ws.send(json.dumps({"t": "sync", "sv": base64.b64encode(self.doc.get_state()).decode()}))
        self.doc.apply_update(base64.b64decode(self.until("sync")["update"]))

    def until(self, t, timeout=10):
        end = time.time() + timeout
        while time.time() < end:
            m = json.loads(self.ws.recv(timeout=max(0.01, end - time.time())))
            if m["t"] == "update":
                self.doc.apply_update(base64.b64decode(m["update"]))
            if m["t"] == t:
                return m
        raise AssertionError(f"no {t}")

    def edit(self, block_id, text):
        sv = self.doc.get_state()
        ydoc.set_block_runs(self.doc, block_id, [{"text": text, "marks": []}])
        return self.doc.get_update(sv)

    def send(self, upd, uid):
        self.ws.send(json.dumps({"t": "update", "id": uid, "update": base64.b64encode(upd).decode()}))


def ids(tok):
    ms = {m["code"]: m for m in httpx.get(f"{BASE}/api/matters", headers=H(tok)).json()}
    tree = httpx.get(f"{BASE}/api/matters/{ms['A-ACQ-001']['id']}/tree", headers=H(tok)).json()
    draft = next(d for d in tree["documents"] if d["kind"] == "draft")
    br = {b["name"]: b["id"] for b in draft["branches"]}
    return draft["id"], br["main"], br["team-draft"]


def working(tok, branch):
    return httpx.get(f"{BASE}/api/branches/{branch}/working", headers=H(tok)).json()["content"]


@pytest.fixture()
def fresh(seeded):
    yield
    os.environ.pop("LEX_CRASH_POINT", None)


def test_restart_after_lost_ack_keeps_edit_once_and_measures_latency(fresh):
    srv = start_server()
    try:
        ta, tn = token("arjun"), token("nisha")
        doc_id, main, team = ids(ta)
        blk = next(b for b in working(ta, team)["blocks"] if "INR 3,000,000" in dm.block_text(b))
        a, n = WsClient(ta, team), WsClient(tn, team)
        # latency: Arjun types, Nisha sees it (real WebSockets on localhost)
        samples = []
        for i in range(20):
            t0 = time.perf_counter()
            a.send(a.edit(blk["id"], f"Latency probe {i}"), str(uuid.uuid4()))
            n.until("update")
            samples.append((time.perf_counter() - t0) * 1000)
            a.until("ack")
        print(f"\n[latency] edit → other user over WebSocket: median {statistics.median(samples):.1f} ms, "
              f"max {max(samples):.1f} ms (n={len(samples)})")
        Path(BACKEND / ".latency.txt").write_text(f"median_ms={statistics.median(samples):.1f} max_ms={max(samples):.1f} n=20\n")
        # the edit that matters: saved by the server, but its "Saved" reply is lost
        text = "The Seller’s aggregate liability under this agreement shall not exceed INR 4,000,000."
        upd, uid = a.edit(blk["id"], text), str(uuid.uuid4())
        a.send(upd, uid)
        a.until("ack")             # server committed... and the browser never sees this (we ignore it)
        commit_key = str(uuid.uuid4())
        r1 = httpx.post(f"{BASE}/api/branches/{team}/commit", headers=H(ta), json={"message": "Cap 4M", "idempotency_key": commit_key}).json()
    finally:
        kill(srv)                  # crash right after
    srv = start_server()
    try:
        a = WsClient(ta, team)
        a.send(upd, uid)                                           # browser retries the same change
        assert a.until("ack")["status"] == "duplicate"             # recognised; stored once
        r2 = httpx.post(f"{BASE}/api/branches/{team}/commit", headers=H(ta), json={"message": "Cap 4M", "idempotency_key": commit_key}).json()
        assert r2["revision"]["id"] == r1["revision"]["id"] and not r2["created"]
        blocks = working(ta, team)["blocks"]
        assert dm.block_text(next(b for b in blocks if b["id"] == blk["id"])) == text
        assert sum(dm.block_text(b).count("INR 4,000,000") for b in blocks) == 1
        revs = httpx.get(f"{BASE}/api/documents/{doc_id}/revisions", headers=H(ta)).json()
        assert sum(1 for r in revs if r["message"] == "Cap 4M") == 1
    finally:
        kill(srv)


def test_crash_during_merge_leaves_intact_state_then_merge_succeeds(fresh):
    srv = start_server()
    try:
        ta, tm = token("arjun"), token("maya")
        doc_id, main, team = ids(ta)
        r1 = httpx.get(f"{BASE}/api/branches/{main}", headers=H(ta)).json()["head"]["id"]
        br = httpx.post(f"{BASE}/api/documents/{doc_id}/branches", headers=H(ta), json={"name": "crash-test", "from_revision_id": r1}).json()["id"]
        blk = next(b for b in working(ta, br)["blocks"] if "INR 3,000,000" in dm.block_text(b))
        c = WsClient(ta, br)
        c.send(c.edit(blk["id"], "Cap INR 4,000,000."), str(uuid.uuid4()))
        c.until("ack")
        httpx.post(f"{BASE}/api/branches/{br}/commit", headers=H(ta), json={"message": "cap"})
        rv = httpx.post(f"{BASE}/api/documents/{doc_id}/reviews", headers=H(ta), json={"source_branch_id": br, "target_branch_id": main, "title": "t"}).json()
        rv = httpx.post(f"{BASE}/api/reviews/{rv['id']}/preview", headers=H(tm)).json()
        rv = httpx.post(f"{BASE}/api/reviews/{rv['id']}/approve", headers=H(tm), json={"preview_id": rv["preview"]["id"]}).json()
        assert rv["status"] == "approved"
        n_revs = len(httpx.get(f"{BASE}/api/documents/{doc_id}/revisions", headers=H(ta)).json())
    finally:
        kill(srv)
    srv = start_server({"LEX_CRASH_POINT": "merge_before_commit"})
    try:
        with pytest.raises(httpx.HTTPError):
            httpx.post(f"{BASE}/api/reviews/{rv['id']}/merge", headers=H(ta), json={"idempotency_key": "mk"}, timeout=10)
        srv.wait(10)
        assert srv.returncode == 17          # the process died inside the merge transaction
    finally:
        kill(srv)
    srv = start_server()
    try:
        after = httpx.get(f"{BASE}/api/reviews/{rv['id']}", headers=H(ta)).json()
        assert after["status"] == "approved" and after["merge"] is None          # intact pre-merge state
        assert after["target"]["head"]["id"] == r1
        assert len(httpx.get(f"{BASE}/api/documents/{doc_id}/revisions", headers=H(ta)).json()) == n_revs
        assert "INR 3,000,000" in dm.block_text(next(b for b in working(ta, main)["blocks"] if b["id"] == blk["id"]))
        done = httpx.post(f"{BASE}/api/reviews/{rv['id']}/merge", headers=H(ta), json={"idempotency_key": "mk"}).json()
        assert done["review"]["status"] == "merged" and done["review"]["merge"]["base_rev_id"] == r1
        assert "INR 4,000,000" in dm.block_text(next(b for b in working(ta, main)["blocks"] if b["id"] == blk["id"]))
    finally:
        kill(srv)
