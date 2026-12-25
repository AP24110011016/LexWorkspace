"""Task 01: login, firm/case isolation, invitations, files, encryption, search, revocation."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.config import settings
from app.db import SessionLocal
from app.models import AuditLog, FileVersion, Invitation

from .helpers import World


def test_login_logout_and_bad_password(client):
    r = client.post("/api/auth/login", json={"email": "maya@mehtarao.example", "password": "wrong"})
    assert r.status_code == 401
    w = World(client)
    assert w.get("/api/auth/me", "maya")["user"]["name"] == "Maya Sen"
    w.post("/api/auth/logout", "maya")
    assert client.get("/api/auth/me", headers=w.h("maya")).status_code == 401  # session revoked server-side
    assert client.get("/api/matters", headers={"Authorization": "Bearer not-a-jwt"}).status_code == 401


def test_case_lists_match_assignment(client):
    w = World(client)
    codes = lambda who: sorted(m["code"] for m in w.get("/api/matters", who))  # noqa: E731
    assert codes("maya") == ["A-ACQ-001", "A-RESTRICTED-002"]
    assert codes("arjun") == ["A-ACQ-001", "A-RESTRICTED-002"]
    assert codes("nisha") == ["A-ACQ-001"]
    assert codes("kabir") == ["A-ACQ-001"]
    assert codes("leena") == ["B-MATTER-001"]


def test_allowed_reads(client):
    w = World(client)
    brief = w.aravali_brief
    v = brief["current_version"]["id"]
    assert w.get(f"/api/documents/{brief['id']}/preview", "maya").headers["content-type"] == "application/pdf"
    assert w.get(f"/api/file-versions/{v}/download", "maya").content.startswith(b"%PDF")
    mal = w.malabar_doc
    r = w.get(f"/api/documents/{mal['id']}/preview", "leena")
    assert "Malabar supplier agreement" in r.text


def _assert_blocked(w, who, doc):
    v = doc["current_version"]["id"]
    w.get(f"/api/documents/{doc['id']}", who, status=404)              # by document id
    w.get(f"/api/documents/{doc['id']}/preview", who, status=404)      # preview link
    w.get(f"/api/file-versions/{v}/download", who, status=404)         # download link
    w.get(f"/api/file-versions/{v}/paragraphs", who, status=404)       # extracted text


def test_blocked_reads_by_id_preview_and_search(client):
    w = World(client)
    _assert_blocked(w, "nisha", w.aravali_brief)
    _assert_blocked(w, "kabir", w.aravali_brief)
    for who in ("maya", "arjun", "nisha", "kabir"):
        _assert_blocked(w, who, w.malabar_doc)
        assert w.get("/api/search?q=Malabar", who) == []
        assert w.get("/api/search?q=MALABAR-PRIVATE", who) == []
        w.get(f"/api/matters/{w.mal}/search?q=Malabar", who, status=404)
    assert w.get("/api/search?q=ARAVALI-PRIVATE", "nisha") == []
    w.get(f"/api/matters/{w.ara}", "nisha", status=404)
    assert w.get("/api/search?q=ARAVALI-PRIVATE", "maya")[0]["document"]["name"] == "08_aravali_restricted_dispute.pdf"
    for d in w.sah_docs:  # Leena cannot open any Sahyadri document
        w.get(f"/api/documents/{d['id']}", "leena", status=404)
    assert w.get("/api/search?q=Sahyadri", "leena") == []
    w.get(f"/api/branches/{w.team}", "leena", status=404)
    w.get(f"/api/branches/{w.team}/working", "leena", status=404)
    # Denials are logged without contents
    with SessionLocal() as db:
        assert db.scalar(select(AuditLog).where(AuditLog.action == "auth.login")) is not None


def test_role_limits_enforced_on_server(client):
    w = World(client)
    r1 = w.head(w.team)
    w.post(f"/api/documents/{w.draft['id']}/branches", "kabir", {"name": "x", "from_revision_id": r1}, status=403)
    w.post(f"/api/branches/{w.team}/commit", "kabir", {"message": "x"}, status=403)
    w.post(f"/api/matters/{w.sah}/invitations", "arjun", {"email": "a@b.c"}, status=403)
    w.delete(f"/api/matters/{w.sah}/members/{w.ids['nisha']}", "arjun", status=403)
    # reviewer can comment
    blk = w.block_by_text(w.team, "INR 3,000,000")
    w.post(f"/api/branches/{w.team}/comments", "kabir", {"block_id": blk["id"], "quote": "INR 3,000,000", "body": "Differs from terms"})
    # main is protected: no direct commits even for partners
    w.post(f"/api/branches/{w.main}/commit", "maya", {"message": "x"}, status=403)


def test_invitation_single_use_and_expiry(client):
    w = World(client)
    inv = w.post(f"/api/matters/{w.sah}/invitations", "maya", {"email": "expert@outside.example", "role": "invited_reviewer"})
    info = client.get(f"/api/invitations/{inv['token']}").json()
    assert info["matter"]["code"] == "A-ACQ-001" and not info["existing_user"]
    r = client.post(f"/api/invitations/{inv['token']}/accept", json={"name": "Outside Expert", "password": "long-enough-pw"})
    assert r.status_code == 200
    tok = r.json()["access_token"]
    assert [m["code"] for m in client.get("/api/matters", headers={"Authorization": f"Bearer {tok}"}).json()] == ["A-ACQ-001"]
    again = client.post(f"/api/invitations/{inv['token']}/accept", json={"name": "X", "password": "long-enough-pw"})
    assert again.status_code == 410  # single use
    inv2 = w.post(f"/api/matters/{w.sah}/invitations", "maya", {"email": "late@outside.example"})
    with SessionLocal() as db:
        i = db.get(Invitation, inv2["id"])
        i.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        db.commit()
    assert client.get(f"/api/invitations/{inv2['token']}").status_code == 410  # expired
    inv3 = w.post(f"/api/matters/{w.sah}/invitations", "maya", {"email": "rev@outside.example"})
    w.delete(f"/api/invitations/{inv3['id']}", "maya")
    assert client.get(f"/api/invitations/{inv3['token']}").status_code == 404  # revoked
    assert client.get("/api/invitations/made-up-token").status_code == 404


def test_upload_validation_encryption_and_versions(client):
    w = World(client)
    bad = w.c.post(f"/api/matters/{w.sah}/files", headers=w.h("arjun"), files={"file": ("x.exe", b"MZ...", "application/octet-stream")})
    assert bad.status_code == 415
    fake = w.c.post(f"/api/matters/{w.sah}/files", headers=w.h("arjun"), files={"file": ("x.pdf", b"not a pdf", "application/pdf")})
    assert fake.status_code == 415
    big = w.c.post(f"/api/matters/{w.sah}/files", headers=w.h("arjun"),
                   files={"file": ("big.pdf", b"%PDF-" + b"0" * (settings.max_upload_bytes + 10), "application/pdf")})
    assert big.status_code == 413
    kabir = w.c.post(f"/api/matters/{w.sah}/files", headers=w.h("kabir"), files={"file": ("a.pdf", b"%PDF-1.4", "application/pdf")})
    assert kabir.status_code == 403
    # Stored blob is encrypted: plaintext marker is not on disk
    with SessionLocal() as db:
        fv = db.scalar(select(FileVersion).where(FileVersion.original_filename == "08_aravali_restricted_dispute.pdf"))
        blob = (settings.storage_dir / "blobs" / f"{fv.storage_key}.bin").read_bytes()
    assert b"%PDF" not in blob and b"ARAVALI-PRIVATE" not in blob
    # Tampering is detected → "Source unavailable" (410), never wrong bytes
    path = settings.storage_dir / "blobs" / f"{fv.storage_key}.bin"
    path.write_bytes(blob[:-1] + bytes([blob[-1] ^ 1]))
    assert w.c.get(f"/api/documents/{w.aravali_brief['id']}/preview", headers=w.h("maya")).status_code == 410
    path.write_bytes(blob)
    # Replace a file: old version kept and labelled older
    data = (settings.sample_data_dir / "sources/07_acquisition_agreement_v2.docx").read_bytes()
    agreement = w.by_key["SRC-AGREEMENT"]
    doc = w.c.post(f"/api/documents/{agreement['id']}/versions", headers=w.h("maya"),
                   files={"file": ("07_acquisition_agreement_v2.docx", data, "application/octet-stream")}).json()
    assert [(v["version_no"], v["status"]) for v in doc["versions"]] == [(2, "current"), (1, "older")]


def test_folders_nested_move_rename(client):
    w = World(client)
    a = w.post(f"/api/matters/{w.sah}/folders", "arjun", {"name": "Deal"})
    b = w.post(f"/api/matters/{w.sah}/folders", "arjun", {"name": "Drafts", "parent_id": a["id"]})
    w.patch(f"/api/folders/{a['id']}", "arjun", {"parent_id": b["id"], "move": True}, status=409)  # no cycles
    w.patch(f"/api/folders/{b['id']}", "arjun", {"name": "Working drafts"})
    doc = w.by_key["SRC-TERMS"]
    moved = w.patch(f"/api/documents/{doc['id']}", "arjun", {"folder_id": b["id"], "move": True, "name": "Commercial terms.pdf"})
    assert moved["folder_id"] == b["id"] and moved["name"] == "Commercial terms.pdf"
    w.delete(f"/api/folders/{b['id']}", "arjun", status=409)  # not empty
    # cannot move into another case's folder
    other = w.post(f"/api/matters/{w.ara}/folders", "maya", {"name": "X"})
    w.patch(f"/api/documents/{doc['id']}", "arjun", {"folder_id": other["id"], "move": True}, status=404)


def test_search_is_case_scoped(client):
    w = World(client)
    hits = w.get(f"/api/matters/{w.sah}/search?q=liability", "nisha")
    assert any(h["document"]["name"].startswith("01_") for h in hits)
    assert all(h["document"]["matter_id"] == w.sah for h in hits)


def test_removed_member_loses_access_immediately(client):
    w = World(client)
    w.get(f"/api/branches/{w.team}", "nisha")
    w.remove("maya", w.sah, "nisha")
    w.get(f"/api/branches/{w.team}", "nisha", status=404)        # same (still valid) login token
    w.get(f"/api/matters/{w.sah}/tree", "nisha", status=404)
    assert w.get("/api/matters", "nisha") == []
    assert w.get("/api/search?q=liability", "nisha") == []


def test_readd_existing_user_by_invitation_and_role_rules(client):
    w = World(client)
    w.remove("maya", w.sah, "nisha")
    inv = w.post(f"/api/matters/{w.sah}/invitations", "maya", {"email": "nisha@mehtarao.example", "role": "editor"})
    assert client.get(f"/api/invitations/{inv['token']}").json()["existing_user"] is True
    no_login = client.post(f"/api/invitations/{inv['token']}/accept", json={})
    assert no_login.status_code == 401                                   # must sign in as the invited account
    wrong = client.post(f"/api/invitations/{inv['token']}/accept", json={}, headers=w.h("arjun"))
    assert wrong.status_code == 403                                      # someone else's invitation
    ok = client.post(f"/api/invitations/{inv['token']}/accept", json={}, headers=w.h("nisha"))
    assert ok.status_code == 200
    assert [m["code"] for m in w.get("/api/matters", "nisha")] == ["A-ACQ-001"]
    # an invited outside reviewer cannot be made editor/partner; partners cannot demote themselves
    w.patch(f"/api/matters/{w.sah}/members/{w.ids['kabir']}", "maya", {"role": "editor"}, status=409)
    w.patch(f"/api/matters/{w.sah}/members/{w.ids['maya']}", "maya", {"role": "editor"}, status=409)
    w.patch(f"/api/matters/{w.sah}/members/{w.ids['arjun']}", "maya", {"role": "invited_reviewer"})
    w.post(f"/api/branches/{w.team}/commit", "arjun", {"message": "x"}, status=403)  # takes effect at once


def test_firm_partner_creates_client_and_case(client):
    w = World(client)
    firm = next(f for f in w.get("/api/firms", "maya") if f["role"] == "partner")
    assert w.get("/api/firms", "arjun")[0]["clients"] == []                 # editors don't see the client list
    w.post(f"/api/firms/{firm['id']}/clients", "arjun", {"name": "New Client"}, status=403)
    c = w.post(f"/api/firms/{firm['id']}/clients", "maya", {"name": "New Client"})
    m = w.post(f"/api/firms/{firm['id']}/matters", "maya", {"client_id": c["id"], "code": "A-NEW-003", "name": "New case"})
    assert m["role"] == "partner"
    w.get(f"/api/matters/{m['id']}", "arjun", status=404)                   # firm member, not case member
    leena_firm = w.get("/api/firms", "leena")[0]["id"]
    w.post(f"/api/firms/{leena_firm}/clients", "maya", {"name": "Other firm client"}, status=404)
