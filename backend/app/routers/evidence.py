"""Review table: values found in source versions, conflicts, unknowns and lawyer corrections."""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import extraction, storage
from ..db import get_db
from ..deps import audit, current_user
from ..models import Correction, Document, FileVersion, Finding, Matter, User
from ..permissions import require_matter
from ..services import iso, user_brief

router = APIRouter(prefix="/api", tags=["evidence"])


def _sources_under_review(db: Session, matter: Matter, doc_ids: list[str] | None) -> list[Document]:
    q = select(Document).where(Document.matter_id == matter.id, Document.kind == "file", Document.archived.is_(False))
    docs = db.scalars(q.order_by(Document.name)).all()
    if doc_ids:
        docs = [d for d in docs if d.id in doc_ids]
    else:  # default: the agreement and the commercial terms (configurable from the UI)
        default = [d for d in docs if d.source_key in ("SRC-AGREEMENT", "SRC-TERMS")]
        docs = default or docs
    return docs


def finding_json(db: Session, f: Finding, fv: FileVersion, doc: Document) -> dict:
    if not storage.blob_exists(fv):
        src_state, src_label = "unavailable", "Source unavailable"
    elif fv.status == "older":
        src_state, src_label = "older", f"Older version (v{fv.version_no})"
    else:
        src_state, src_label = "current", f"v{fv.version_no}"
    return {"id": f.id, "field": f.field, "kind": f.kind, "value": f.value, "display": f.display,
            "clause_label": f.clause_label, "sentence": f.sentence, "paragraph_index": f.paragraph_index,
            "method": f.method,
            "source": {"document_id": doc.id, "document_name": doc.name, "file_version_id": fv.id,
                       "version_no": fv.version_no, "filename": fv.original_filename, "state": src_state,
                       "label": src_label}}


@router.get("/matters/{matter_id}/review-table")
def review_table(matter_id: str, docs: str | None = None, user: User = Depends(current_user),
                 db: Session = Depends(get_db)):
    acc = require_matter(db, user, matter_id)
    doc_ids = [d for d in (docs or "").split(",") if d]
    sources = _sources_under_review(db, acc.matter, doc_ids)
    all_files = db.scalars(select(Document).where(Document.matter_id == matter_id, Document.kind == "file",
                                                  Document.archived.is_(False)).order_by(Document.name)).all()
    corrections = db.scalars(select(Correction).where(Correction.matter_id == matter_id)
                             .order_by(Correction.created_at)).all()
    rows = []
    for field, label in extraction.FIELDS.items():
        current, older = [], []
        for d in sources:
            for fv in db.scalars(select(FileVersion).where(FileVersion.document_id == d.id)
                                 .order_by(FileVersion.version_no.desc())):
                for f in db.scalars(select(Finding).where(Finding.file_version_id == fv.id, Finding.field == field)):
                    (current if fv.status == "current" else older).append(finding_json(db, f, fv, d))
        corr = [{"id": c.id, "value": c.value, "reason": c.reason, "status": c.status,
                 "created_by": user_brief(db, c.created_by), "created_at": iso(c.created_at),
                 "approved_by": user_brief(db, c.approved_by), "approved_at": iso(c.approved_at)}
                for c in corrections if c.field == field and c.status != "withdrawn"]
        summary = extraction.summarize(field, [f for f in current if f["source"]["state"] != "unavailable"], corr)
        rows.append({"field": field, "label": label, "findings": current, "older_findings": older,
                     "corrections": corr, **summary})
    return {"sources": [{"id": d.id, "name": d.name, "source_key": d.source_key} for d in sources],
            "available_sources": [{"id": d.id, "name": d.name, "source_key": d.source_key} for d in all_files],
            "rows": rows,
            "note": "Values are found by rule-based extraction from the source text. A lawyer correction "
                    "is not an approval; a partner must approve it separately."}


class CorrectionIn(BaseModel):
    field: str
    value: str = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=3, max_length=2000)


@router.post("/matters/{matter_id}/corrections")
def add_correction(matter_id: str, body: CorrectionIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    require_matter(db, user, matter_id, "correct_finding")
    if body.field not in extraction.FIELDS:
        raise HTTPException(422, "Unknown field")
    c = Correction(matter_id=matter_id, field=body.field, value=body.value.strip(), reason=body.reason, created_by=user.id)
    db.add(c)
    db.flush()
    audit(db, user, "finding.correct", matter_id=matter_id, field=body.field, correction_id=c.id)
    db.commit()
    return {"id": c.id}


def _correction(db: Session, user: User, cid: str, cap: str) -> Correction:
    c = db.get(Correction, cid)
    if c is None:
        raise HTTPException(404, "Not found")
    require_matter(db, user, c.matter_id, cap)
    return c


@router.post("/corrections/{correction_id}/approve")
def approve_correction(correction_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    c = _correction(db, user, correction_id, "approve_correction")
    if c.status != "proposed":
        raise HTTPException(409, f"Correction is {c.status}")
    c.status, c.approved_by, c.approved_at = "approved", user.id, datetime.now(timezone.utc)
    audit(db, user, "finding.correction_approve", matter_id=c.matter_id, correction_id=c.id)
    db.commit()
    return {"ok": True}


@router.post("/corrections/{correction_id}/withdraw")
def withdraw_correction(correction_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    c = _correction(db, user, correction_id, "correct_finding")
    c.status = "withdrawn"
    audit(db, user, "finding.correction_withdraw", matter_id=c.matter_id, correction_id=c.id)
    db.commit()
    return {"ok": True}
