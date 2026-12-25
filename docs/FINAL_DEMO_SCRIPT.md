# Final demo script (3–4 minutes)

This is a plan for **your own** screen recording. Nothing here has been recorded for you.
Target ≈ 3 min 45 s. Practise once; the timings are guides.

## Before you press record (2 minutes of setup, not filmed)

1. PostgreSQL running. In `<ROOT>/backend` (venv active): `python -m app.cli reset`, then `uvicorn app.main:app --port 8000`.
2. In `<ROOT>/frontend`: `npm start`.
3. Open **three browser windows side by side** (or three profiles): Arjun, Nisha, Maya. A fourth tab for Leena/Kabir can be opened when needed.
   Each tab keeps its own login, so you can use one browser.
4. Have these ready: `docs/FINAL_DEMO_SCRIPT.md` (this page) on a second monitor or on paper.
5. Zoom the browser to ~110% so text is readable in the video.

## Script

| Time | Screen | Say (in your own words) |
| --- | --- | --- |
| 0:00–0:20 | Login page | "LexWorkspace is a local workspace for law firms: private cases, shared editing, Git-style branches with partner approval, and AI suggestions. Stack: Next.js, FastAPI, PostgreSQL, Yjs." Mention the AI is **demo mode with prepared replies**. |
| 0:20–0:55 | **Maya** logs in → Aravali case → preview `08_aravali…pdf`. Switch to **Nisha**: case list has no Aravali. Paste the Aravali case URL → "does not exist or you do not have access". Search "Aravali" → nothing. **Leena**: only Malabar listed. | "Access is checked on the server for firm **and** case on every read, search, preview, download and live connection. Denied and non-existent both return 404 so nothing leaks." |
| 0:55–1:30 | **Arjun** and **Nisha** open *Sahyadri acquisition agreement (working draft)*, branch `team-draft`. Type in one window → it appears in the other with a cursor. Point at **Live**, presence chips and "✓ All changes saved". Open **Source** tab, click a paragraph; open case → **Review table**. | "Edits merge with a CRDT. *Saved* shows only after the database confirms. Every value in the review table links to the exact source sentence; the missing notice period is *Unknown*, not 0." |
| 1:30–2:10 | **The safe problem:** Nisha → *Test tools → Go offline*, type a sentence. Maya → case → Team → remove Nisha. Nisha → *Reconnect* → red banner "access removed … NOT saved". | "Her old login cannot save: the server re-checks membership for every update inside the transaction that would store it. Her text was never saved. Removing access can't recall a file already downloaded." |
| 2:10–2:50 | (Run `reset` first or use a fresh branch if Nisha was removed — or film this part before the problem.) Draft → **History** → *Branch from here*; save a version; **Kabir** comments on a passage. *Request review…* → open the review as **Maya** → *Prepare merge preview*; show a conflict if you made one → resolve → *Approve* → *Merge*. | "Versions are immutable snapshots. Maya's approval is tied to both branch heads, the merge base and a hash of the merged text; if anything changes, the approval is invalidated and a fresh preview is needed. The merge is one database transaction." |
| 2:50–3:25 | Draft → **AI** tab. Select a sentence → *Ask AI* → show diff → *Accept* (becomes a normal revision) → *Undo*. Optionally pick scenario DELAYED_RESULT, edit the sentence, *Deliver held reply now* → "stale", Accept refused. | "AI replies here are prepared demo replies. The permission, version and conflict checks are real: a late reply can't overwrite newer text." |
| 3:25–3:50 | Terminal showing test results (or README limitations). | "Tested with 50 backend tests, 17 browser checks and a Yjs interop check. Unfinished: single API worker, offline edits lost if the tab closes, draft text not encrypted at rest, simulated AI." |

## Tips

* The offline/removal step changes Nisha's access. If you want the merge scene afterwards, run `python -m app.cli reset` and restart the API between scenes (cut the video), or film the review/merge scene **first**.
* If something fails live, say so and show how the app protects the work — the assignment asks for one problem handled safely.
* Full click-by-click versions of every scenario: `docs/DEMO_GUIDE.md`.
