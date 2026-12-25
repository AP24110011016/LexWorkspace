# API reference

Base URL `http://localhost:8000`. All `/api` routes except login, health and invitation lookup/accept
need `Authorization: Bearer <access_token>`. Interactive OpenAPI docs: `http://localhost:8000/docs`.
Errors are `{"detail": "..."}`; unauthorised or unknown resources return **404**.

## Auth & invitations
| Method | Path | Notes |
| --- | --- | --- |
| POST | `/api/auth/login` | `{email, password}` → `{access_token, expires_at, user}` |
| POST | `/api/auth/logout` | revokes the server-side session |
| GET | `/api/auth/me` | user, firms, cases + roles, capability table |
| GET | `/api/invitations/{token}` | invitation details (410 if used/expired) |
| POST | `/api/invitations/{token}/accept` | new user: `{name, password}`; existing user: signed in as that user |

## Workspace
| Method | Path | Capability |
| --- | --- | --- |
| GET | `/api/matters` | cases the user can access |
| GET | `/api/matters/{id}` | read — case, members, branches, reviews, recent activity |
| GET | `/api/firms` · POST `/api/firms/{id}/clients` · POST `/api/firms/{id}/matters` | firm partner |
| GET | `/api/matters/{id}/members` | read |
| PATCH / DELETE | `/api/matters/{id}/members/{user_id}` | manage_members (role change / removal; live sessions updated) |
| POST / GET | `/api/matters/{id}/invitations` | manage_members (token shown once) |
| DELETE | `/api/invitations/{id}` | manage_members (revoke) |
| GET | `/api/matters/{id}/activity` | view_audit |

## Files & search
| Method | Path | Notes |
| --- | --- | --- |
| GET | `/api/matters/{id}/tree` | folders + documents with versions |
| POST | `/api/matters/{id}/folders` · PATCH/DELETE `/api/folders/{id}` | manage_files (`move: true` to move) |
| POST | `/api/matters/{id}/files` | upload (multipart `file`, `folder_id`) — validated, encrypted |
| POST | `/api/documents/{id}/versions` | upload a replacement version (old one kept, `older`) |
| GET / PATCH | `/api/documents/{id}` | details / rename / move |
| GET | `/api/documents/{id}/preview?version_id=` | PDF inline or safe HTML for DOCX |
| GET | `/api/file-versions/{id}/download` | original bytes (audited) |
| GET | `/api/file-versions/{id}/paragraphs` | extracted paragraphs, `available=false` if source unavailable |
| POST | `/api/documents/{id}/import-draft` | Word file → editable draft with citations |
| GET | `/api/matters/{id}/search?q=` · `/api/search?q=` | case-scoped / all accessible cases |

## Drafts, versions, comments
| Method | Path | Notes |
| --- | --- | --- |
| POST | `/api/matters/{id}/drafts` | blank draft |
| GET / POST | `/api/documents/{id}/branches` | list / create `{name, from_revision_id}` |
| GET / PATCH | `/api/branches/{id}` | status (`dirty`, head, can_edit) / `{protected}` |
| GET | `/api/branches/{id}/working` | current live text (blocks) |
| POST | `/api/branches/{id}/commit` | `{message, idempotency_key}` → immutable revision |
| POST | `/api/branches/{id}/restore` | `{revision_id}` → new revision with old text |
| POST | `/api/branches/{id}/discard` | live text back to last saved version |
| GET | `/api/documents/{id}/revisions` · `/api/revisions/{id}` | history / one revision |
| GET | `/api/documents/{id}/compare?from=&to=` | diff; `working:<branch_id>` for unsaved text |
| GET | `/api/revisions/{id}/export.docx` | Word export of an exact revision |
| GET / POST | `/api/branches/{id}/comments` | with anchor state (anchored/moved/needs_review/unresolved) |
| POST | `/api/comments/{id}/reply|resolve|reopen` | |
| GET | `/api/branches/{id}/references` | citations + comments, source version states |
| GET | `/api/branches/{id}/conflicts` · POST `/api/conflicts/{id}/resolve` | offline-edit conflicts |

## Reviews & merge
| Method | Path | Notes |
| --- | --- | --- |
| POST / GET | `/api/documents/{id}/reviews` · GET `/api/matters/{id}/reviews` | create `{source_branch_id, target_branch_id, title, reviewer_ids, submit}` |
| GET | `/api/reviews/{id}` | review, preview, approvals history, events, merge |
| POST | `/api/reviews/{id}/submit|comment|request-changes|close` | |
| POST | `/api/reviews/{id}/preview` | fresh three-way merge for current heads |
| POST | `/api/previews/{id}/resolve` | `{conflict_id, choice: target|source|both|custom|delete, text?, reason}` |
| POST | `/api/reviews/{id}/approve` | partner; `{preview_id}`; repeat = no-op |
| POST | `/api/reviews/{id}/merge` | valid approval required; atomic; repeat returns `already_merged` |

## Review table
| Method | Path | Notes |
| --- | --- | --- |
| GET | `/api/matters/{id}/review-table?docs=id,id` | rows with findings (current/older), status, corrections |
| POST | `/api/matters/{id}/corrections` | `{field, value, reason}` (lawyer correction) |
| POST | `/api/corrections/{id}/approve|withdraw` | approve: partner only |

## AI
| Method | Path | Notes |
| --- | --- | --- |
| GET | `/api/ai/scenarios` | demo scenarios + providers |
| POST | `/api/branches/{id}/ai/rewrite` | `{block_id, selection, offset, instruction, scenario, provider}` |
| GET | `/api/branches/{id}/ai/requests` · `/api/ai/requests/{id}` | status, attempts, replies and decisions |
| POST | `/api/ai/requests/{id}/accept|reject|undo|cancel|retry|feedback` | retry `{refresh_input}` |
| POST | `/api/ai/requests/{id}/demo/deliver` | demo control: release a held (late) reply |
| GET / POST | `/api/matters/{id}/ai-context` · PATCH/DELETE `/api/ai-context/{id}` | case instructions |

## WebSockets
* `/ws/collab/{branch_id}` — collaboration protocol (see `app/collab.py` docstring).
  Close codes: 4401 not signed in, 4403 no access / access removed, 4409 role changed (reconnect).
* `/ws/events` — per-user notifications (`access_changed`).
