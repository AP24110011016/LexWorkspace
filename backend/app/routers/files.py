"""Folders, uploads (validated + encrypted), versions/replacement, preview, download, search."""
from __future__ import annotations

import io
import re
import zipfile

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import docmodel as dm
from .. import extraction, storage
from ..config import settings
from ..db import get_db
from ..deps import audit, current_user
from ..models import Branch, Document, FileVersion, Finding, Folder, Revision, User, new_id
from ..permissions import accessible_matter_ids, require_document, require_matter
from ..security import sha256_hex
from ..services import create_draft, iso, user_brief

router = APIRouter(prefix="/api", tags=["files"])

ALLOWED = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}
NO_STORE = {"Cache-Control": "no-store, private", "X-Content-Type-Options": "nosniff"}


def validate_upload(filename: str, data: bytes) -> str:
    """Check extension, size and file signature (magic bytes), not just the client's MIME type."""
    name = (filename or "").strip()
    ext = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext not in ALLOWED:
        raise HTTPException(415, "Only PDF and Word (.docx) files are allowed")
    if len(data) == 0:
        raise HTTPException(422, "The file is empty")
    if len(data) > settings.max_upload_bytes:
        raise HTTPException(413, f"File too large (max {settings.max_upload_bytes // (1024 * 1024)} MB)")
    if ext == ".pdf" and not data.startswith(b"%PDF-"):
        raise HTTPException(415, "This file is not a valid PDF")
    if ext == ".docx":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                if "word/document.xml" not in z.namelist():
                    raise ValueError
        except Exception:
            raise HTTPException(415, "This file is not a valid Word document")
    return ALLOWED[ext]


def safe_name(name: str) -> str:
    name = re.sub(r"[\\/\x00-\x1f]", "_", name).strip() or "file"
    return name[:200]


def extract_paragraphs(mime: str, data: bytes) -> list[dict]:
    if mime == ALLOWED[".pdf"]:
        return dm.import_pdf_paragraphs(data)
    _, paras, _ = dm.import_docx(data)
    return paras


def add_file_version(db: Session, *, doc: Document, filename: str, data: bytes, user: User | None,
                     source_revision: int | None = None, replaces: FileVersion | None = None) -> FileVersion:
    mime = validate_upload(filename, data)
    try:
        paragraphs = extract_paragraphs(mime, data)
    except Exception:
        raise HTTPException(422, "Could not read the text of this file")
    n = len(db.scalars(select(FileVersion.id).where(FileVersion.document_id == doc.id)).all()) + 1
    fv = FileVersion(id=new_id(), document_id=doc.id, version_no=n, source_revision=source_revision,
                     original_filename=safe_name(filename), mime=mime, size=len(data), sha256=sha256_hex(data),
                     storage_key="", wrapped_dek=b"", replaces_version_id=replaces.id if replaces else None,
                     status="current", created_by=user.id if user else None)
    storage.store_new_version(fv, data, paragraphs)
    if replaces is not None:
        replaces.status = "older"
    db.add(fv)
    db.flush()
    for f in extraction.extract(paragraphs):
        db.add(Finding(matter_id=doc.matter_id, file_version_id=fv.id, **f))
    return fv


def version_json(db: Session, fv: FileVersion) -> dict:
    return {"id": fv.id, "version_no": fv.version_no, "source_revision": fv.source_revision,
            "filename": fv.original_filename, "mime": fv.mime, "size": fv.size, "sha256": fv.sha256,
            "status": fv.status, "replaces_version_id": fv.replaces_version_id, "created_at": iso(fv.created_at),
            "created_by": user_brief(db, fv.created_by), "available": storage.blob_exists(fv)}


def document_json(db: Session, d: Document) -> dict:
    out = {"id": d.id, "matter_id": d.matter_id, "folder_id": d.folder_id, "kind": d.kind, "name": d.name,
           "source_key": d.source_key, "created_at": iso(d.created_at), "created_by": user_brief(db, d.created_by)}
    if d.kind == "file":
        versions = db.scalars(select(FileVersion).where(FileVersion.document_id == d.id)
                              .order_by(FileVersion.version_no.desc())).all()
        out["versions"] = [version_json(db, v) for v in versions]
        out["current_version"] = out["versions"][0] if versions else None
    else:
        out["branches"] = [{"id": b.id, "name": b.name, "protected": b.protected, "head_revision_id": b.head_revision_id}
                           for b in db.scalars(select(Branch).where(Branch.document_id == d.id).order_by(Branch.created_at))]
        out["imported_from_version_id"] = d.imported_from_version_id
    return out


# ------------------------------------------------------------------ tree & folders
@router.get("/matters/{matter_id}/tree")
def tree(matter_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    require_matter(db, user, matter_id)
    folders = db.scalars(select(Folder).where(Folder.matter_id == matter_id).order_by(Folder.name)).all()
    docs = db.scalars(select(Document).where(Document.matter_id == matter_id, Document.archived.is_(False))
                      .order_by(Document.name)).all()
    return {"folders": [{"id": f.id, "name": f.name, "parent_id": f.parent_id} for f in folders],
            "documents": [document_json(db, d) for d in docs]}


class FolderIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    parent_id: str | None = None


def _check_folder(db: Session, matter_id: str, folder_id: str | None) -> None:
    if folder_id is None:
        return
    f = db.get(Folder, folder_id)
    if f is None or f.matter_id != matter_id:
        raise HTTPException(404, "Folder not found")


@router.post("/matters/{matter_id}/folders")
def create_folder(matter_id: str, body: FolderIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    require_matter(db, user, matter_id, "manage_files")
    _check_folder(db, matter_id, body.parent_id)
    same_parent = Folder.parent_id.is_(None) if body.parent_id is None else Folder.parent_id == body.parent_id
    if db.scalar(select(Folder.id).where(Folder.matter_id == matter_id, same_parent, Folder.name == safe_name(body.name))):
        raise HTTPException(409, "A folder with this name already exists here")
    f = Folder(matter_id=matter_id, parent_id=body.parent_id, name=safe_name(body.name), created_by=user.id)
    db.add(f)
    db.flush()
    audit(db, user, "folder.create", matter_id=matter_id, folder_id=f.id)
    db.commit()
    return {"id": f.id, "name": f.name, "parent_id": f.parent_id}


class FolderPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    parent_id: str | None = None
    move: bool = False  # set true to apply parent_id (allows moving to root with parent_id=None)


@router.patch("/folders/{folder_id}")
def update_folder(folder_id: str, body: FolderPatch, user: User = Depends(current_user), db: Session = Depends(get_db)):
    f = db.get(Folder, folder_id)
    if f is None:
        raise HTTPException(404, "Not found")
    require_matter(db, user, f.matter_id, "manage_files")
    if body.name:
        f.name = safe_name(body.name)
    if body.move:
        _check_folder(db, f.matter_id, body.parent_id)
        p = body.parent_id
        while p is not None:  # prevent cycles
            if p == f.id:
                raise HTTPException(409, "A folder cannot be moved inside itself")
            p = db.get(Folder, p).parent_id
        f.parent_id = body.parent_id
    audit(db, user, "folder.update", matter_id=f.matter_id, folder_id=f.id)
    db.commit()
    return {"id": f.id, "name": f.name, "parent_id": f.parent_id}


@router.delete("/folders/{folder_id}")
def delete_folder(folder_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    f = db.get(Folder, folder_id)
    if f is None:
        raise HTTPException(404, "Not found")
    require_matter(db, user, f.matter_id, "manage_files")
    if db.scalar(select(Folder.id).where(Folder.parent_id == f.id)) or db.scalar(
            select(Document.id).where(Document.folder_id == f.id, Document.archived.is_(False))):
        raise HTTPException(409, "Folder is not empty")
    db.delete(f)
    audit(db, user, "folder.delete", matter_id=f.matter_id, folder_id=f.id)
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------------ files
@router.post("/matters/{matter_id}/files")
def upload(matter_id: str, file: UploadFile = File(...), folder_id: str | None = Form(default=None),
                 user: User = Depends(current_user), db: Session = Depends(get_db)):
    require_matter(db, user, matter_id, "upload")
    _check_folder(db, matter_id, folder_id or None)
    data = file.file.read(settings.max_upload_bytes + 1)
    doc = Document(matter_id=matter_id, kind="file", name=safe_name(file.filename or "file"),
                   folder_id=folder_id or None, created_by=user.id)
    db.add(doc)
    db.flush()
    fv = add_file_version(db, doc=doc, filename=file.filename or "", data=data, user=user)
    audit(db, user, "file.upload", matter_id=matter_id, document_id=doc.id, version_id=fv.id, sha256=fv.sha256)
    db.commit()
    return document_json(db, doc)


@router.post("/documents/{document_id}/versions")
def replace_file(document_id: str, file: UploadFile = File(...), user: User = Depends(current_user),
                       db: Session = Depends(get_db)):
    doc, _ = require_document(db, user, document_id, "upload")
    if doc.kind != "file":
        raise HTTPException(409, "Only uploaded files have file versions")
    data = file.file.read(settings.max_upload_bytes + 1)
    current = db.scalar(select(FileVersion).where(FileVersion.document_id == doc.id, FileVersion.status == "current"))
    fv = add_file_version(db, doc=doc, filename=file.filename or "", data=data, user=user,
                          source_revision=(current.source_revision or current.version_no) + 1 if current else None,
                          replaces=current)
    audit(db, user, "file.replace", matter_id=doc.matter_id, document_id=doc.id, version_id=fv.id,
          replaces=current.id if current else None)
    db.commit()
    return document_json(db, doc)


class DocPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=300)
    folder_id: str | None = None
    move: bool = False


@router.get("/documents/{document_id}")
def get_document(document_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    doc, acc = require_document(db, user, document_id)
    out = document_json(db, doc)
    out["role"] = acc.role
    return out


@router.patch("/documents/{document_id}")
def update_document(document_id: str, body: DocPatch, user: User = Depends(current_user), db: Session = Depends(get_db)):
    doc, _ = require_document(db, user, document_id, "manage_files")
    if body.name:
        doc.name = safe_name(body.name)
    if body.move:
        _check_folder(db, doc.matter_id, body.folder_id)
        doc.folder_id = body.folder_id
    audit(db, user, "document.update", matter_id=doc.matter_id, document_id=doc.id)
    db.commit()
    return document_json(db, doc)


def _version_for(db: Session, user: User, version_id: str, capability: str) -> tuple[FileVersion, Document]:
    fv = db.get(FileVersion, version_id)
    if fv is None:
        raise HTTPException(404, "Not found")
    doc, _ = require_document(db, user, fv.document_id, capability)
    return fv, doc


@router.get("/file-versions/{version_id}/download")
def download(version_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    fv, doc = _version_for(db, user, version_id, "download")
    try:
        data = storage.read_bytes(fv)
    except storage.SourceUnavailable:
        raise HTTPException(410, "Source unavailable")
    audit(db, user, "file.download", matter_id=doc.matter_id, document_id=doc.id, version_id=fv.id)
    db.commit()
    return Response(data, media_type=fv.mime, headers={
        **NO_STORE, "Content-Disposition": f'attachment; filename="{fv.original_filename}"'})


@router.get("/documents/{document_id}/preview")
def preview(document_id: str, version_id: str | None = Query(default=None), user: User = Depends(current_user),
            db: Session = Depends(get_db)):
    doc, _ = require_document(db, user, document_id, "read")
    if doc.kind != "file":
        raise HTTPException(409, "Open drafts in the editor")
    q = select(FileVersion).where(FileVersion.document_id == doc.id)
    q = q.where(FileVersion.id == version_id) if version_id else q.where(FileVersion.status == "current")
    fv = db.scalar(q)
    if fv is None:
        raise HTTPException(404, "Not found")
    try:
        data = storage.read_bytes(fv)
    except storage.SourceUnavailable:
        raise HTTPException(410, "Source unavailable")
    audit(db, user, "file.preview", matter_id=doc.matter_id, document_id=doc.id, version_id=fv.id)
    db.commit()
    if fv.mime == ALLOWED[".pdf"]:
        return Response(data, media_type="application/pdf", headers={**NO_STORE, "Content-Disposition": "inline"})
    content, _, warnings = dm.import_docx(data)
    page = ("<!doctype html><meta charset='utf-8'><style>body{font-family:system-ui,'Nirmala UI','Noto Sans Devanagari',"
            "sans-serif;max-width:760px;margin:24px auto;line-height:1.55;color:#1f2937}td{border:1px solid #ccc;padding:4px}</style>"
            + dm.to_html(content))
    return Response(page, media_type="text/html; charset=utf-8", headers={
        **NO_STORE, "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"})


@router.get("/file-versions/{version_id}/paragraphs")
def paragraphs(version_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    fv, doc = _version_for(db, user, version_id, "read")
    meta = {"version": version_json(db, fv), "document": {"id": doc.id, "name": doc.name}}
    if not storage.blob_exists(fv):  # the original is gone: do not present text as if it could be verified
        return {**meta, "available": False, "paragraphs": []}
    try:
        return {**meta, "available": True, "paragraphs": storage.read_paragraphs(fv)}
    except storage.SourceUnavailable:
        return {**meta, "available": False, "paragraphs": []}


class ImportDraftIn(BaseModel):
    name: str | None = Field(default=None, max_length=300)
    version_id: str | None = None


@router.post("/documents/{document_id}/import-draft")
def import_as_draft(document_id: str, body: ImportDraftIn, user: User = Depends(current_user),
                    db: Session = Depends(get_db)):
    """Create an editable draft from a Word source. The original file stays unchanged."""
    doc, _ = require_document(db, user, document_id, "edit")
    q = select(FileVersion).where(FileVersion.document_id == doc.id)
    q = q.where(FileVersion.id == body.version_id) if body.version_id else q.where(FileVersion.status == "current")
    fv = db.scalar(q)
    if fv is None or fv.mime != ALLOWED[".docx"]:
        raise HTTPException(409, "Only Word (.docx) files can be imported as editable drafts")
    try:
        content, paras, warnings = dm.import_docx(storage.read_bytes(fv))
    except storage.SourceUnavailable:
        raise HTTPException(410, "Source unavailable")
    draft = create_draft(db, matter_id=doc.matter_id, name=body.name or f"{doc.name.rsplit('.', 1)[0]} (draft)",
                         content=content, user=user, folder_id=doc.folder_id, imported_from=fv, source_paragraphs=paras)
    audit(db, user, "draft.import", matter_id=doc.matter_id, document_id=draft.id, source_version=fv.id)
    db.commit()
    return {**document_json(db, draft), "warnings": warnings}


# ------------------------------------------------------------------ search
def _snippet(text: str, q: str) -> str:
    i = text.lower().find(q.lower())
    if i < 0:
        return text[:160]
    s = max(0, i - 60)
    return ("…" if s else "") + text[s: i + len(q) + 80] + ("…" if i + len(q) + 80 < len(text) else "")


def search_matters(db: Session, matter_ids: list[str], q: str) -> list[dict]:
    q = q.strip()
    if len(q) < 2:
        raise HTTPException(422, "Search needs at least 2 characters")
    results: list[dict] = []
    for d in db.scalars(select(Document).where(Document.matter_id.in_(matter_ids), Document.archived.is_(False))):
        hits: list[dict] = []
        if q.lower() in d.name.lower():
            hits.append({"where": "name", "snippet": d.name})
        if d.kind == "file":
            fv = db.scalar(select(FileVersion).where(FileVersion.document_id == d.id, FileVersion.status == "current"))
            if fv:
                try:
                    for p in storage.read_paragraphs(fv):
                        if q.lower() in p["text"].lower():
                            hits.append({"where": f"paragraph {p['index'] + 1}", "snippet": _snippet(p["text"], q),
                                         "version_id": fv.id, "paragraph_index": p["index"]})
                except storage.SourceUnavailable:
                    pass
        else:
            for b in db.scalars(select(Branch).where(Branch.document_id == d.id)):
                rev = db.get(Revision, b.head_revision_id)
                for blk in rev.content["blocks"]:
                    t = dm.block_text(blk)
                    if q.lower() in t.lower():
                        hits.append({"where": f"branch {b.name}", "snippet": _snippet(t, q), "branch_id": b.id,
                                     "block_id": blk["id"]})
        if hits:
            results.append({"document": {"id": d.id, "name": d.name, "kind": d.kind, "matter_id": d.matter_id},
                            "hits": hits[:5]})
    return results


@router.get("/matters/{matter_id}/search")
def search_in_matter(matter_id: str, q: str = Query(min_length=1, max_length=200), user: User = Depends(current_user),
                     db: Session = Depends(get_db)):
    require_matter(db, user, matter_id)
    return search_matters(db, [matter_id], q)


@router.get("/search")
def search_all(q: str = Query(min_length=1, max_length=200), user: User = Depends(current_user),
               db: Session = Depends(get_db)):
    """Searches only the cases the user can currently access."""
    return search_matters(db, accessible_matter_ids(db, user), q)
