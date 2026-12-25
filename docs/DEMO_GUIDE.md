# Demo guide (click-by-click)

Start from a clean state: `cd backend && python -m app.cli reset`, **restart the API**, open
http://localhost:3000. Use one browser window per user (or separate profiles); each tab has its own login.

## 1. Repository and permissions
1. **Maya** → *Aravali Research* → Documents → `08_aravali_restricted_dispute.pdf` → Preview. (allowed)
2. **Leena** → only *Malabar Trading* is listed → open `09_malabar_supplier_agreement.docx` → Preview. (allowed)
3. **Nisha**: the case list has no Aravali. Paste Maya's Aravali URL (`/matters/<id>` or
   `/sources/<version-id>`) → "does not exist or you do not have access". Search "ARAVALI" → nothing.
4. **Leena**: open the Sahyadri draft URL → denied; search "Sahyadri" → nothing.
   (Automated: `tests/test_workspace.py::test_blocked_reads_by_id_preview_and_search` checks ID,
   preview, download, paragraphs and search for every pair in the assignment.)

## 2. Shared editing (Arjun + Nisha, Maya optional)
1. Arjun and Nisha open *Sahyadri acquisition agreement (working draft)*, branch **team-draft**.
   The status bar shows **● Live**, both names, and "✓ All changes saved" after each server ack.
2. Type in one window → appears in the other with a coloured cursor. Maya can edit another clause.
3. **Offline conflict:** in both windows *Test tools ▾ → Go offline*. Change the same sentence
   differently (e.g. "15 June 2027" → "1 July 2027" / "15 July 2027"). Status: "Offline — change(s)
   kept in this tab". Reconnect Arjun, then Nisha → Nisha gets "Two offline edits changed the same
   paragraph"; the **Conflicts** tab shows the starting text and both versions → *Use this version* or
   write combined wording.
4. **Lost "Saved" reply:** *Test tools → Lose next "Saved" reply*, type → the change stays "Saving…"
   (server saved it, the reply was dropped). *Re-send pending* → server answers "duplicate"; stored
   once. Restart the API: the text is still there (it was committed before the ack).
5. **Access removed while offline:** Nisha *Go offline*, types a sentence. Maya → case → Team →
   Remove Nisha. Nisha *Reconnect* → red banner "Access removed … NOT saved"; the server has none of
   her text; her editor is read-only.

## 3. Branches, comments, sources
Step 2.5 removed Nisha. Run `python -m app.cli reset` and restart the API before this section, so all
five starting users have their access again.

1. Editor → **History** → r1 → *Branch from here* → `arjun-terms`. Change the effective date to
   1 July 2027 and the liability cap to INR 4,000,000 → *Save version* with a note.
2. As Nisha, branch `nisha-notice` from r1: cap INR 5,000,000, add
   "4. Notice period / 30 days", *Move clause ↑* the confidentiality clause, delete the last
   "Prepared for review…" paragraph after **Kabir** commented on it. Save version.
3. **Kabir** → Comments: comment on the liability passage; the comment on the deleted paragraph shows
   "location unresolved"; moved paragraphs show "Moved with its paragraph".
4. **Source** tab: click a paragraph → its source passage (file, version, ¶) and whether it still matches.

## 4. Review, approval, merge
1. Arjun → *Request review…* → target `main`. Maya → review page → *Prepare merge preview* →
   *Approve as partner* → *Merge approved version*.
2. Nisha → request review `nisha-notice` → `main`. Maya → *Prepare merge preview*: base r1; date taken
   from main (Arjun), notice clause from Nisha, **liability cap = CONFLICT** (4M vs 5M) with Kabir's
   open comment. *Resolve* → choose/write wording + reason → *Approve*.
3. Nisha changes her branch and saves a version → the review drops back to *In Review*; the approval
   shows "no longer valid: source branch changed after approval"; *Merge* is refused.
4. *Generate new preview* → resolve → approve → merge. The approvals list keeps both approvals.
   *Export approved rN (.docx)* downloads the exact merged revision.
5. Change Nisha's branch again and open a new review: the preview's "starting version" is now the
   revision merged before — old changes are not re-applied.
6. **Interrupted merge:** start the API with `LEX_CRASH_POINT=merge_before_commit`, click *Merge* →
   the process exits inside the transaction. Restart normally → review still *Approved*, `main`
   unchanged, no partial merge → *Merge* succeeds. (Automated in `tests/test_recovery_process.py`.)

## 5. AI suggestions (editor → AI tab; select text inside one paragraph)
Use a working branch such as `team-draft` (AI is disabled on the protected `main`). Reset first if
Nisha was removed earlier; the ACCESS_REMOVED row removes her again.

The scenario selector only changes reply *timing*; all outcomes come from the generic checks.

| Scenario | Steps | Expected |
| --- | --- | --- |
| NORMAL | Ask AI → wait → Accept (or Reject) → Undo | Proposal shown as a diff; Accept creates an `ai` revision; Undo creates another |
| DELAYED_RESULT | Ask AI; while "Running", edit that sentence and *Save version*; click *Deliver held reply now* | Outcome **stale**, Accept refused; *Regenerate from current text* makes a fresh proposal |
| DUPLICATE_RESULT | Ask AI; Accept twice | "1 duplicate ignored"; one revision only |
| CANCELLED | Ask AI → Cancel → Deliver held reply | Reply logged as `ignored_after_cancel`; draft unchanged |
| RETRY_OLD_REPLY | Ask AI → Retry (attempt 2 completes) → Deliver held reply | Attempt-1 reply logged `ignored_old_attempt`; proposal stays attempt 2 |
| ACCESS_REMOVED | As Nisha: Ask AI; Maya removes Nisha; Deliver held reply (as Maya/Arjun via the same request) | Status Failed, outcome **blocked**, reply text discarded; Nisha cannot accept |
| CONTEXT_REMOVED | Ask AI; case → AI context → delete/correct an instruction; Deliver held reply | Outcome **context changed** shown; Accept refused until regenerated |
| FAILED | Ask AI | "Failed (HTTP 503)"; Retry succeeds; draft untouched |

## 6. Review table and source replacement
1. Case → **Review table**: effective date and liability cap "Different values — needs review" with
   sentence links into v1 of each source; notice period "Unknown — not stated (not 0)".
2. Enter a correction INR 4,000,000 (Arjun) → labelled "Lawyer correction — not approved"; Maya approves it.
3. Documents → `01_acquisition_agreement_v1.docx` → *Upload replacement version…* →
   `sample_data/sources/07_acquisition_agreement_v2.docx`. The table now shows v2 values; v1 values
   remain under "Values from older source versions" and still open the v1 sentence. In the draft's
   **Source** tab, citations are labelled "Older version" and changed clauses "needs another review".
