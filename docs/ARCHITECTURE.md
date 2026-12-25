# Architecture

```
 Browser (Next.js, React, Tiptap)                         FastAPI process (one worker)                    PostgreSQL
 ┌──────────────────────────────┐   REST (Bearer JWT)    ┌─────────────────────────────────────┐        ┌─────────────────────┐
 │ pages: cases, files, review  │ ─────────────────────▶ │ routers/*  ──▶ permissions.require_* │ ─────▶ │ firms, clients,     │
 │ table, editor, history,      │                        │   (firm + case membership, per call) │        │ matters, users,     │
 │ compare, reviews, AI panel   │                        │ services / vcs / extraction / ai     │        │ memberships, …      │
 │                              │  WebSocket /ws/collab  │                                      │        │ revisions (+trigger)│
 │ Y.Doc ◀─▶ LexProvider ───────│ ─────────────────────▶ │ collab.Hub: Room(branch) = pycrdt Doc│ ─────▶ │ working_copies,     │
 │  (y-prosemirror binding)     │  auth, sync, update+id │  every update: access check + INSERT │        │ collab_updates      │
 │                              │  ◀── ack after COMMIT  │  then apply + broadcast              │        │ (unique client id)  │
 │                              │  WebSocket /ws/events  │  access_changed → close/refresh tabs │        │ audit_logs          │
 └──────────────────────────────┘                        │ storage: AES-256-GCM blobs on disk   │        └─────────────────────┘
                                                         └─────────────────────────────────────┘
```

## Modules (backend/app)

| Module | Responsibility |
| --- | --- |
| `config.py`, `db.py` | Settings from `.env`; SQLAlchemy engine/session |
| `models.py` | All tables (see "Data model") |
| `security.py` | Argon2id passwords, JWT, invitation token hashing, AES-256-GCM envelope encryption |
| `permissions.py` | Role → capability table; `matter_access`/`require_matter`/`require_document`/`require_branch` |
| `deps.py` | Current user from Bearer token + server-side session; `audit()` |
| `storage.py` | Encrypted blob store; `SourceUnavailable` on missing/tampered data |
| `docmodel.py` | Block model, hashing, DOCX import/export, PDF paragraphs, HTML preview |
| `ydoc.py` | Yjs (y-prosemirror layout) ⇄ blocks; server-side writes (merge/restore/AI) |
| `collab.py` | Collaboration hub (rooms, protocol, acks, presence, conflicts, revocation, sweep) |
| `services.py` | Draft creation, branches, commits, atomic "live text + records" transactions |
| `vcs.py` | Revision creation, DAG, merge base, diff, three-way merge, resolutions |
| `extraction.py` | Review-table finder and status rules |
| `ai/providers.py`, `ai/service.py` | Provider interface, demo provider, runner, reply gate |
| `routers/*` | HTTP API (auth, workspace, files, drafts, reviews, evidence, ai) |
| `cli.py` | `init-env`, `migrate`, `reset` (seed), `stage-replacement` |

## Data model (main records)

* **Access:** `firms`, `clients`, `matters`, `users`, `firm_memberships(role)`, `matter_memberships(role)`,
  `auth_sessions`, `invitations(token_hash, expires_at, used_at, revoked_at)`.
* **Files:** `folders(parent_id)`, `documents(kind=file|draft, source_key)`, `file_versions(version_no,
  sha256, storage_key, wrapped_dek, paragraphs_enc, status=current|older, replaces_version_id)`.
* **Drafts:** `branches(head_revision_id, protected)`, `revisions(seq, content JSON, content_hash, kind,
  author, message, idempotency_key)`, `revision_parents(revision_id, position, parent_id)`,
  `working_copies(snapshot, upto_update_id)`, `collab_updates(branch_id, client_update_id UNIQUE, update)`,
  `collab_conflicts`.
* **Evidence:** `citations(block_id → file_version_id + paragraph_index + quote)`, `comments(branch,
  revision, block_id, quote)` + `comment_events`, `findings(file_version_id, paragraph_index, kind)`,
  `corrections(status, approved_by)`.
* **Review:** `review_requests(status, current_preview_id)`, `review_events`, `merge_previews(source_rev,
  target_rev, base_rev, result, resolutions, merged_hash)`, `approvals(source_rev, target_rev, base_rev,
  merged_hash, status)` UNIQUE(review, preview, approver), `merge_records` UNIQUE(review).
* **AI:** `ai_context_items(version, deleted_at)`, `ai_requests(input_revision, block_id, selection,
  context_snapshot, context_hash, status, outcome, current_attempt_no, proposal_attempt_no)`,
  `ai_attempts`, `ai_reply_events` UNIQUE(request, attempt, provider_reply_id), `ai_duplicate_events`.
* **Audit:** `audit_logs(actor, action, outcome, matter, document, branch, revision, details-ids-only)`.

```
 revisions ◀── revision_parents (position 0 = target/first parent, 1 = merged-in source)
    ▲  ▲
    │  └──────────── branches.head_revision_id
    │
 merge_previews (source_rev, target_rev, base_rev, merged_hash) ◀── approvals (same 4 values) ◀── merge_records
    ▲
 review_requests (status) ──▶ review_events (history: submitted, preview, approved, approval_invalidated, merged…)
```

## Document model

A revision is `{"blocks": [...]}`; each block has a persistent `id` (the editor's `blockId` node
attribute) and a type (`heading`, `paragraph`, `list_item` with list kind/depth, `table`). Runs carry
`bold`/`italic`/`underline` marks. Everything that needs a *location* (diff, merge, comments,
citations, AI selections, offline conflicts) uses the block id plus, where needed, quoted text.

## Collaboration

* Browser: Tiptap's Collaboration extension binds ProseMirror to a `Y.Doc`. `LexProvider`
  (`frontend/src/lib/collab.ts`) batches local Yjs updates (120 ms), gives each batch a UUID and keeps
  it pending until the server's `ack`. On reconnect it receives the missing updates first, checks
  same-paragraph offline conflicts, then re-sends pending batches with their original ids.
* Server: one `Room` per branch holds a pycrdt `Doc`. For each update: lock room → in a worker thread,
  check current edit permission and insert into `collab_updates` (unique `(branch, client_update_id)`)
  → commit → apply to the room doc → broadcast → `ack`. A duplicate id gets `ack: duplicate` and is not
  stored again. On first use after restart a room is rebuilt from `working_copies.snapshot` + newer
  `collab_updates` (compacted when the log grows).
* Server-originated changes (merge, restore, AI acceptance, discard, conflict resolution) compute the
  Yjs update on a clone and store it **in the same transaction** as their revision/merge/approval rows;
  only after commit is it applied to the live doc and broadcast (`Hub.run_edit`).
* Branch merging is a separate, explicit operation on saved revisions; live co-editing never crosses
  branches.

## Merge

1. Merge base: BFS ancestors of both heads; keep common ancestors that are not ancestors of another
   common ancestor; exactly one → base, none or several → refuse with an explanation.
2. For every block id: unchanged on one side → take the other side; same change → take it; different
   changes → conflict; edited on one side and deleted on the other → conflict. Paragraph order follows
   the side that re-ordered (both re-ordered differently → an "order" decision).
3. Resolutions (`target`/`source`/`both`/`custom`/`delete` + reason) produce the merged content and its
   SHA-256. Approval stores that hash with the three revision ids. Merge recomputes from the immutable
   revisions and refuses on any mismatch.

## AI request lifecycle

`queued → running → waiting_for_review → completed(accepted|rejected|undone)`; `failed` (error or
access removed: `outcome=blocked`); `cancelled`. Replies go through `ai/service.py::deliver_reply`
(duplicate, cancelled, old attempt, access, context, selection). Retry increments the attempt number.
Acceptance is a revision of kind `ai` created with the same branch/version checks as a human commit,
together with the live-text edit, in one transaction.
