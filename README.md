# LexWorkspace — secure collaborative legal document workspace

Submission for the **Workspace Developer Internship Assignment** (Exploration Lab, IIT Kanpur).
LexWorkspace is a local prototype where a law firm's team can keep each client's case private, edit
agreements together, branch and merge drafts with partner approval, and review AI rewrite suggestions.

> The firms, clients, people and agreements are **fictional assignment data**. Dates inside the
> documents belong to the June–July 2027 case story.
>
> **Demo-mode disclosure:** the AI assistant uses **prepared (simulated) replies** from
> `sample_data/ai_cases.json` — no real model or API key is used or needed. Permission, version,
> cancellation and conflict checks around those replies are real. Details in [§25](#25-demo-mode-and-simulated-behaviour-disclosure).

## Contents

1. [Problem statement](#1-problem-statement) · 2. [Objectives](#2-project-objectives) · 3. [Features by task](#3-features-mapped-to-the-five-tasks)
4. [Technology stack](#4-technology-stack) · 5. [Architecture](#5-architecture-overview) · 6. [Folder structure](#6-project-folder-structure)
7. [Prerequisites](#7-prerequisites) · 8. [Installation](#8-installation-fresh-copy-step-by-step) · 9. [Environment](#9-environment-configuration)
10. [Database](#10-database-setup-migrations-seed-reset) · 11. [Start backend](#11-start-the-backend) · 12. [Start frontend](#12-start-the-frontend)
13. [URLs](#13-urls) · 14. [Starting again after a restart](#14-starting-again-after-restarting-the-laptop) · 15. [Demo credentials](#15-demo-credentials-local-only)
16. [Main workflows](#16-how-to-try-the-main-workflows) · 17. [Backend tests](#17-backend-tests) · 18. [Frontend tests and build](#18-frontend-tests-and-build)
19. [Browser E2E](#19-browser-end-to-end-tests-playwright) · 20. [Yjs interop](#20-yjs-interoperability-check) · 21. [Troubleshooting](#21-troubleshooting)
22. [Security](#22-security-considerations) · 23. [Limitations](#23-known-limitations) · 24. [Libraries and AI help](#24-ai-tools-and-third-party-libraries-used)
25. [Demo-mode disclosure](#25-demo-mode-and-simulated-behaviour-disclosure) · 26. [Design choices and assumptions](#26-design-choices-and-assumptions)

---

## 1. Problem statement

Legal teams work on confidential client matters with many people, drafts and source documents.
If someone can browse another client's papers, keep access after leaving the case, silently
overwrite a colleague's wording, merge an unreviewed draft, or apply an out-of-date AI suggestion,
confidential information leaks or work is lost. The assignment asks for one local application where a
legal team can **manage documents, edit together, prepare separate drafts, review changes, and
approve and merge them** — with permissions, saved work, and merge correctness as the priorities.

## 2. Project objectives

* Keep each firm's and each case's files private; check **firm membership and case role on the
  server for every read, change, search, preview, download and live subscription**.
* Let people edit a document together in real time without losing anyone's work, and say honestly
  whether it is *Saved*, *Saving* or *Offline*.
* Keep saved versions immutable; branch, compare, three-way merge, and merge **only the exact
  versions and wording a partner approved**, atomically.
* Tie every comment, finding and AI proposal to the right document, branch, version and paragraph.
* Show AI suggestions as proposals a person accepts or rejects; a late or stale reply can never
  overwrite newer work.

## 3. Features mapped to the five tasks

| Task | What is implemented (all enforced on the server) |
| --- | --- |
| **01 Workspace** | Login (Argon2id passwords, JWT bound to a server-side session that logout revokes); firms, clients, cases; roles partner / editor / invited reviewer; single-use, expiring invitations; nested folders; upload with extension, signature and size checks; move/rename; case-scoped search; preview and authorised download; AES-256-GCM encryption of stored files; member removal / role change pushed to open tabs and live editors; audit log; per-case activity, team, branches and review lists. |
| **02 Editor** | Tiptap editor (headings, bold/italic/underline, bullet and numbered lists, tables) with autosave; DOCX import/export (Hindi preserved); PDF preview; source panel beside the draft; comments on paragraphs or passages with reply / resolve / reopen; persistent paragraph ids so comments and citations follow moved clauses; comment on a deleted paragraph is kept as "location unresolved"; review table (effective date / liability cap / notice period) with sentence-level links, conflicts, "Unknown — not 0"; lawyer corrections kept separate from partner approval; source replacement that keeps old links ("Older version" / "Source unavailable"). |
| **03 Real-time** | Yjs CRDT over an authenticated WebSocket hosted in the API process; live cursors and presence; "Saved" shown only after the database commit is acknowledged; offline edits kept in the tab; same-paragraph offline edits recorded as a conflict with both texts; idempotent retries; restart-safe; access removal closes live sockets, and a removed user's pending edit is shown as **not saved**. |
| **04 Version control** | Immutable full-snapshot revisions (PostgreSQL triggers reject UPDATE/DELETE); branches; restore-as-new-version; word-level diff; merge base = lowest common ancestor (ambiguous or missing base is refused with an explanation); clause-by-clause three-way merge; conflict resolution with recorded reason; Draft → In Review → Changes Requested → Approved → Merged; approval bound to source head + target head + base + merged-text hash; atomic, idempotent merge; open comments carried over; export of the exact approved revision. |
| **05 AI** | One selected-text rewrite action; queued / running / failed / waiting for review / completed / cancelled with progress and source references; accept (creates a normal revision), reject, undo, cancel, retry, feedback; case instructions with sources (correct/delete); per-case list of AI services allowed to receive case text; every reply passes one gate that rechecks duplicates, cancellation, attempt number, permission, context and the live paragraph. All eight `ai_cases.json` scenarios are reproducible from the UI and covered by tests. |

Size: backend ≈ 5.6k lines of Python, frontend ≈ 2.7k lines of TypeScript, tests ≈ 1.4k lines.

## 4. Technology stack

| Layer | Choice |
| --- | --- |
| Frontend | Next.js 14 (App Router), React 18, TypeScript, Tailwind CSS, Tiptap/ProseMirror, Yjs + y-prosemirror |
| Backend | Python, FastAPI, SQLAlchemy 2, Alembic, Pydantic, uvicorn (one worker), pycrdt (Yjs-compatible CRDT) |
| Database | PostgreSQL 16 (one database for everything) |
| Security libs | argon2-cffi, PyJWT, `cryptography` (AES-256-GCM) |
| Documents | python-docx (DOCX import/export), pypdf (PDF text) |
| Tests | pytest (real PostgreSQL), Vitest, Playwright (Chromium) |

## 5. Architecture overview

```
 Browser (Next.js, Tiptap, Yjs)
   │  REST  /api/*            JSON + file upload/download, Authorization: Bearer <token>
   │  WS    /ws/collab/{id}   Yjs updates for one branch (token sent in first message)
   │  WS    /ws/events        "your access changed" notifications
   ▼
 FastAPI (single process)
   ├─ permissions.py  one decision point: firm membership + case membership + role capability
   ├─ routers/        files · drafts · reviews (merge) · evidence (review table) · ai · matters · auth
   ├─ collab.py       Yjs hub: authorises & stores each update in a DB transaction, then broadcasts
   ├─ vcs.py          diff, merge base (LCA), three-way merge
   └─ ai/             demo provider + one reply gate
   ▼
 PostgreSQL (users, memberships, files, revisions, branches, approvals, merges, comments, collab updates, AI requests, audit log)
 + encrypted blobs on disk (backend/storage/)
```

More detail: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md), [`docs/SECURITY.md`](docs/SECURITY.md), [`docs/API_DOCUMENTATION.md`](docs/API_DOCUMENTATION.md).

## 6. Project folder structure

```
lexworkspace/                 <- PROJECT ROOT (run docker compose and Playwright scripts here)
├── backend/                  FastAPI app
│   ├── app/                  application code (routers/, ai/, collab.py, vcs.py, models.py, cli.py …)
│   ├── alembic/versions/     database migrations (0001 schema, 0002 immutable revisions)
│   ├── tests/                pytest suite
│   └── requirements.txt
├── frontend/                 Next.js app
│   ├── src/app/              pages (login, home, matters/[id], drafts/[docId], reviews/[id], sources/…)
│   ├── src/components/       editor, panels, shell, UI helpers
│   ├── src/lib/              API client, collaboration provider, editor schema, conflict detection
│   ├── scripts/yjs-interop.mjs
│   └── package.json
├── database/init/            Docker init script (creates the test database)
├── sample_data/              the supplied assignment inputs, unchanged (sources/ has the nine documents)
├── scripts/e2e_browser.py    Playwright browser check with five real browser sessions
├── docs/                     assignment PDF, architecture, API, security, demo guide, test report, answer guides
├── docker-compose.yml        PostgreSQL 16 for local use
├── .env.example              configuration template
└── requirements-e2e.txt      Playwright dependency (browser E2E only)
```

## 7. Prerequisites

| Software | Version tested | Notes |
| --- | --- | --- |
| OS | Ubuntu 24.04 (Linux) | macOS and Windows 10/11 **with WSL2** should work but were **not tested** |
| Python | 3.12.3 | 3.11+ expected to work (earlier project runs used 3.13) |
| Node.js / npm | 22 / 10 | Node 18.18+ is the Next.js 14 minimum |
| PostgreSQL | 16 | Either Docker (`docker compose`) **or** a local PostgreSQL 14+ install |
| Chromium via Playwright | installed by a command below | only for the optional browser E2E test |

Free ports: **3000** (web), **8000** (API), **5432** (PostgreSQL); the crash-recovery tests briefly use **8765**.
No paid accounts, API keys, or model downloads are needed.

## 8. Installation (fresh copy, step by step)

Unzip the submission, then open a terminal **in the project root** (the folder that contains `backend/`,
`frontend/` and `docker-compose.yml`). In the commands below, `<ROOT>` means that folder.

```bash
unzip LexWorkspace_Final_Submission.zip
cd lexworkspace            # <ROOT>
```

### Step 1 — PostgreSQL (choose A or B)

**A. Docker** (from `<ROOT>`):

```bash
docker compose up -d
```

This creates user `lex` / password `lex` and the databases `lexworkspace` and `lexworkspace_test`
(the second one is created by `database/init/01-test-db.sql`, **only the first time** the volume is created).

**B. A PostgreSQL you installed yourself** (Linux example; on macOS use `psql postgres` instead of `sudo -u postgres psql`):

```bash
sudo -u postgres psql -c "CREATE USER lex WITH PASSWORD 'lex';"
sudo -u postgres psql -c "CREATE DATABASE lexworkspace OWNER lex;"
sudo -u postgres psql -c "CREATE DATABASE lexworkspace_test OWNER lex;"
```

### Step 2 — Backend (terminal 1, from `<ROOT>`)

```bash
python3 -m venv .venv
source .venv/bin/activate              # Windows (PowerShell, not WSL): .venv\Scripts\Activate.ps1
pip install -r backend/requirements.txt
cd backend                             # <ROOT>/backend  — stay here for the next commands
python -m app.cli init-env             # writes <ROOT>/.env with fresh random secrets
python -m app.cli reset                # creates the tables and loads the starting users, cases and documents
uvicorn app.main:app --port 8000       # leave this running (API + WebSockets)
```

`python -m app.cli reset` must be run from `<ROOT>/backend`. The API is ready when the terminal shows
`LexWorkspace API ready`.

### Step 3 — Frontend (terminal 2, from `<ROOT>`)

```bash
cd frontend                            # <ROOT>/frontend
npm ci
npm run build
npm start                              # leave this running — serves http://localhost:3000
```

For development with hot reload use `npm run dev` instead of `npm run build && npm start`.

### Step 4 — Open the app

Go to **http://localhost:3000**, click a demo account on the login page (see [§15](#15-demo-credentials-local-only)).

## 9. Environment configuration

`python -m app.cli init-env` copies `.env.example` to `<ROOT>/.env` and replaces the two `change-me`
secrets with random values (use `--force` to regenerate; **regenerating the master key makes previously
uploaded encrypted files unreadable — run `reset` afterwards**). The backend reads `<ROOT>/.env` no
matter which folder it is started from; real environment variables win over the file.

| Variable | Meaning |
| --- | --- |
| `LEX_DATABASE_URL` | SQLAlchemy URL, default `postgresql+psycopg://lex:lex@localhost:5432/lexworkspace` (must use the `postgresql+psycopg://` form) |
| `LEX_JWT_SECRET` | Signing key for login tokens (generated) |
| `LEX_MASTER_KEY` | 32 random bytes, base64 — AES-256 key that wraps per-file data keys (generated) |
| `LEX_ACCESS_TOKEN_MINUTES` | Session lifetime (default 480) |
| `LEX_INVITATION_HOURS` | Invitation link lifetime (default 72) |
| `LEX_MAX_UPLOAD_BYTES` | Upload limit (default 10 MB) |
| `LEX_CORS_ORIGINS` | Allowed browser origins (default `http://localhost:3000,http://127.0.0.1:3000`) |
| `LEX_STORAGE_DIR` | Encrypted file folder (default `backend/storage`) |
| `LEX_TEST_DATABASE_URL` | Database used by `pytest` (default `…/lexworkspace_test`); it is **wiped before every test** |

The frontend talks to `http://localhost:8000` by default. If the API runs elsewhere, create
`frontend/.env.local` containing `NEXT_PUBLIC_API_URL=http://host:port` and **rebuild** the frontend
(`npm run build`). (The `NEXT_PUBLIC_API_URL` line in the root `.env.example` is only a reminder; Next.js reads `frontend/.env.local`.)

## 10. Database setup, migrations, seed, reset

* Migrations (Alembic): `backend/alembic/versions/0001_initial_schema.py` and
  `0002_immutable_revisions.py` (triggers that make saved versions immutable). Run from `<ROOT>/backend`: `python -m app.cli migrate`.
* **Seed/reset before each scenario** (from `<ROOT>/backend`): `python -m app.cli reset` — migrates,
  truncates all tables, deletes stored blobs, then imports `seed_data.json` and the eight starting
  documents (hash-checked against `source_manifest.json`). **Restart the API afterwards** so no live
  session from the previous run survives.
* Source-replacement check: upload `07_acquisition_agreement_v2.docx` as a replacement version of
  `01_acquisition_agreement_v1.docx` in the UI (case → Documents → select the file → *Upload replacement
  version…*), or run `python -m app.cli stage-replacement`.
* No special database setup is needed for atomic merges beyond a normal PostgreSQL database: the merge
  writes the merge revision, parent links, branch head (compare-and-set), merge record, approval and
  review status, copied comments, audit row and the Yjs update in **one transaction**
  (`app/routers/reviews.py::merge`). Row locks and unique constraints make repeated merges no-ops.
* What the seed creates: firms, clients, cases, users and memberships exactly as in `seed_data.json`
  (Kabir's invitation is already accepted); files 01–06 in the Sahyadri case (folders *Agreements*,
  *Client instructions*, *Supporting documents/Commercial*), 08 in Aravali, 09 in Malabar; **07 is not
  imported** (kept for the replacement check); an editable draft *"Sahyadri acquisition agreement
  (working draft)"* imported from 01 with a citation from every paragraph to its source paragraph, on
  branches `main` (protected: changes only through an approved merge) and `team-draft` (shared live
  branch); case instructions for the AI assistant.

## 11. Start the backend

From `<ROOT>/backend`, with the virtual environment active (`source ../.venv/bin/activate`):

```bash
uvicorn app.main:app --port 8000
```

Use **one worker** only (live documents are held in this process). Health check: `curl http://localhost:8000/api/health` → `{"ok":true}`.

## 12. Start the frontend

From `<ROOT>/frontend`:

```bash
npm run build && npm start     # production mode, after the first build you can just run: npm start
# or for development:
npm run dev
```

## 13. URLs

| What | URL |
| --- | --- |
| Web app | http://localhost:3000 |
| API | http://localhost:8000 (health: `/api/health`) |
| Interactive API docs (OpenAPI) | http://localhost:8000/docs |

## 14. Starting again after restarting the laptop

Nothing needs re-installing. Your data stays in PostgreSQL.

1. **Start PostgreSQL**: Docker → `docker compose up -d` (from `<ROOT>`); native Linux → `sudo systemctl start postgresql`; macOS Homebrew → `brew services start postgresql@16`. (Docker Desktop must be running first.)
2. **Terminal 1** — backend:
   ```bash
   cd <ROOT>/backend
   source ../.venv/bin/activate
   uvicorn app.main:app --port 8000
   ```
3. **Terminal 2** — frontend:
   ```bash
   cd <ROOT>/frontend
   npm start
   ```
4. Open http://localhost:3000. For a clean demo state run `python -m app.cli reset` in `<ROOT>/backend` (with the venv active) **before** step 2, or stop and restart the API afterwards.

## 15. Demo credentials (local only)

These are **fictional local demo accounts created by the seed command. They are not real credentials.**
The login page also lists them as one-click buttons.

| User | Email | Password | Access |
| --- | --- | --- | --- |
| Maya Sen — partner | maya@mehtarao.example | `Maya-Lex-2026!` | Sahyadri, Aravali |
| Arjun Rao — editor | arjun@mehtarao.example | `Arjun-Lex-2026!` | Sahyadri, Aravali |
| Nisha Verma — editor | nisha@mehtarao.example | `Nisha-Lex-2026!` | Sahyadri only |
| Kabir Das — invited reviewer | kabir@reviewer.example | `Kabir-Lex-2026!` | Sahyadri only |
| Leena Shah — partner (other firm) | leena@iyermenon.example | `Leena-Lex-2026!` | Malabar only |

Each **browser tab keeps its own session** (`sessionStorage`), so two or three users can work side by
side in separate tabs, windows or browser profiles.

### Role permissions (server-side table: `backend/app/permissions.py::CAPABILITIES`)

| Action | Partner | Editor | Invited reviewer |
| --- | :-: | :-: | :-: |
| Read, preview, download, search the case | ✓ | ✓ | ✓ |
| Comment, review comments, request changes | ✓ | ✓ | ✓ |
| Edit drafts, upload/replace/move/rename files, folders | ✓ | ✓ | – |
| Create branches, save versions, restore, request review | ✓ | ✓ | – |
| Resolve merge conflicts, use AI rewrite, manage AI case instructions | ✓ | ✓ | – |
| **Approve** a merge, approve review-table corrections | ✓ | – | – |
| **Merge** (only with a currently valid partner approval) | ✓ | ✓ | – |
| Invite, change roles, remove members, protect branches | ✓ | – | – |

Every check needs **both** a firm membership in the case's firm and a case membership, read from the
database on every request and every collaborative message. Unauthorised IDs answer **404 Not found**
(not 403) so other cases' documents cannot be probed.

## 16. How to try the main workflows

The full click-by-click walkthrough is **[`docs/DEMO_GUIDE.md`](docs/DEMO_GUIDE.md)**. A 3–4 minute video
plan is in [`docs/FINAL_DEMO_SCRIPT.md`](docs/FINAL_DEMO_SCRIPT.md). Short version:

1. **Privacy** — sign in as Maya → *Aravali Research* → preview `08_aravali…pdf`. Sign in as Nisha (second tab/profile): no Aravali case; Aravali URLs say "does not exist or you do not have access"; search finds nothing. Leena sees only *Malabar*.
2. **Shared editing** — Arjun and Nisha open *Sahyadri acquisition agreement (working draft)*, branch `team-draft`; type in one window and watch it appear in the other with a coloured cursor and a "✓ All changes saved" status. *Test tools ▾* simulates going offline, losing a "Saved" reply, and re-sending.
3. **Evidence** — case → *Review table*: different dates/amounts with links to the exact source sentence; notice period "Unknown (not 0)". Draft → *Source* tab shows the source passage beside each paragraph.
4. **Branch, review, merge** — Draft → *History* → *Branch from here*; edit and *Save version*; *Request review…* → Maya prepares the merge preview, resolves conflicts, approves, merges. Changing a branch after approval invalidates the approval.
5. **AI** — Draft → *AI* tab: select text in one paragraph, *Ask AI*, then accept, reject, or undo. The scenario selector reproduces the eight `ai_cases.json` cases.
6. **Recovery** — restart the API after a saved edit: the text and history are still there. Interrupted merge: see DEMO_GUIDE §4.6 (`LEX_CRASH_POINT=merge_before_commit`).

### Measured edit-to-screen time

* **Server path:** Arjun's edit over a real WebSocket → stored in PostgreSQL → broadcast → received on Nisha's socket: **median ≈ 6 ms, max ≈ 10–11 ms** over 20 edits on localhost (`test_restart_after_lost_ack_keeps_edit_once_and_measures_latency`, `time.perf_counter()`; written to `backend/.latency.txt`). Latest run: median 7.1 ms, max 12.3 ms.
* **Browser to browser:** typing a marker in Arjun's Chromium tab until it appears in Nisha's tab: **≈ 160–360 ms** (160 ms, 354 ms and 262 ms in three separate runs; it varies with machine load), measured by `scripts/e2e_browser.py` with Playwright on one clock. It includes the client's deliberate 120 ms send batching and keystroke time.
* **Delay/order tests:** updates for one branch are processed in arrival order under a per-branch lock; Yjs makes the result independent of order, and the tests vary which user's offline edit arrives first. Reordering *inside* one WebSocket cannot happen (TCP), so that variant is not testable in this design.

## 17. Backend tests

Run from `<ROOT>/backend`, venv active, PostgreSQL running and the `lexworkspace_test` database created (Step 1):

```bash
cd <ROOT>/backend
source ../.venv/bin/activate
pytest -q
```

Expected: **50 passed** in about 2 minutes. The tests use real PostgreSQL, wipe and re-seed the **test** database before every test, and
the process tests start and `SIGKILL` real uvicorn servers on port 8765 (override with `LEX_TEST_PORT`).
They do not touch the `lexworkspace` database. Test descriptions: [`docs/TEST_REPORT.md`](docs/TEST_REPORT.md).

## 18. Frontend tests and build

```bash
cd <ROOT>/frontend
npm ci                  # first time only
npm run typecheck
npm test
npm run build
```

## 19. Browser end-to-end tests (Playwright)

Needs the API on :8000 and the frontend on :3000 running (production build or `npm run dev`) on a **freshly reset** database
(`python -m app.cli reset` in `<ROOT>/backend`, then restart the API). Then, in a third terminal from `<ROOT>`:

```bash
cd <ROOT>
source .venv/bin/activate
pip install -r requirements-e2e.txt
python -m playwright install chromium
python scripts/e2e_browser.py
```

It drives five real Chromium sessions (Arjun, Nisha, Maya, Kabir, Leena) and prints 17 PASS/FAIL checks;
screenshots go to `scripts/e2e-shots/`. On Linux, if Chromium is missing system libraries run
`python -m playwright install-deps chromium`.

## 20. Yjs interoperability check

Verifies that a real browser-side Yjs / y-prosemirror / Tiptap-schema document and the server's pycrdt document
decode each other's updates (bold, italic, Hindi, lists). Needs the API running on :8000 on a reset database; from `<ROOT>`:

```bash
cd <ROOT>
node frontend/scripts/yjs-interop.mjs
```

It exits with code 0 and prints "decode server doc with Tiptap schema: OK …" and "server ack: saved"; any mismatch throws.
(Run `npm ci` in `frontend/` first so `yjs` is installed.)

## 21. Troubleshooting

| Symptom | Fix |
| --- | --- |
| `connection refused` to port 5432 / `could not connect to server` | PostgreSQL is not running — start it ([§14](#14-starting-again-after-restarting-the-laptop)). |
| `password authentication failed for user "lex"` / `database … does not exist` | Create the role and both databases ([§8 Step 1](#step-1--postgresql-choose-a-or-b)), or fix `LEX_DATABASE_URL` in `<ROOT>/.env`. With Docker: the init script only runs for a new volume — `docker compose down -v && docker compose up -d` recreates them (this deletes the database). |
| `ModuleNotFoundError: app` or `No module named app.cli` | Run the command from `<ROOT>/backend` with the venv active. |
| `LEX_MASTER_KEY is not set` | Run `python -m app.cli init-env` (from `<ROOT>/backend`). |
| Files show "Source unavailable" after changing `.env` | The master key changed; run `python -m app.cli reset` and restart the API. |
| Login page works but every call fails / CORS error in the browser console | The API is not running on :8000, or the page was opened from an origin not in `LEX_CORS_ORIGINS`. Use http://localhost:3000. |
| "Not signed in or session expired" after a reset | Sessions are wiped by `reset`; sign in again (and restart the API). |
| `EADDRINUSE` / address already in use on 3000 or 8000 | Another process uses the port: stop it, or `kill $(lsof -ti:8000)`. |
| `npm run build` fails with a Node version error | Use Node 18.18+ (22 recommended). |
| Editor status stays "Offline" | The API is not reachable or you used *Test tools → Go offline*; use *Reconnect*. |
| E2E: `ECONNREFUSED` | Start both servers first. Playwright: `python -m playwright install chromium`. |
| `pytest` hangs or fails on port 8765 | Another process uses 8765 — set `LEX_TEST_PORT=8766`. |
| Windows (native) | Not tested; use WSL2 and follow the Linux commands. |

## 22. Security considerations

(Full detail in [`docs/SECURITY.md`](docs/SECURITY.md).)

* Argon2id password hashes; JWTs carry only user id, session id and expiry and are checked against a server-side session row on every request; logout revokes the session.
* One authorisation function (`permissions.matter_access`) joins firm and case membership on every request and on **every collaborative edit** (inside the transaction that stores it); nothing is cached in tokens.
* Unauthorised and non-existent resources both return **404**; search returns nothing for cases the user cannot access; `/api` responses use `Cache-Control: no-store`.
* Uploaded files: PDF/DOCX only, signature and size checks, AES-256-GCM per-file keys wrapped by `LEX_MASTER_KEY`; DOCX previews are escaped HTML in a sandboxed iframe with a restrictive CSP.
* Saved versions are immutable (database triggers); merges are atomic and bound to the exact approved versions.
* Audit log records who/what/which case/version, never document text, passwords, tokens or keys. Search terms are redacted from the access log (`?q=<redacted>`).
* Removing access cannot recall a file already downloaded or text already on someone's screen.
* The demo accounts and `Test tools` / `LEX_CRASH_POINT` fault-injection controls exist only for local demonstration — remove them for any real deployment.

## 23. Known limitations

* **Single API worker.** Live documents are held in one process; scaling out would need shared pub/sub (e.g. Redis) and sticky sessions.
* **Offline edits live in the open tab's memory.** Closing or reloading the tab while offline loses them (no IndexedDB persistence). The UI always says they are not saved.
* **Encryption at rest covers uploaded files and their extracted text.** Draft text (revisions, live Yjs state) sits in PostgreSQL without application-level encryption — use disk/database encryption in production. The master key comes from `.env`; a KMS and key rotation are not implemented.
* DOCX: text, headings (incl. Title), bold/italic/underline, bullet and numbered lists (with levels) and simple tables are preserved. Images, footnotes, comments, tracked changes, headers/footers, fonts and page layout are not. Numbering continues across separate numbered lists on export.
* PDF: viewed and cited, not edited; text extraction needs a text layer (no OCR).
* AI: only the deterministic demo provider is implemented; `app/ai/providers.py` is the seam for a real API. Replies in flight are lost on restart (requests are marked failed).
* Conflict detection for offline edits compares paragraph text; formatting-only conflicts are merged by Yjs without a conflict record.
* No email delivery: invitation links are shown once to the partner to send manually.
* No rate limiting, account lockout or CSRF protection (tokens are sent in headers, not cookies); no malware scanning of uploads.
* The review table uses rule-based extraction (dates, INR amounts, notice periods), not machine learning.
* **Not verified in this submission's test run:** Docker (`docker compose`) — PostgreSQL 16 was installed natively for testing; macOS; native Windows; Python 3.11/3.13 with these exact pins; multiple browsers other than Chromium.

## 24. AI tools and third-party libraries used

* **AI assistance:** Claude (Anthropic) was used to help write code, tests and documentation. The behaviours claimed here are covered by the automated tests listed in `docs/TEST_REPORT.md`; the author remains responsible for understanding and explaining them.
* **Backend libraries:** FastAPI, Starlette, uvicorn, SQLAlchemy, Alembic, psycopg, Pydantic, PyJWT, argon2-cffi, cryptography, python-docx, pypdf, pycrdt, python-multipart, anyio, websockets; tests: pytest, httpx; browser test: Playwright.
* **Frontend libraries:** Next.js, React, Tailwind CSS, Tiptap (starter-kit, collaboration, collaboration-cursor, table, underline), ProseMirror, Yjs, y-protocols, y-prosemirror; tests: Vitest.
* **Runtime AI model:** none. See the next section.

## 25. Demo mode and simulated behaviour disclosure

* **AI replies are simulated.** The "AI" is a deterministic demo provider (`backend/app/ai/providers.py`) that returns the prepared rewrite texts and the eight scenario behaviours (normal, delayed, duplicate, cancelled, retried, failed, access-removed, context-removed) defined in `sample_data/ai_cases.json`. Nothing leaves your computer; no key or model is needed. The AI tab labels the provider as the demo provider.
* **What is real:** request records and states, progress, permission checks, input-version/selection/context checks, duplicate and late-reply handling, cancel/retry, accept/reject/undo creating normal revisions on the selected branch, case instructions, and the per-case allowed-services policy. The *scenario selector* only changes the **timing/shape** of the prepared reply; accept/stale/blocked outcomes are computed by the generic checks, not hard-coded per scenario.
* **Review table values** come from rule-based text extraction, not from an AI model.
* **Test tools in the editor** (Go offline, Lose next "Saved" reply, Re-send pending, Deliver held reply) are demonstration controls that simulate network problems for the assignment's scenarios.
* **`LEX_CRASH_POINT`** is a fault-injection switch used to demonstrate an interrupted merge; it is never set in normal use.
* **Local demo accounts** with published passwords exist only for this prototype.

## 26. Design choices and assumptions

* **Next.js + TypeScript / FastAPI + PostgreSQL** (the preferred stack). One SQL database holds everything; transactions give atomic merges, foreign keys and unique constraints give idempotency. An alternative (MongoDB) was not needed because the data is strongly relational and merges need multi-record atomicity.
* **Collaboration = Yjs CRDT hosted inside the API process** (pycrdt on the server, Yjs + y-prosemirror in the browser) so the same code that authorises REST calls authorises *every* incoming edit inside the transaction that stores it, and member removal closes live sockets at once. Alternative considered: a separate Node `y-websocket` server calling back to the API — rejected because permission checks would live in two places. Trade-off: one API worker.
* **Paragraph identity:** every paragraph/heading/table carries a persistent `blockId`. Diff, merge, comments, citations and AI selections are keyed by it, so moved clauses keep their comments and a deleted paragraph is detected rather than re-attached to other text. Alternative considered: character-offset anchors — fragile under concurrent edits.
* **Revisions are full snapshots** (JSON blocks + SHA-256) — a legal draft is small, snapshots make "what exactly did Maya approve" verifiable by hash and immutability a simple trigger. Deltas would save space but make every read depend on replaying a chain.
* **Approval = (source head, target head, merge base, merged-text hash).** Any change to a branch or to a conflict decision invalidates it (kept in history); merge recomputes the result from the immutable revisions and refuses unless the hash matches.
* **AI gate:** replies are matched by request + attempt number + provider reply id (never by text) and re-checked against the current permission, case instructions and live paragraph.

Assumptions:

* `main` is protected: it changes only through an approved merge (partners can toggle protection). Live co-editing happens on working branches (`team-draft` is seeded).
* An invited reviewer is a guest firm member with access to one case and cannot be promoted to editor/partner of a case.
* Any member with `merge` permission may execute a merge, but only while a partner approval for the exact current versions exists and that partner still has partner access.
* The review table uses the agreement and the commercial terms by default (as in the worked example); other files can be ticked in.
* "Two people edit offline": Yjs merges both edits character-wise (neither is dropped); when the same paragraph was changed differently on both sides, the reconnecting tab records both intended texts as a conflict for a person to choose or combine.
* Comments made on a branch stay on that branch; on merge, open comments are copied to the target.
