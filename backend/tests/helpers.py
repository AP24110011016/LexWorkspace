from __future__ import annotations

import base64
import json
import time
import uuid

import pycrdt as Y

from app import docmodel as dm
from app import ydoc
from app.cli import DEMO_PASSWORDS

EMAILS = {
    "maya": ("maya@mehtarao.example", DEMO_PASSWORDS["A-PARTNER"]),
    "arjun": ("arjun@mehtarao.example", DEMO_PASSWORDS["A-EDITOR-1"]),
    "nisha": ("nisha@mehtarao.example", DEMO_PASSWORDS["A-EDITOR-2"]),
    "kabir": ("kabir@reviewer.example", DEMO_PASSWORDS["A-REVIEWER"]),
    "leena": ("leena@iyermenon.example", DEMO_PASSWORDS["B-MEMBER"]),
}


class World:
    """Logged-in users and the ids of seeded objects, discovered through the API itself."""

    def __init__(self, client):
        self.c = client
        self.tokens = {k: self.login(k) for k in EMAILS}
        self.ids = {u: self.get("/api/auth/me", u)["user"]["id"] for u in EMAILS}
        ms = {m["code"]: m for m in self.get("/api/matters", "maya")}
        self.sah, self.ara = ms["A-ACQ-001"]["id"], ms["A-RESTRICTED-002"]["id"]
        self.mal = self.get("/api/matters", "leena")[0]["id"]
        tree = self.get(f"/api/matters/{self.sah}/tree", "maya")
        self.sah_docs = tree["documents"]
        self.draft = next(d for d in tree["documents"] if d["kind"] == "draft")
        self.main = next(b["id"] for b in self.draft["branches"] if b["name"] == "main")
        self.team = next(b["id"] for b in self.draft["branches"] if b["name"] == "team-draft")
        self.by_key = {d["source_key"]: d for d in tree["documents"] if d["source_key"]}
        self.aravali_brief = self.get(f"/api/matters/{self.ara}/tree", "maya")["documents"][0]
        self.malabar_doc = self.get(f"/api/matters/{self.mal}/tree", "leena")["documents"][0]

    def login(self, who):
        e, p = EMAILS[who]
        r = self.c.post("/api/auth/login", json={"email": e, "password": p})
        assert r.status_code == 200, r.text
        return r.json()["access_token"]

    def h(self, who):
        return {"Authorization": f"Bearer {self.tokens[who]}"}

    def get(self, path, who, status=200):
        r = self.c.get(path, headers=self.h(who))
        assert r.status_code == status, (path, r.status_code, r.text)
        return r.json() if r.headers.get("content-type", "").startswith("application/json") else r

    def post(self, path, who, json_=None, status=200, **kw):
        r = self.c.post(path, headers=self.h(who), json=json_, **kw)
        assert r.status_code == status, (path, r.status_code, r.text)
        return r.json() if r.headers.get("content-type", "").startswith("application/json") else r

    def patch(self, path, who, json_=None, status=200):
        r = self.c.patch(path, headers=self.h(who), json=json_)
        assert r.status_code == status, (path, r.status_code, r.text)
        return r.json()

    def delete(self, path, who, status=200):
        r = self.c.delete(path, headers=self.h(who))
        assert r.status_code == status, (path, r.status_code, r.text)
        return r.json()

    # ---------------------------------------------------------------- drafts
    def working(self, branch, who="maya"):
        return self.get(f"/api/branches/{branch}/working", who)["content"]

    def block_by_text(self, branch, needle, who="maya"):
        return next(b for b in self.working(branch, who)["blocks"] if needle in dm.block_text(b))

    def new_branch(self, name, from_rev, who="arjun"):
        return self.post(f"/api/documents/{self.draft['id']}/branches", who, {"name": name, "from_revision_id": from_rev})["id"]

    def head(self, branch, who="maya"):
        return self.get(f"/api/branches/{branch}", who)["head"]["id"]

    def commit(self, branch, who, message="save", key=None):
        return self.post(f"/api/branches/{branch}/commit", who, {"message": message, "idempotency_key": key})

    def remove(self, who_by, matter, user):
        return self.delete(f"/api/matters/{matter}/members/{self.ids[user]}", who_by)


OPEN_CLIENTS: list = []


class CollabClient:
    """Minimal Yjs client speaking the LexWorkspace collaboration protocol (pycrdt is
    binary-compatible with the browser's Yjs)."""

    def __init__(self, client, token, branch):
        self.ctx = client.websocket_connect(f"/ws/collab/{branch}")
        self.ws = self.ctx.__enter__()
        OPEN_CLIENTS.append(self)
        self.doc = ydoc.load_doc(None)
        self.backlog: list[dict] = []
        self.ws.send_text(json.dumps({"t": "auth", "token": token}))
        self.welcome = self.recv_until("welcome", "error")
        if self.welcome["t"] == "welcome":
            self.ws.send_text(json.dumps({"t": "sync", "sv": base64.b64encode(self.doc.get_state()).decode()}))
            self.sync = self.recv_until("sync")
            self.doc.apply_update(base64.b64decode(self.sync["update"]))

    def recv(self, timeout=10.0):
        """Receive with a timeout (the test client's receive blocks forever otherwise)."""
        import concurrent.futures

        ex = concurrent.futures.ThreadPoolExecutor(1)
        fut = ex.submit(self.ws.receive_text)
        try:
            return json.loads(fut.result(timeout=timeout))
        except concurrent.futures.TimeoutError:
            raise AssertionError("timed out waiting for a websocket message")
        finally:
            ex.shutdown(wait=False)

    def recv_until(self, *types, limit=60):
        """Return the next message of one of `types`; other messages are kept in a backlog
        (updates are applied to the local doc as they arrive)."""
        for i, m in enumerate(self.backlog):
            if m["t"] in types:
                return self.backlog.pop(i)
        for _ in range(limit):
            m = self.recv()
            if m["t"] == "update":
                self.doc.apply_update(base64.b64decode(m["update"]))
            if m["t"] in types:
                return m
            self.backlog.append(m)
        raise AssertionError(f"no {types}")

    def edit_block(self, block_id, text):
        """Edit a paragraph locally; returns the Yjs update (not yet sent)."""
        sv = self.doc.get_state()
        assert ydoc.set_block_runs(self.doc, block_id, [{"text": text, "marks": []}])
        return self.doc.get_update(sv)

    def send_update(self, update, uid=None):
        uid = uid or str(uuid.uuid4())
        self.ws.send_text(json.dumps({"t": "update", "id": uid, "update": base64.b64encode(update).decode()}))
        return uid

    def texts(self):
        return {b["id"]: dm.block_text(b) for b in ydoc.to_blocks(self.doc)["blocks"]}

    def close(self):
        try:
            self.ctx.__exit__(None, None, None)
        except Exception:
            pass


def wait_for(fn, timeout=8.0, interval=0.1):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(interval)
    raise AssertionError("condition not met in time")


__all__ = ["Y"]
