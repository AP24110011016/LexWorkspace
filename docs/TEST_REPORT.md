# Test report

Last run: 19 December 2026 (final verification pass), Ubuntu 24.04, **Python 3.12.3**, Node 22, PostgreSQL 16 (installed natively; **Docker was not available and was not tested**), Chromium (headless, via Playwright).
Everything below was executed; nothing is reported from code reading alone.

| Suite | Command | Result |
| --- | --- | --- |
| Backend (pytest, real PostgreSQL) | `cd backend && pytest -q` | **50 passed** (≈127 s) |
| **Clean extract of the final ZIP** (new venv from `requirements.txt`, recreated databases, `init-env`, `reset`, `npm ci`) | see README §8 | **50 passed**; `npm ci`, typecheck, 4 unit tests, build, Yjs interop (exit 0) and **17/17** browser checks all passed |
| Frontend type check | `npm run typecheck` | passed |
| Frontend unit tests (Vitest) | `npm test` | **4 passed** (re-run in the final pass) |
| Frontend production build | `npm run build` | passed (fresh copy after `npm ci` too) |
| Browser end-to-end (Playwright, 5 real Chrome sessions) | `python scripts/e2e_browser.py` | **17/17 checks passed** |
| Yjs interop (browser Yjs + y-prosemirror + Tiptap schema ⇄ server pycrdt) | `node frontend/scripts/yjs-interop.mjs` | exit 0; decode OK both directions (bold/italic/Hindi/lists) (re-run in the final pass) |

## Backend tests and what they prove

### Task 01 — `tests/test_workspace.py`
| Test | Checks |
| --- | --- |
| `test_login_logout_and_bad_password` | wrong password 401; logout revokes the session server-side; garbage token 401 |
| `test_case_lists_match_assignment` | each of the five users sees exactly the cases in `seed_data.json` |
| `test_allowed_reads` | Maya previews/downloads the Aravali brief; Leena previews the Malabar agreement |
| `test_blocked_reads_by_id_preview_and_search` | Nisha/Kabir → Aravali brief; Maya/Arjun/Nisha/Kabir → Malabar; Leena → every Sahyadri document: 404 by **document id, preview link, download link, paragraphs** and empty **search** (incl. private reference numbers) |
| `test_role_limits_enforced_on_server` | reviewer cannot branch/commit; editor cannot invite/remove; reviewer can comment; protected `main` refuses direct commits |
| `test_invitation_single_use_and_expiry` | accept once (second 410), expired 410, revoked 404, unknown 404; new user lands only in that case |
| `test_upload_validation_encryption_and_versions` | rejects .exe, fake PDF, oversized, reviewer upload; blob on disk has no plaintext; tampered blob → 410 "Source unavailable"; replacement keeps v1 as `older` |
| `test_folders_nested_move_rename` | nested folders, cycle prevention, rename/move, non-empty delete refused, no cross-case moves |
| `test_search_is_case_scoped` | case search only returns that case |
| `test_removed_member_loses_access_immediately` | same still-valid token gets 404 right after removal; search empty |
| `test_readd_existing_user_by_invitation_and_role_rules` | re-adding Nisha by invitation needs her own login (none → 401, other user → 403); reviewer cannot be made editor; partner cannot demote self; role change applies at once |
| `test_firm_partner_creates_client_and_case` | only firm partners add clients/cases; new case invisible to other firm members; no cross-firm creation |

### Task 02 — `tests/test_editor_evidence.py`
| Test | Checks |
| --- | --- |
| `test_bilingual_note_import_edit_export_reopen` | import 03 → edit → save → export DOCX → reopen: exact Hindi line, Title/Heading 2, bullet and numbered list styles, bold + italic, small edit; re-import equals the revision; original file hash unchanged |
| `test_review_table_matches_worked_example` | 15 June (clause 1, stated) vs 1 July (proposed); INR 3M vs 5M; notice **Unknown, never 0**; link opens the exact v1 sentence |
| `test_correction_is_labelled_and_needs_partner_approval` | reviewer cannot correct; Arjun's correction labelled "not approved" with original values still shown; editor cannot approve; Maya approves |
| `test_source_replacement_keeps_old_links_and_flags_review` | after uploading 07: old findings still point to v1 ("Older version"), new v2 values, notice now conflicting; citations stay on v1 and changed clauses "need another review"; removed blob → "Source unavailable" |

### Task 03 — `tests/test_collab.py` and `tests/test_recovery_process.py`
| Test | Checks |
| --- | --- |
| `test_two_users_see_each_others_edits_and_presence` | Arjun's edit reaches Nisha; presence; ack only after the DB has it |
| `test_branches_are_isolated` | live edits on one branch never appear on another |
| `test_lost_ack_retry_is_applied_once` | same update id twice → stored once (`duplicate`); same commit key twice → one revision |
| `test_reviewer_is_read_only` | Kabir's update refused (`nack read_only`), not stored |
| `test_outsider_cannot_join_room` | Leena and bad tokens cannot join |
| `test_access_removed_while_connected_blocks_updates` | open socket receives `revoked`, further reads 404 |
| `test_access_removed_while_offline_pending_edit_not_saved` | offline edit + removal + reconnect with old login → refused; nothing from Nisha stored |
| `test_offline_same_sentence_edits_keep_both` | both offline versions recorded as a conflict; all copies converge; resolution applied for everyone |
| `test_restart_after_lost_ack_keeps_edit_once_and_measures_latency` | real server: ack lost → **SIGKILL** → restart → retry is `duplicate`; text and revision appear once; latency median ≈ 6–7 ms (last run: median 7.1 ms, max 12.3 ms) |

### Task 04 — `tests/test_vcs_review.py`, `tests/test_engine_units.py`, process test
| Test | Checks |
| --- | --- |
| `test_revisions_are_immutable_in_the_database` | SQL UPDATE/DELETE on history rejected by triggers |
| `test_worked_example_restore_creates_new_version` | r1 (3M) → r2 (4M) → r3 restores r1 text; r1 and r2 unchanged; author/note/parent recorded; word diff |
| `test_branches_isolated_and_comment_anchors` | comment on deleted paragraph kept as "unresolved"; moved clause's citation still valid |
| `test_review_conflict_approval_invalidation_and_merge` | full connected check: Arjun→main merge; Nisha→main preview with base r1, date kept, notice added, **liability conflict** with Kabir's comment; editor/reviewer cannot approve; resolve + approve; repeated approve no-op; branch change → approval invalidated, merge refused, stale preview refused; fresh preview → approve → merge; repeated merge no-op; both approvals in history; comments carried; exact export; later merge uses the newer base and re-applies nothing |
| `test_changed_resolution_invalidates_approval` | combined wording changes with no branch change → approval invalid, merge refused (Q8) |
| `test_request_changes_flow_and_permissions` | Draft → In Review → Changes Requested → resubmitted; outsiders 404 |
| `test_discard_returns_live_text_to_last_saved_version` | discard needs edit rights; live text returns to the last saved version |
| `test_branches_of_other_documents_cannot_be_paired` | branches of different drafts cannot be paired for review |
| `test_merge_base_simple_newer_none_and_ambiguous` | LCA; newer base after a merge; "no shared starting version"; criss-cross → refused with explanation |
| `test_three_way_merge_worked_example`, `test_delete_vs_edit_is_a_conflict_and_moves_are_kept`, `test_diff_detects_moves_and_word_changes` | engine rules |
| `test_crash_during_merge_leaves_intact_state_then_merge_succeeds` | server killed inside the merge transaction (exit 17) → restart → still Approved, head unchanged, no extra revision, live text unchanged → merge succeeds with base r1 |

### Task 05 — `tests/test_ai.py`
| Test | Scenario |
| --- | --- |
| `test_normal_accept_is_a_normal_revision_then_undo` | NORMAL — nothing changes until Accept; Accept = `ai` revision on the branch; repeated accept no-op; Undo = new revision; Reject; feedback |
| `test_delayed_result_does_not_overwrite_newer_text` | DELAYED_RESULT — outcome `stale`, accept 409, newer text kept; regenerate from current text |
| `test_duplicate_result_applied_once` | DUPLICATE_RESULT — second reply logged as duplicate; one revision |
| `test_cancelled_reply_is_ignored` | CANCELLED — `ignored_after_cancel`, draft unchanged |
| `test_retry_old_reply_is_not_the_new_attempt` | RETRY_OLD_REPLY — attempt-1 reply `ignored_old_attempt`; attempts superseded/succeeded |
| `test_access_removed_blocks_reply_and_acceptance` | ACCESS_REMOVED — reply discarded unseen (`blocked`), acceptance 404 |
| `test_context_removed_is_visible_and_not_applied` | CONTEXT_REMOVED — `context_changed`, accept 409; regenerate without the deleted instruction; Aravali context never included |
| `test_failed_then_retry` | FAILED — clear error, draft safe, retry succeeds |
| `test_ai_permissions_and_provider_policy` | reviewer 403, protected branch 403, outsider 404, missing selection 409, provider not allowed for the case 403 |

## Browser end-to-end (`scripts/e2e_browser.py`, last run 17/17)
Leena denied the Sahyadri draft and sees only Malabar · presence of both editors · Arjun's typing appears
on Nisha's screen (160–354 ms across runs, 262 ms in the last run, incl. 120 ms batching) · "Saved" only after ack · offline edits kept in
the tab · both offline versions kept as a conflict · copies converge after the decision · removed
user's pending edit not saved (banner shown, server has none of it) · review table statuses · header
shows unsaved changes · save version · AI proposal accepted only on click → revision · review
requested from the editor · Maya preview → approve → merge updates protected main · Kabir comments.
Screenshots are written to `scripts/e2e-shots/`.

## Added in the final verification pass
| Test / check | Checks |
| --- | --- |
| `test_engine_units.py::test_access_log_redacts_search_terms` | search terms (`?q=`) are replaced by `<redacted>` in the access log; also confirmed in a live uvicorn log |
| Manual sweep (Playwright, desktop 1400 px and mobile 390 px) | no page-level horizontal overflow, no console errors, no HTTP errors on login, home, case (all six tabs), draft, compare; previews of 01, 02, 03 open |

## Not covered by automated tests
* Visual layout on small screens beyond the overflow sweep above (not tested on real phones).
* Docker Compose, macOS, native Windows and browsers other than Chromium were not tested.
* Multi-worker deployments (not supported, see README limitations).
* Closing a tab while offline (edits are lost by design; no IndexedDB persistence).
