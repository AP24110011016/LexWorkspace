# Code map for the ten scenario questions

The handwritten answers must be your own words. This page only points to the functions, records and
tests that each question is about, so you can verify them yourself before writing.

1. **Backend stops during a merge save.** Records saved together: merge revision + its two
   `revision_parents`, `branches.head_revision_id` (compare-and-set), `merge_records`, `approvals.status`,
   `merge_previews.status`, `review_requests.status`, `review_events`, copied `comments`, `audit_logs`,
   and the target branch's Yjs update in `collab_updates`. Code: `routers/reviews.py::merge →
   persist_all`, `services.py::reset_working_copy_tx`, `collab.py::Hub.run_edit` (live doc updated only
   after commit). Test: `test_recovery_process.py::test_crash_during_merge_leaves_intact_state_then_merge_succeeds`.
2. **Nisha's offline edit after losing access.** Check: `collab.py::_persist_client_update →
   edit_permission → permissions.matter_access` (runs for every update, in the transaction that would
   store it), plus the connect check in `Hub.collab_endpoint` (close 4403). Tokens carry no permissions.
   Test: `test_collab.py::test_access_removed_while_offline_pending_edit_not_saved`.
3. **Commented paragraph moved, then deleted.** Comment row keeps `block_id`, `quote`, `revision_id`;
   `routers/drafts.py::anchor_status` → `moved` / `needs_review` / `unresolved`; never searches for
   similar text elsewhere. Test: `test_vcs_review.py::test_branches_isolated_and_comment_anchors`.
4. **Later agreement and a lawyer's correction both say INR 4,000,000.** `findings` rows (file version,
   paragraph, clause, kind) vs `corrections` rows (created_by, reason, status, approved_by);
   `routers/evidence.py::review_table`. Tests: `test_editor_evidence.py::test_correction_is_labelled_and_needs_partner_approval`,
   `test_source_replacement_keeps_old_links_and_flags_review`.
5. **Same sentence edited offline by two people.** Yjs merges both (no edit lost); the reconnecting tab
   runs `frontend/src/lib/conflicts.ts::detectConflicts` and the server stores a `collab_conflicts`
   row with both texts → user decision (`/api/conflicts/{id}/resolve`). Test:
   `test_collab.py::test_offline_same_sentence_edits_keep_both`, `conflicts.test.ts`.
6. **Saved edit, lost reply, retry, restart.** `collab_updates` UNIQUE(branch_id, client_update_id) →
   `ack: duplicate`; `revisions.idempotency_key` UNIQUE for "Save version". Test:
   `test_recovery_process.py::test_restart_after_lost_ack_keeps_edit_once_and_measures_latency`.
7. **Same branches merged again.** `vcs.py::merge_base_of` over `revision_parents`: the earlier merge
   revision has the source revision as second parent, so the new base is that revision. Test:
   `test_vcs_review.py::test_review_conflict_approval_invalidation_and_merge` (step 5),
   `test_engine_units.py::test_merge_base_simple_newer_none_and_ambiguous`.
8. **Combined wording changes, branches don't.** `approvals.merged_hash` vs
   `merge_previews.merged_hash`; `routers/reviews.py::refresh_state` invalidates; `merge` recomputes the
   hash from immutable revisions. Test: `test_vcs_review.py::test_changed_resolution_invalidates_approval`.
9. **Old AI reply after cancel and retry, same text.** `ai_requests.current_attempt_no` vs the reply's
   attempt number in `ai/service.py::deliver_reply` (`ignored_old_attempt`); `ai_reply_events`
   UNIQUE(request, attempt, reply id). Test: `test_ai.py::test_retry_old_reply_is_not_the_new_attempt`.
10. **Your extra feature.** Your own idea; for example, IndexedDB persistence of offline edits (risk:
    unsent text of a removed user lingers on the device; test: removal + reload + reconnect must still
    refuse and then clear it).
