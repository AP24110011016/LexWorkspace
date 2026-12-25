"""Request dependencies: authentication and audit logging."""
from __future__ import annotations

import logging
from datetime import datetime, timezone

import jwt
from fastapi import Depends, Header, HTTPException
from sqlalchemy.orm import Session

from .db import get_db
from .models import AuditLog, AuthSession, User

log = logging.getLogger("lex")

UNAUTH = HTTPException(status_code=401, detail="Not signed in or session expired")


def user_from_token(db: Session, token: str) -> tuple[User, AuthSession]:
    from .security import decode_access_token

    try:
        payload = decode_access_token(token)
    except jwt.PyJWTError:
        raise UNAUTH
    sess = db.get(AuthSession, payload["sid"])
    now = datetime.now(timezone.utc)
    if sess is None or sess.revoked_at is not None or sess.expires_at <= now or sess.user_id != payload["sub"]:
        raise UNAUTH
    user = db.get(User, payload["sub"])
    if user is None or not user.is_active:
        raise UNAUTH
    return user, sess


def current_session(
    authorization: str | None = Header(default=None), db: Session = Depends(get_db)
) -> tuple[User, AuthSession]:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise UNAUTH
    return user_from_token(db, authorization.split(" ", 1)[1].strip())


def current_user(ctx: tuple[User, AuthSession] = Depends(current_session)) -> User:
    return ctx[0]


def audit(
    db: Session,
    actor: User | None,
    action: str,
    *,
    outcome: str = "ok",
    matter_id: str | None = None,
    document_id: str | None = None,
    branch_id: str | None = None,
    revision_id: str | None = None,
    **details,
) -> None:
    """Adds an audit row to the current transaction. Callers pass IDs and short labels only —
    never document text, passwords or tokens."""
    db.add(
        AuditLog(
            actor_id=actor.id if actor else None,
            action=action,
            outcome=outcome,
            matter_id=matter_id,
            document_id=document_id,
            branch_id=branch_id,
            revision_id=revision_id,
            details=details,
        )
    )
    log.info("audit action=%s outcome=%s actor=%s matter=%s doc=%s", action, outcome,
             actor.id if actor else None, matter_id, document_id)
