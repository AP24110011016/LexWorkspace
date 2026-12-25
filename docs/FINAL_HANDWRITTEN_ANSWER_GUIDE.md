# Guide for the ten handwritten answers

**This is a study guide, not the answers.** The assignment wants 2–4 lines per question in *your own
words*, naming a function, data record or test from *your* implementation, and stating unfinished parts
honestly. Read the code and tests below, run the demo yourself, then write. Nothing here has been
written or submitted for you.

All paths are relative to the project root. Every function and test named below was checked to exist.
Run `cd backend && pytest -q` (50 tests) to see them pass yourself.

---

## Q1. The backend stops during a merge save. Which records are saved together, and how is a partial result avoided?

* **Asking:** what must be all-or-nothing in a merge, and the mechanism.
* **Code:** `backend/app/routers/reviews.py::merge` → inner function `persist_all`; `backend/app/services.py::reset_working_copy_tx`.
* **Test:** `tests/test_recovery_process.py::test_crash_during_merge_leaves_intact_state_then_merge_succeeds` (kills the server inside the merge transaction).
* **Concept:** a *database transaction* is a group of writes that PostgreSQL commits together or discards together. If the process dies before COMMIT, PostgreSQL rolls everything back.
* **Cover:** the list saved together — merge revision + its two parent links, the target branch head (compare-and-set), the merge record, approval/review status, copied comments, audit row, and the Yjs update for the target branch; one transaction; row locks + unique constraints make a repeat a no-op; after the crash the review is still Approved and `main` unchanged, and merging again works. (See `docs/ANSWER_NOTES.md` item 1 for the full list.)

## Q2. Nisha types offline, then loses access. Why can her old login not save that edit? Which backend check?

* **Asking:** why a still-valid token is not enough.
* **Code:** `backend/app/collab.py::_persist_client_update` calls `edit_permission` → `permissions.matter_access` for **every** update, in the transaction that would store it; connect check in `Hub.collab_endpoint` (close code 4403).
* **Test:** `tests/test_collab.py::test_access_removed_while_offline_pending_edit_not_saved`; browser check "Removed user's pending edit was not saved" in `scripts/e2e_browser.py`.
* **Concept:** the login token only says *who* you are (user id, session id, expiry). Permissions are looked up in the database each time, so removing the membership row takes effect at once.
* **Cover:** token carries no permissions; check happens per update, not only at connect; her text stays visible in her tab only, with a banner saying it was not saved; limit: already-downloaded files can't be recalled.

## Q3. A commented paragraph is moved, then deleted. What is kept, and how is the comment not attached to unrelated text?

* **Code:** comment rows store `block_id`, `quote`, `revision_id`; `backend/app/routers/drafts.py::anchor_status` returns moved / needs_review / unresolved.
* **Test:** `tests/test_vcs_review.py::test_branches_isolated_and_comment_anchors`; `test_engine_units.py::test_block_ids_and_marks_survive_yjs_round_trip`.
* **Concept:** every paragraph has a permanent id (`blockId`); comments point to the id, not to character positions, so moving text keeps the link.
* **Cover:** on move the comment follows the id ("moved"); on delete the comment is kept, with its quote, marked "location unresolved"; the app never searches for similar text elsewhere. Alternative you considered: offset-based anchors (break when text shifts).

## Q4. The later Sahyadri agreement and a lawyer's correction both show INR 4,000,000. How is the supplier of each value, and its approval, shown?

* **Code:** `findings` (file version, paragraph, clause, kind) vs `corrections` (created_by, reason, status, approved_by); `backend/app/routers/evidence.py::review_table`.
* **Tests:** `tests/test_editor_evidence.py::test_correction_is_labelled_and_needs_partner_approval`, `test_source_replacement_keeps_old_links_and_flags_review`.
* **Concept:** two different tables = two different meanings: *a value found in a document* vs *a human's opinion*.
* **Cover:** the document value shows file name + version + sentence link; the correction shows "Lawyer correction — not approved" with the author until a partner approves; originals always stay visible; a correction is never partner approval.

## Q5. Arjun and Nisha edit the same sentence offline. What happens on reconnect, and when is a user decision needed?

* **Code:** Yjs CRDT merge; `frontend/src/lib/conflicts.ts::detectConflicts`; server table `collab_conflicts`; endpoint `/api/conflicts/{id}/resolve`.
* **Tests:** `tests/test_collab.py::test_offline_same_sentence_edits_keep_both`; `frontend/src/lib/conflicts.test.ts`; browser checks "Both offline versions kept as a conflict" and "Both copies converge after the decision".
* **Concept:** a CRDT merges concurrent edits so all copies reach the same text without dropping either edit. But a merged sentence can read oddly.
* **Cover:** no edit is lost; if the same paragraph was changed differently on both sides, both intended texts are stored as a conflict; a person picks one or writes combined wording; unresolved formatting-only clashes are merged silently (a stated limitation).

## Q6. The backend saves an edit, but the reply is lost. After retry and restart, what proves it was saved once?

* **Code:** `collab_updates` has UNIQUE(branch_id, client_update_id) → reply `duplicate`; `revisions.idempotency_key` UNIQUE for "Save version"; commit happens **before** the "saved" ack.
* **Test:** `tests/test_recovery_process.py::test_restart_after_lost_ack_keeps_edit_once_and_measures_latency` (kills the real server, restarts, retries); `test_collab.py::test_lost_ack_retry_is_applied_once`.
* **Concept:** *idempotency* — doing the same request twice has the effect of once; here the client gives each edit an id and the database refuses a second row with the same id.
* **Cover:** unique constraint, ack only after commit, retry answered "duplicate", text and revision appear once after restart.

## Q7. The same two branches are merged again after more edits. How is the shared starting version found, and old changes not re-applied?

* **Code:** `backend/app/vcs.py::merge_base_of` walks `revision_parents` to the lowest common ancestor; a merge revision records both parents.
* **Tests:** `tests/test_engine_units.py::test_merge_base_simple_newer_none_and_ambiguous`; `tests/test_vcs_review.py::test_review_conflict_approval_invalidation_and_merge` (the second merge).
* **Concept:** versions form a graph; the merge base is the newest version both branches descend from. After a merge, the earlier merge revision becomes the newer common ancestor, so changes already merged are part of the base and are not seen as changes again.
* **Cover:** base recomputed from saved history each time; if no clear base (or two equally good ones) the app stops and explains; three-way compare base vs each branch.

## Q8. Maya approves a combined draft; its wording changes but neither branch does. How is the old approval blocked?

* **Code:** `approvals.merged_hash` vs `merge_previews.merged_hash`; `backend/app/routers/reviews.py::refresh_state` invalidates; `merge` recomputes the merged text from immutable revisions and compares hashes.
* **Test:** `tests/test_vcs_review.py::test_changed_resolution_invalidates_approval`.
* **Concept:** a *hash* is a fingerprint of text; any change in the text changes the fingerprint.
* **Cover:** approval is bound to source head + target head + base + merged-text hash; a changed conflict resolution changes the hash → approval marked invalid (kept in history), merge refused, new preview and approval required.

## Q9. An old AI reply arrives after cancel and retry with the selected text unchanged. How is it stopped from becoming the new reply?

* **Code:** `ai_requests.current_attempt_no` compared with the reply's attempt number in `backend/app/ai/service.py::deliver_reply` (outcome `ignored_old_attempt`); table `ai_reply_events` UNIQUE(request, attempt, reply id).
* **Test:** `tests/test_ai.py::test_retry_old_reply_is_not_the_new_attempt` (also `test_cancelled_reply_is_ignored`).
* **Concept:** replies are matched by *identity* (request + attempt number), not by comparing text, because identical text from an old attempt is still an old attempt.
* **Cover:** retry increments the attempt number; the old reply carries attempt 1 → ignored and logged; the draft is untouched. Mention the AI is simulated but the gate is real.

## Q10. Suggest one extra feature. Risk to permissions or saved work, and how would you test it?

This one is entirely yours. Pick something you can explain. Example (from the project notes): **keep offline edits in the browser's IndexedDB** so closing the tab doesn't lose them.

* **Risk:** unsent text of a user whose access was removed would linger on the device, and an old tab could try to send it later.
* **Test idea:** type offline → remove access → reload → reconnect: the server must still refuse, the text must not be stored, and the UI must tell the user and clear/quarantine it.
* Other ideas: email delivery of invitations (risk: link leakage; test single-use/expiry), per-paragraph locks, a real AI provider (risk: case text leaving the machine; test the allowed-services policy).
* Say it is **not implemented** (it is a suggestion).

---

## Writing tips

* 2–4 lines each; sketch a small diagram if it helps (e.g. revision graph for Q7, a box labelled "one transaction" for Q1).
* Name one function/table/test per answer, as above.
* State limits honestly (see README §23): single API worker, offline edits live only in tab memory, demo-only AI, draft text not encrypted at rest.
* Scan all ten, in order, into **one PDF**, and check the link opens without requesting access.
