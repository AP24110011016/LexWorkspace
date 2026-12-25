"""Command line: environment setup, migrations, reset + seed of the assignment's starting state.

    python -m app.cli init-env        # create ../.env with fresh random keys (once)
    python -m app.cli migrate         # alembic upgrade head
    python -m app.cli reset           # wipe data + blobs, then seed starting users/permissions/documents
    python -m app.cli stage-replacement   # upload 07_acquisition_agreement_v2.docx as SRC-AGREEMENT v2
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[2]

DEMO_PASSWORDS = {
    # Local test accounts only (fictional). Documented in README.
    "A-PARTNER": "Maya-Lex-2026!",
    "A-EDITOR-1": "Arjun-Lex-2026!",
    "A-EDITOR-2": "Nisha-Lex-2026!",
    "A-REVIEWER": "Kabir-Lex-2026!",
    "B-MEMBER": "Leena-Lex-2026!",
}
MATTER_DESCRIPTIONS = {
    "A-ACQ-001": "Sahyadri Components (buyer) — acquisition of Kaveri Devices.",
    "A-RESTRICTED-002": "Aravali Research — restricted invoice dispute. Case team only.",
    "B-MATTER-001": "Malabar Trading — supplier dispute with Konkan Industrial Supplies.",
}
FOLDERS = {
    "A-ACQ-001": {"Agreements": None, "Supporting documents": None, "Client instructions": None,
                  "Commercial": "Supporting documents"},
    "A-RESTRICTED-002": {"Case brief": None},
    "B-MATTER-001": {"Agreements": None},
}
FILE_FOLDER = {
    "01_acquisition_agreement_v1.docx": "Agreements",
    "02_commercial_terms.pdf": "Commercial",
    "03_bilingual_client_note.docx": "Client instructions",
    "04_due_diligence_note.pdf": "Supporting documents",
    "05_requested_amendments.docx": "Client instructions",
    "06_closing_checklist.pdf": "Supporting documents",
    "08_aravali_restricted_dispute.pdf": "Case brief",
    "09_malabar_supplier_agreement.docx": "Agreements",
}
STAGED = "sources/07_acquisition_agreement_v2.docx"


def init_env(force: bool = False) -> None:
    env = PROJECT_DIR / ".env"
    if env.exists() and not force:
        print(f"{env} already exists (use --force to overwrite)")
        return
    example = (PROJECT_DIR / ".env.example").read_text(encoding="utf-8")
    example = example.replace("LEX_JWT_SECRET=change-me", f"LEX_JWT_SECRET={secrets.token_urlsafe(48)}")
    example = example.replace("LEX_MASTER_KEY=change-me", f"LEX_MASTER_KEY={base64.b64encode(os.urandom(32)).decode()}")
    env.write_text(example, encoding="utf-8")
    os.chmod(env, 0o600)
    print(f"Wrote {env} with fresh secrets")


def migrate() -> None:
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(PROJECT_DIR / "backend" / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_DIR / "backend" / "alembic"))
    command.upgrade(cfg, "head")


def wipe() -> None:
    from sqlalchemy import text

    from .config import settings
    from .db import Base, engine

    names = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {names} RESTART IDENTITY CASCADE"))
    blobs = settings.storage_dir / "blobs"
    if blobs.exists():
        shutil.rmtree(blobs)


def seed() -> dict:
    from sqlalchemy import select

    from . import docmodel as dm
    from . import storage
    from .config import settings
    from .db import session_scope
    from .models import (
        AIContextItem, Branch, Client, Document, FileVersion, Firm, FirmMembership, Folder, Invitation, Matter,
        MatterMembership, User,
    )
    from .routers.files import add_file_version
    from .security import hash_password, new_secret_token
    from .services import create_branch, create_draft

    sd = settings.sample_data_dir
    seed_data = json.loads((sd / "seed_data.json").read_text(encoding="utf-8"))
    manifest = json.loads((sd / "source_manifest.json").read_text(encoding="utf-8"))
    ids: dict[str, str] = {}
    with session_scope() as db:
        for f in seed_data["firms"]:
            o = Firm(code=f["id"], name=f["name"]); db.add(o); db.flush(); ids[f["id"]] = o.id
        for c in seed_data["clients"]:
            o = Client(code=c["id"], firm_id=ids[c["firm_id"]], name=c["name"]); db.add(o); db.flush(); ids[c["id"]] = o.id
        for m in seed_data["matters"]:
            o = Matter(code=m["id"], firm_id=ids[m["firm_id"]], client_id=ids[m["client_id"]], name=m["name"],
                       description=MATTER_DESCRIPTIONS.get(m["id"], ""), ai_allowed_providers=["demo"])
            db.add(o); db.flush(); ids[m["id"]] = o.id
        for u in seed_data["users"]:
            o = User(code=u["id"], email=u["email"].lower(), name=u["name"],
                     password_hash=hash_password(DEMO_PASSWORDS[u["id"]]))
            db.add(o); db.flush(); ids[u["id"]] = o.id
            db.add(FirmMembership(firm_id=ids[u["firm_id"]], user_id=o.id, role=u["role"]))
        for mm in seed_data["matter_memberships"]:
            db.add(MatterMembership(matter_id=ids[mm["matter_id"]], user_id=ids[mm["user_id"]], role=mm["role"],
                                    added_by=ids["A-PARTNER"] if mm["matter_id"].startswith("A-") else ids["B-MEMBER"]))
        # Kabir's invitation was already accepted in the starting state (kept for history).
        _, th = new_secret_token()
        now = datetime.now(timezone.utc)
        db.add(Invitation(matter_id=ids["A-ACQ-001"], email="kabir@reviewer.example", role="invited_reviewer",
                          token_hash=th, created_by=ids["A-PARTNER"], created_at=now - timedelta(days=2),
                          expires_at=now + timedelta(days=1), used_at=now - timedelta(days=1), used_by=ids["A-REVIEWER"]))
        db.flush()
        folder_ids: dict[tuple[str, str], str] = {}
        for mcode, folders in FOLDERS.items():
            for name, parent in sorted(folders.items(), key=lambda kv: kv[1] is not None):
                f = Folder(matter_id=ids[mcode], name=name,
                           parent_id=folder_ids.get((mcode, parent)) if parent else None, created_by=None)
                db.add(f); db.flush(); folder_ids[(mcode, name)] = f.id

        # ---- import supplied documents (all except the staged later agreement)
        docs: dict[str, Document] = {}
        versions: dict[str, FileVersion] = {}
        for entry in manifest["logical_source_revisions"]:
            path = entry["files"][0]["path"]
            if path == STAGED:
                continue
            data = (sd / path).read_bytes()
            if hashlib.sha256(data).hexdigest() != entry["files"][0]["sha256"]:
                raise SystemExit(f"Hash mismatch for {path}: supplied file changed?")
            fname = Path(path).name
            mcode = entry["matter_id"]
            uploader = ids["A-PARTNER"] if mcode.startswith("A-") else ids["B-MEMBER"]
            doc = Document(matter_id=ids[mcode], kind="file", name=fname, source_key=entry["source_id"],
                           folder_id=folder_ids.get((mcode, FILE_FOLDER[fname])), created_by=uploader)
            db.add(doc); db.flush()
            fv = add_file_version(db, doc=doc, filename=fname, data=data, user=db.get(User, uploader),
                                  source_revision=entry["source_revision"])
            docs[entry["source_id"]] = doc
            versions[entry["source_id"]] = fv

        # ---- editable draft of the first agreement: main (protected) r1 + shared team branch
        maya = db.get(User, ids["A-PARTNER"])
        agreement_v1 = versions["SRC-AGREEMENT"]
        content, paras, _ = dm.import_docx(storage.read_bytes(agreement_v1))
        draft = create_draft(db, matter_id=ids["A-ACQ-001"], name="Sahyadri acquisition agreement (working draft)",
                             content=content, user=maya, folder_id=folder_ids[("A-ACQ-001", "Agreements")],
                             imported_from=agreement_v1, source_paragraphs=paras)
        db.flush()
        main = db.scalar(select(Branch).where(Branch.document_id == draft.id, Branch.name == "main"))
        from .models import Revision
        r1 = db.get(Revision, main.head_revision_id)
        create_branch(db, doc=draft, from_rev=r1, name="team-draft", user=maya)

        # ---- case instructions available to the AI assistant (with their sources)
        note = docs["SRC-CLIENT-NOTE"]
        amend = docs["SRC-AMENDMENTS"]
        for title, body, src in [
            ("Preserve confidentiality clause", "Preserve the confidentiality clause.", note),
            ("Notice period undecided", "The notice period is still undecided — do not invent a number of days.", note),
            ("Keep liability amount unless instructed", "Do not change the liability amount in a wording-only rewrite.", amend),
        ]:
            db.add(AIContextItem(matter_id=ids["A-ACQ-001"], title=title, body=body, source_document_id=src.id,
                                 source_label=f"{src.name} (v1)", created_by=ids["A-PARTNER"]))
        db.add(AIContextItem(matter_id=ids["A-RESTRICTED-002"], title="Keep negotiation position private",
                             body="Do not copy the settlement ceiling outside this case.",
                             source_document_id=docs["SRC-ARAVALI-BRIEF"].id,
                             source_label="08_aravali_restricted_dispute.pdf (v1)", created_by=ids["A-PARTNER"]))
        ids["draft"] = draft.id
    return ids


def stage_replacement() -> None:
    """Upload the later Sahyadri agreement as version 2 of SRC-AGREEMENT (the source-replacement check)."""
    from sqlalchemy import select

    from .config import settings
    from .db import session_scope
    from .models import Document, FileVersion, User
    from .routers.files import add_file_version

    data = (settings.sample_data_dir / STAGED).read_bytes()
    with session_scope() as db:
        doc = db.scalar(select(Document).where(Document.source_key == "SRC-AGREEMENT", Document.kind == "file"))
        cur = db.scalar(select(FileVersion).where(FileVersion.document_id == doc.id, FileVersion.status == "current"))
        if cur.original_filename == Path(STAGED).name:
            print("Already replaced")
            return
        maya = db.scalar(select(User).where(User.code == "A-PARTNER"))
        add_file_version(db, doc=doc, filename=Path(STAGED).name, data=data, user=maya, source_revision=2, replaces=cur)
    print("Uploaded 07_acquisition_agreement_v2.docx as SRC-AGREEMENT v2 (v1 kept as 'Older version').")


def main(argv: list[str]) -> None:
    cmd = argv[1] if len(argv) > 1 else "help"
    if cmd == "init-env":
        init_env(force="--force" in argv)
    elif cmd == "migrate":
        migrate()
    elif cmd == "reset":
        migrate()
        wipe()
        seed()
        print("Reset complete: starting users, permissions and documents restored.")
        print("If the API server is running, restart it so no stale live sessions remain.")
    elif cmd == "seed":
        seed()
    elif cmd == "stage-replacement":
        stage_replacement()
    else:
        print(__doc__)


if __name__ == "__main__":
    main(sys.argv)
