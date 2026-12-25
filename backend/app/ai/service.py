"""AI request lifecycle. One gate (`deliver_reply`) handles every reply from every provider:

  duplicate?  → the (request, attempt, reply id) row already exists → ignored, recorded
  cancelled?  → ignored, draft untouched
  old attempt?→ ignored (attempt identity, not text, decides — Q9)
  access?     → fresh membership check for the requester; if removed the reply is discarded
                and its text is not stored
  context?    → hash of the case context used vs. now; changed → visible "context changed",
                cannot be accepted until regenerated
  selection?  → the selected text must still be in the live paragraph; else "stale"
Acceptance re-runs permission/version/selection/context checks and writes a normal revision.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from .. import docmodel as dm
from ..collab import hub
from ..db import SessionLocal
from ..deps import audit
from ..models import AIAttempt, AIContextItem, AIDuplicateEvent, AIReplyEvent, AIRequest, User
from ..permissions import matter_access
from .providers import PROVIDERS, ProviderError, Reply, RewriteInput

log = logging.getLogger("lex.ai")

# request_id -> attempt_no -> release event (demo control for "late" replies)
_releases: dict[str, dict[int, asyncio.Event]] = {}
_tasks: set[asyncio.Task] = set()


def now():
    return datetime.now(timezone.utc)


def context_items(db, matter_id: str) -> list[AIContextItem]:
    return list(db.scalars(select(AIContextItem).where(AIContextItem.matter_id == matter_id,
                                                       AIContextItem.deleted_at.is_(None))
                           .order_by(AIContextItem.created_at)))


def context_fingerprint(items: list[AIContextItem]) -> tuple[list[dict], str]:
    snap = [{"id": i.id, "version": i.version, "title": i.title} for i in items]
    return snap, hashlib.sha256(json.dumps(snap, sort_keys=True).encode()).hexdigest()


def find_selection(paragraph: str, selection: str, offset: int) -> int | None:
    """Offset of the selection in the paragraph now: same place, or a unique occurrence."""
    if paragraph[offset: offset + len(selection)] == selection:
        return offset
    if paragraph.count(selection) == 1:
        return paragraph.index(selection)
    return None


# ------------------------------------------------------------------ runner (event loop)
def schedule(request_id: str, attempt_no: int) -> None:
    loop = hub.loop
    assert loop is not None

    def _start():
        t = loop.create_task(_run(request_id, attempt_no))
        _tasks.add(t)
        t.add_done_callback(_tasks.discard)

    loop.call_soon_threadsafe(_start)


def release(request_id: str) -> int:
    evs = _releases.get(request_id, {})
    for ev in evs.values():
        hub.loop.call_soon_threadsafe(ev.set)
    return len(evs)


async def _run(request_id: str, attempt_no: int) -> None:
    def load():
        with SessionLocal() as db:
            r = db.get(AIRequest, request_id)
            if r is None or r.current_attempt_no != attempt_no or r.status == "cancelled":
                return None
            r.status, r.progress, r.updated_at = "running", 5, now()
            ctx = [{"title": c.title, "body": c.body} for c in context_items(db, r.matter_id)]
            db.commit()
            return RewriteInput(request_id=r.id, attempt_no=attempt_no, instruction=r.instruction,
                                selection=r.selection_text, paragraph=r.block_text, context=ctx, scenario=r.scenario), r.provider

    loaded = await asyncio.to_thread(load)
    if loaded is None:
        return
    inp, provider_name = loaded
    provider = PROVIDERS[provider_name]
    ev = asyncio.Event()
    _releases.setdefault(request_id, {})[attempt_no] = ev

    async def progress(pct: int):
        def upd():
            with SessionLocal() as db:
                r = db.get(AIRequest, request_id)
                if r and r.status == "running" and r.current_attempt_no == attempt_no:
                    r.progress, r.updated_at = pct, now()
                    db.commit()
        await asyncio.to_thread(upd)

    async def deliver(reply: Reply):
        def branch_of():
            with SessionLocal() as db:
                return db.get(AIRequest, request_id).branch_id
        blocks = await hub.get_blocks(await asyncio.to_thread(branch_of))
        await asyncio.to_thread(deliver_reply, request_id, attempt_no, reply, blocks)

    try:
        await provider.run(inp, deliver, progress, ev)
    except ProviderError as e:
        await asyncio.to_thread(_fail, request_id, attempt_no, str(e))
    except Exception:
        log.exception("AI provider crashed")
        await asyncio.to_thread(_fail, request_id, attempt_no, "The AI service failed unexpectedly.")
    finally:
        _releases.get(request_id, {}).pop(attempt_no, None)


def _fail(request_id: str, attempt_no: int, message: str) -> None:
    with SessionLocal() as db:
        r = db.scalar(select(AIRequest).where(AIRequest.id == request_id).with_for_update())
        att = db.scalar(select(AIAttempt).where(AIAttempt.request_id == request_id, AIAttempt.attempt_no == attempt_no))
        if att and att.status == "running":
            att.status, att.error, att.finished_at = "failed", message, now()
        if r and r.current_attempt_no == attempt_no and r.status in ("queued", "running"):
            r.status, r.status_reason, r.updated_at = "failed", message, now()
            audit(db, None, "ai.failed", matter_id=r.matter_id, document_id=r.document_id, branch_id=r.branch_id,
                  ai_request=r.id, attempt=attempt_no)
        db.commit()


# ------------------------------------------------------------------ the gate
def deliver_reply(request_id: str, attempt_no: int, reply: Reply, live_blocks: dict) -> str:
    """Decide what an arriving reply may do. Returns the decision string."""
    with SessionLocal() as db:
        db.add(AIReplyEvent(request_id=request_id, attempt_no=attempt_no, provider_reply_id=reply.reply_id,
                            decision="received"))
        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            db.add(AIDuplicateEvent(request_id=request_id, attempt_no=attempt_no, provider_reply_id=reply.reply_id))
            r = db.get(AIRequest, request_id)
            audit(db, None, "ai.reply_duplicate_ignored", matter_id=r.matter_id, document_id=r.document_id,
                  ai_request=r.id, attempt=attempt_no)
            db.commit()
            return "duplicate_ignored"
        ev = db.scalar(select(AIReplyEvent).where(AIReplyEvent.request_id == request_id,
                                                  AIReplyEvent.attempt_no == attempt_no,
                                                  AIReplyEvent.provider_reply_id == reply.reply_id))
        r = db.scalar(select(AIRequest).where(AIRequest.id == request_id).with_for_update())
        att = db.scalar(select(AIAttempt).where(AIAttempt.request_id == request_id, AIAttempt.attempt_no == attempt_no))

        def finish(decision: str) -> str:
            ev.decision = decision
            audit(db, None, f"ai.reply_{decision}", matter_id=r.matter_id, document_id=r.document_id,
                  branch_id=r.branch_id, ai_request=r.id, attempt=attempt_no)
            db.commit()
            return decision

        if r.status == "cancelled":
            return finish("ignored_after_cancel")
        if attempt_no != r.current_attempt_no:
            return finish("ignored_old_attempt")
        if r.status not in ("queued", "running"):
            return finish("ignored_late")
        if att:
            att.status, att.finished_at = "succeeded", now()
        requester = db.get(User, r.requester_id)
        acc = matter_access(db, requester, r.matter_id) if requester else None
        if acc is None or not acc.can("ai_rewrite"):
            r.status, r.outcome, r.progress = "failed", "blocked", 100
            r.status_reason = "Access was removed while the request was running. The reply was discarded unseen."
            r.proposal_text = None
            r.updated_at = now()
            return finish("blocked_access_removed")
        r.proposal_text, r.proposal_attempt_no, r.progress, r.updated_at = reply.text, attempt_no, 100, now()
        r.status = "waiting_for_review"
        _, ctx_hash = context_fingerprint(context_items(db, r.matter_id))
        if ctx_hash != r.context_hash:
            r.outcome = "context_changed"
            r.status_reason = ("The case instructions used for this request were changed or deleted while it was "
                               "running. Review the change and regenerate before applying.")
            return finish("flagged_context_changed")
        blk = dm.block_map(live_blocks).get(r.block_id)
        if blk is None or find_selection(dm.block_text(blk), r.selection_text, r.selection_offset) is None:
            r.outcome = "stale"
            r.status_reason = ("The selected text was changed after this request started, so this reply was written "
                               "for older text. It cannot overwrite the newer draft — regenerate from the current text.")
            return finish("flagged_stale_selection")
        r.outcome = None
        r.status_reason = "Proposal ready for review"
        return finish("proposal_ready")


def mark_interrupted_on_startup() -> None:
    """Replies cannot survive a restart (they are in memory) — say so instead of hanging."""
    with SessionLocal() as db:
        for r in db.scalars(select(AIRequest).where(AIRequest.status.in_(["queued", "running"]))):
            r.status, r.status_reason = "failed", "Interrupted by a server restart. Retry to run it again."
        for a in db.scalars(select(AIAttempt).where(AIAttempt.status == "running")):
            a.status, a.error, a.finished_at = "failed", "Interrupted by server restart", now()
        db.commit()

