"""Real-time collaboration hub: Yjs over an authenticated WebSocket, inside the API process.

Why in-process: the same code path that serves REST requests decides access, so every incoming
edit is checked against the *current* database membership in the same transaction that stores
it, and removing a member closes their sockets immediately. (Single API worker; see docs.)

Protocol (JSON text frames, binary Yjs payloads base64-encoded):
  C→S {"t":"auth","token"}                    first frame; token never goes in the URL/logs
  S→C {"t":"welcome","user","can_edit","branch"}
  C→S {"t":"sync","sv"}                       client state vector
  S→C {"t":"sync","update","sv","blocks"}     what the client is missing + server paragraph texts
  C→S {"t":"update","id","update"}            id is a client-generated UUID (idempotency key)
  S→C {"t":"ack","id","status"}               only after the DB commit → client may show "Saved"
  S→C {"t":"update","update","origin"}        broadcast of others' edits
  C↔S {"t":"awareness","update","client"}     cursors/selection relay
  S→C {"t":"presence","users"}                authoritative list of connected collaborators
  C→S {"t":"conflicts","items":[...]}         same paragraph edited offline on both sides
  S→C {"t":"conflict"|"conflict_resolved"|"head"|"reset"|"error"}
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Awaitable, Callable

import pycrdt as Y
from fastapi import HTTPException, WebSocket, WebSocketDisconnect
from sqlalchemy import func, select

from . import docmodel as dm
from . import ydoc
from .db import SessionLocal
from .deps import audit, user_from_token
from .models import Branch, CollabConflict, CollabUpdate, Document, User, WorkingCopy
from .permissions import matter_access

log = logging.getLogger("lex.collab")

COLORS = ["#2563eb", "#db2777", "#16a34a", "#ea580c", "#7c3aed", "#0891b2", "#ca8a04"]
COMPACT_AFTER = 200


def b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def unb64(s: str) -> bytes:
    return base64.b64decode(s)


@dataclass(eq=False)
class Conn:
    ws: WebSocket
    user_id: str
    user_name: str
    matter_id: str
    branch_id: str
    can_edit: bool
    color: str
    awareness_clients: set[int] = field(default_factory=set)

    async def send(self, msg: dict) -> None:
        try:
            await self.ws.send_text(json.dumps(msg))
        except Exception:
            pass


@dataclass(eq=False)
class Room:
    branch_id: str
    doc: Y.Doc
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    conns: set[Conn] = field(default_factory=set)


# ------------------------------------------------------------------ DB helpers (run in threads)
def _load_state(branch_id: str) -> tuple[bytes | None, list[bytes], int]:
    with SessionLocal() as db:
        wc = db.get(WorkingCopy, branch_id)
        if wc is None:
            return None, [], 0
        rows = db.execute(
            select(CollabUpdate.id, CollabUpdate.update)
            .where(CollabUpdate.branch_id == branch_id, CollabUpdate.id > wc.upto_update_id)
            .order_by(CollabUpdate.id)
        ).all()
        return wc.snapshot, [r[1] for r in rows], (rows[-1][0] if rows else wc.upto_update_id)


def _compact(branch_id: str, snapshot: bytes, upto: int) -> None:
    with SessionLocal() as db:
        wc = db.get(WorkingCopy, branch_id)
        if wc is not None and upto > wc.upto_update_id:
            wc.snapshot, wc.upto_update_id, wc.updated_at = snapshot, upto, datetime.now(timezone.utc)
            db.commit()


def edit_permission(db, user: User, branch_id: str) -> tuple[bool, str]:
    """Fresh check used for every incoming collaborative change."""
    branch = db.get(Branch, branch_id)
    if branch is None:
        return False, "not_found"
    doc = db.get(Document, branch.document_id)
    access = matter_access(db, user, doc.matter_id) if doc else None
    if access is None:
        return False, "revoked"
    if not access.can("edit"):
        return False, "read_only"
    if branch.protected:
        return False, "protected"
    return True, "ok"


def _persist_client_update(user_id: str, branch_id: str, update_id: str, update: bytes) -> str:
    """Returns saved | duplicate | revoked | read_only | protected | not_found."""
    with SessionLocal() as db:
        user = db.get(User, user_id)
        ok, why = edit_permission(db, user, branch_id) if user else (False, "revoked")
        if not ok:
            if why == "revoked":
                branch = db.get(Branch, branch_id)
                doc = db.get(Document, branch.document_id) if branch else None
                audit(db, user, "collab.update", outcome="denied", matter_id=doc.matter_id if doc else None,
                      branch_id=branch_id, reason=why)
                db.commit()
            return why
        exists = db.scalar(
            select(func.count()).select_from(CollabUpdate)
            .where(CollabUpdate.branch_id == branch_id, CollabUpdate.client_update_id == update_id)
        )
        if exists:
            return "duplicate"
        db.add(CollabUpdate(branch_id=branch_id, client_update_id=update_id, user_id=user_id, update=update))
        db.commit()
        return "saved"


def persist_server_update(db, branch_id: str, update: bytes, update_id: str, user_id: str | None) -> None:
    """Called inside a caller's transaction (merge/restore/AI) so the Yjs change commits atomically
    with the revision records."""
    db.add(CollabUpdate(branch_id=branch_id, client_update_id=update_id, user_id=user_id, update=update))


# ------------------------------------------------------------------ hub
class Hub:
    def __init__(self) -> None:
        self.rooms: dict[str, Room] = {}
        self.event_conns: dict[str, set[WebSocket]] = {}
        self._room_locks: dict[str, asyncio.Lock] = {}
        self.loop: asyncio.AbstractEventLoop | None = None

    # -------------------------------------------------- rooms
    async def room(self, branch_id: str) -> Room:
        r = self.rooms.get(branch_id)
        if r is not None:
            return r
        lock = self._room_locks.setdefault(branch_id, asyncio.Lock())
        async with lock:
            r = self.rooms.get(branch_id)
            if r is None:
                snapshot, updates, upto = await asyncio.to_thread(_load_state, branch_id)
                doc = ydoc.load_doc(snapshot, updates)
                if len(updates) > COMPACT_AFTER:
                    await asyncio.to_thread(_compact, branch_id, doc.get_update(), upto)
                r = Room(branch_id=branch_id, doc=doc)
                self.rooms[branch_id] = r
        return r

    async def get_blocks(self, branch_id: str) -> dict:
        r = await self.room(branch_id)
        return ydoc.to_blocks(r.doc)

    async def run_edit(
        self,
        branch_id: str,
        mutate: Callable[[Y.Doc], None],
        persist: Callable[[bytes], object],
    ):
        """Server-originated change (merge/restore/AI accept): mutate a clone, let `persist`
        store the resulting Yjs update together with its revision records in ONE transaction,
        and only then apply it to the live document and broadcast it."""
        r = await self.room(branch_id)
        async with r.lock:
            sv = r.doc.get_state()
            c = ydoc.clone(r.doc)
            mutate(c)
            upd = c.get_update(sv)
            result = await asyncio.to_thread(persist, upd)
            r.doc.apply_update(upd)
            await self._broadcast(r, {"t": "update", "update": b64(upd), "origin": "server"})
            return result

    async def notify_branch(self, branch_id: str, msg: dict) -> None:
        r = self.rooms.get(branch_id)
        if r:
            await self._broadcast(r, msg)

    async def _broadcast(self, r: Room, msg: dict, exclude: Conn | None = None) -> None:
        for c in list(r.conns):
            if c is not exclude:
                await c.send(msg)

    async def _presence(self, r: Room) -> None:
        users: dict[str, dict] = {}
        for c in r.conns:
            u = users.setdefault(c.user_id, {"id": c.user_id, "name": c.user_name, "color": c.color,
                                             "can_edit": c.can_edit, "connections": 0})
            u["connections"] += 1
        await self._broadcast(r, {"t": "presence", "users": list(users.values())})

    # -------------------------------------------------- access changes
    async def access_changed(self, user_id: str, matter_id: str, still_has_access: bool) -> None:
        """Called after a membership change: close or downgrade that user's live sessions."""
        for r in list(self.rooms.values()):
            for c in list(r.conns):
                if c.user_id == user_id and c.matter_id == matter_id:
                    if not still_has_access:
                        await c.send({"t": "error", "code": "revoked",
                                      "message": "Your access to this case was removed. Unsent changes were not saved."})
                        await self._drop(r, c, close_code=4403)
                    else:
                        await c.send({"t": "role_changed"})
                        await self._drop(r, c, close_code=4409)
        for ws in list(self.event_conns.get(user_id, ())):
            try:
                await ws.send_text(json.dumps({"t": "access_changed", "matter_id": matter_id,
                                               "has_access": still_has_access}))
            except Exception:
                pass

    async def _drop(self, r: Room, c: Conn, close_code: int = 1000) -> None:
        if c in r.conns:
            r.conns.discard(c)
            if c.awareness_clients:
                await self._broadcast(r, {"t": "awareness_remove", "clients": sorted(c.awareness_clients)})
            await self._presence(r)
        try:
            await c.ws.close(code=close_code)
        except Exception:
            pass

    async def sweep(self) -> None:
        """Belt-and-braces: re-verify every open connection periodically (catches access changes
        made outside this process, e.g. directly in the database)."""
        while True:
            await asyncio.sleep(10)
            for r in list(self.rooms.values()):
                for c in list(r.conns):
                    ok = await asyncio.to_thread(self._still_allowed, c.user_id, c.matter_id)
                    if not ok:
                        await c.send({"t": "error", "code": "revoked",
                                      "message": "Your access to this case was removed."})
                        await self._drop(r, c, close_code=4403)

    @staticmethod
    def _still_allowed(user_id: str, matter_id: str) -> bool:
        with SessionLocal() as db:
            u = db.get(User, user_id)
            return bool(u and matter_access(db, u, matter_id))

    # -------------------------------------------------- websocket endpoints
    async def _authenticate(self, ws: WebSocket) -> User | None:
        try:
            first = json.loads(await asyncio.wait_for(ws.receive_text(), timeout=10))
        except Exception:
            await ws.close(code=4401)
            return None
        token = first.get("token") if first.get("t") == "auth" else None

        def check():
            with SessionLocal() as db:
                try:
                    user, _ = user_from_token(db, token or "")
                    return user
                except HTTPException:
                    return None

        user = await asyncio.to_thread(check)
        if user is None:
            await ws.send_text(json.dumps({"t": "error", "code": "auth", "message": "Please sign in again."}))
            await ws.close(code=4401)
        return user

    async def events_endpoint(self, ws: WebSocket) -> None:
        await ws.accept()
        user = await self._authenticate(ws)
        if user is None:
            return
        self.event_conns.setdefault(user.id, set()).add(ws)
        try:
            await ws.send_text(json.dumps({"t": "welcome"}))
            while True:
                await ws.receive_text()
        except WebSocketDisconnect:
            pass
        finally:
            self.event_conns.get(user.id, set()).discard(ws)

    async def collab_endpoint(self, ws: WebSocket, branch_id: str) -> None:
        await ws.accept()
        user = await self._authenticate(ws)
        if user is None:
            return

        def access():
            with SessionLocal() as db:
                branch = db.get(Branch, branch_id)
                doc = db.get(Document, branch.document_id) if branch else None
                acc = matter_access(db, user, doc.matter_id) if doc else None
                if acc is None:
                    audit(db, user, "collab.connect", outcome="denied", branch_id=branch_id)
                    db.commit()
                    return None
                return {"matter_id": doc.matter_id, "document_id": doc.id, "name": branch.name,
                        "protected": branch.protected, "can_edit": acc.can("edit") and not branch.protected,
                        "head_revision_id": branch.head_revision_id}

        info = await asyncio.to_thread(access)
        if info is None:
            # Same answer whether the branch does not exist or access was removed (no existence leak).
            await ws.send_text(json.dumps({"t": "error", "code": "revoked",
                                           "message": "You do not have access to this document. Unsent changes were NOT saved."}))
            await ws.close(code=4403)
            return
        r = await self.room(branch_id)
        conn = Conn(ws=ws, user_id=user.id, user_name=user.name, matter_id=info["matter_id"], branch_id=branch_id,
                    can_edit=info["can_edit"], color=COLORS[hash(user.id) % len(COLORS)])
        await conn.send({"t": "welcome", "user": {"id": user.id, "name": user.name, "color": conn.color},
                         "can_edit": conn.can_edit, "branch": {"id": branch_id, **info}})
        r.conns.add(conn)
        await self._presence(r)
        try:
            while True:
                raw = await ws.receive_text()
                msg = json.loads(raw)
                t = msg.get("t")
                if t == "sync":
                    async with r.lock:
                        sv = unb64(msg["sv"]) if msg.get("sv") else None
                        upd = r.doc.get_update(sv) if sv else r.doc.get_update()
                        blocks = {b["id"]: dm.block_text(b) for b in ydoc.to_blocks(r.doc)["blocks"]}
                        await conn.send({"t": "sync", "update": b64(upd), "sv": b64(r.doc.get_state()), "blocks": blocks})
                elif t == "update":
                    await self._on_update(r, conn, msg)
                    if conn not in r.conns:
                        return
                elif t == "awareness":
                    if isinstance(msg.get("client"), int):
                        conn.awareness_clients.add(msg["client"])
                    await self._broadcast(r, {"t": "awareness", "update": msg.get("update")}, exclude=conn)
                elif t == "conflicts":
                    await self._on_conflicts(r, conn, msg.get("items") or [])
                elif t == "ping":
                    await conn.send({"t": "pong"})
        except (WebSocketDisconnect, RuntimeError):
            pass
        except Exception:
            log.exception("collab connection error")
        finally:
            if conn in r.conns:
                r.conns.discard(conn)
                if conn.awareness_clients:
                    await self._broadcast(r, {"t": "awareness_remove", "clients": sorted(conn.awareness_clients)})
                await self._presence(r)

    async def _on_update(self, r: Room, conn: Conn, msg: dict) -> None:
        update_id = str(msg.get("id") or "")[:80]
        try:
            upd = unb64(msg["update"])
        except Exception:
            await conn.send({"t": "error", "code": "bad_update", "message": "Malformed update"})
            return
        if not update_id:
            await conn.send({"t": "error", "code": "bad_update", "message": "Missing update id"})
            return
        async with r.lock:
            status = await asyncio.to_thread(_persist_client_update, conn.user_id, r.branch_id, update_id, upd)
            if status == "saved":
                try:
                    r.doc.apply_update(upd)
                except Exception:
                    log.exception("could not apply stored update; reloading room")
                    self.rooms.pop(r.branch_id, None)
                await self._broadcast(r, {"t": "update", "update": msg["update"], "origin": conn.user_id}, exclude=conn)
        if status in ("saved", "duplicate"):
            await conn.send({"t": "ack", "id": update_id, "status": status})
        elif status == "revoked":
            await conn.send({"t": "error", "code": "revoked", "id": update_id,
                             "message": "Your access to this case was removed. This change was NOT saved."})
            await self._drop(r, conn, close_code=4403)
        else:
            await conn.send({"t": "nack", "id": update_id, "code": status,
                             "message": "This branch is read-only for you. The change was not saved."})

    async def _on_conflicts(self, r: Room, conn: Conn, items: list[dict]) -> None:
        def store():
            with SessionLocal() as db:
                user = db.get(User, conn.user_id)
                ok, _ = edit_permission(db, user, r.branch_id)
                if not ok:
                    return []
                created = []
                for it in items[:50]:
                    c = CollabConflict(
                        branch_id=r.branch_id,
                        block_id=str(it.get("block_id", ""))[:64],
                        base_text=str(it.get("base", "")),
                        versions=[
                            {"user_id": conn.user_id, "user_name": conn.user_name, "label": "offline edit",
                             "text": str(it.get("mine", ""))},
                            {"user_id": None, "user_name": str(it.get("theirs_by") or "another user"),
                             "label": "already saved", "text": str(it.get("theirs", ""))},
                        ],
                    )
                    db.add(c)
                    db.flush()
                    created.append(conflict_json(c))
                branch = db.get(Branch, r.branch_id)
                doc = db.get(Document, branch.document_id)
                audit(db, user, "collab.conflict_detected", matter_id=doc.matter_id, document_id=doc.id,
                      branch_id=r.branch_id, count=len(created))
                db.commit()
                return created

        for c in await asyncio.to_thread(store):
            await self._broadcast(r, {"t": "conflict", "conflict": c})


def conflict_json(c: CollabConflict) -> dict:
    return {"id": c.id, "branch_id": c.branch_id, "block_id": c.block_id, "base_text": c.base_text,
            "versions": c.versions, "status": c.status, "resolution": c.resolution,
            "resolved_by": c.resolved_by, "created_at": c.created_at.isoformat() if c.created_at else None}


hub = Hub()


def run_on_loop(coro_fn: Callable[..., Awaitable], *args):
    """Call a hub coroutine from a synchronous FastAPI endpoint (running in a worker thread)."""
    import anyio.from_thread

    return anyio.from_thread.run(coro_fn, *args)
