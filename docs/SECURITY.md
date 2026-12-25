# Security and privacy

## Authentication and sessions
* Passwords: Argon2id (`argon2-cffi` defaults). Wrong email and wrong password give the same answer.
* Login creates an `auth_sessions` row; the JWT (HS256, `LEX_JWT_SECRET`) carries only user id,
  session id and expiry. Every request re-loads the session (not revoked, not expired) and the user.
  Logout revokes the session server-side. Tokens are sent in the `Authorization` header (no cookies →
  no CSRF surface); the browser keeps them in `sessionStorage` (per tab).
* WebSockets: the token is sent in the first message, never in the URL (URLs end up in logs).

## Authorisation (Task 01, brainstorming Q1–Q3)
* Single decision point: `app/permissions.py::matter_access` joins `matter_memberships` with
  `firm_memberships` for the case's firm. No permission is cached in tokens or in the browser.
* Every endpoint that touches case data calls `require_matter` / `require_document` /
  `require_branch` with a capability (`read`, `download`, `edit`, `approve`, …). Search builds its
  case list from `accessible_matter_ids`. Previews/downloads go through the same check.
* Unauthorised and non-existent resources both answer **404 "Not found"**, and search returns nothing
  — no file names, counts or existence leak through errors or results. Private responses carry
  `Cache-Control: no-store`.
* Collaboration: checked on connect, **on every update in the same transaction that stores it**, by a
  10-second sweep of open sockets, and pushed: removing a member closes their live editors (close code
  4403) and notifies their open tabs via `/ws/events`. A reconnecting tab with an old login is refused
  and its pending changes are never stored (`tests/test_collab.py::test_access_removed_while_offline_pending_edit_not_saved`).
* AI: requests need `ai_rewrite`; the reply gate re-checks the requester's current access; acceptance
  re-checks the accepting user. A case lists which AI services may receive its text
  (`matters.ai_allowed_providers`, default `demo` = local only). Context sent is only the selection, its
  paragraph, the instruction and *this case's* active instructions.
* Limit: removing access cannot erase a file already downloaded or text already displayed.

## Encryption at rest
* Uploaded files: per-file random 256-bit data key, AES-256-GCM (`cryptography`), associated data =
  file-version id (a blob copied to another record fails to decrypt). The data key is wrapped with the
  master key (`LEX_MASTER_KEY`, AES-256-GCM). Extracted paragraph text (used for search and the source
  viewer) is encrypted the same way. Tampered/missing blobs → "Source unavailable", never wrong data.
* Not covered (documented limitation): draft text in PostgreSQL (revisions, Yjs updates). Production
  should add database/disk encryption and a KMS for the master key with rotation.

## Uploads
* Allowed: `.pdf` (must start with `%PDF-`) and `.docx` (must be a ZIP containing
  `word/document.xml`); size limit `LEX_MAX_UPLOAD_BYTES`; file names sanitised. DOCX previews are
  rendered server-side to escaped HTML and served with `Content-Security-Policy: default-src 'none'`
  inside a sandboxed iframe.

## Integrity
* Saved versions are immutable: PostgreSQL triggers reject UPDATE/DELETE on `revisions` and
  `revision_parents` (migration `0002_immutable_revisions.py`).
* Branch heads advance with compare-and-set; merges lock rows and are unique per review; approvals are
  unique per (review, preview, approver); collaboration updates unique per client id; AI replies unique
  per (request, attempt, reply id).

## Logging
* `audit_logs` stores who/what/which case, document, branch and revision, plus ids and short labels.
  It never stores document text, passwords, tokens or keys. Application logs print the same fields.
  Request bodies are never logged.
  Search terms are redacted from the uvicorn access log (`?q=<redacted>`, `app/main.py::RedactSearchTerms`,
  tested in `tests/test_engine_units.py::test_access_log_redacts_search_terms`).

## Not implemented (prototype)
Rate limiting/lockout, MFA, key rotation/KMS, malware scanning of uploads, multi-worker deployment.
