"use client";
import Link from "next/link";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useRef, useState } from "react";
import { ApiError, api, downloadFile, getSessionUser, uuid } from "@/lib/api";
import { Shell, useAccessChanged } from "@/components/Shell";
import { CollabEditor, type SelectionInfo } from "@/components/editor/CollabEditor";
import { CommentsPanel, ConflictsPanel, HistoryPanel, SourcePanel, type CommentT, type ConflictT, type RefsT } from "@/components/editor/Panels";
import { AIPanel } from "@/components/editor/AIPanel";
import { Badge, ErrorBox, Loading, Modal, ROLE_LABEL, cx, useAction, useToast } from "@/components/ui";

type BranchInfo = { id: string; name: string; protected: boolean; dirty: boolean; role: string; can_edit: boolean; capabilities: string[];
  head: { id: string; seq: number; label: string; message: string }; document: { id: string; name: string; matter_id: string } };
type BranchLite = { id: string; name: string; protected: boolean; head: { label: string } };
type Member = { user_id: string; name: string; role: string };

function colorFor(id: string) {
  const colors = ["#2563eb", "#db2777", "#16a34a", "#ea580c", "#7c3aed", "#0891b2"];
  let h = 0;
  for (const ch of id) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return colors[h % colors.length];
}

const PANELS = ["Comments", "Source", "History", "AI", "Conflicts"] as const;

function DraftPage() {
  const { docId } = useParams<{ docId: string }>();
  const params = useSearchParams();
  const router = useRouter();
  const toast = useToast();
  const { busy, run } = useAction();
  const [branches, setBranches] = useState<BranchLite[] | null>(null);
  const [branchId, setBranchId] = useState<string | null>(params.get("branch"));
  const [info, setInfo] = useState<BranchInfo | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [accessLost, setAccessLost] = useState(false);
  const [panel, setPanel] = useState<(typeof PANELS)[number]>("Comments");
  const [selection, setSelection] = useState<SelectionInfo>(null);
  const [focus, setFocus] = useState<string | null>(null);
  const [comments, setComments] = useState<CommentT[] | null>(null);
  const [refs, setRefs] = useState<RefsT | null>(null);
  const [conflicts, setConflicts] = useState<ConflictT[] | null>(null);
  const [commitOpen, setCommitOpen] = useState(false);
  const [message, setMessage] = useState("");
  const [reviewOpen, setReviewOpen] = useState(false);
  const commitKey = useRef(uuid());

  const loadBranches = useCallback(async () => {
    try {
      const bs = await api<BranchLite[]>(`/api/documents/${docId}/branches`);
      setBranches(bs);
      setBranchId((cur) => cur && bs.some((b) => b.id === cur) ? cur : (bs.find((b) => b.name === "team-draft") || bs.find((b) => !b.protected) || bs[0]).id);
    } catch (e) {
      setError(e instanceof ApiError && e.status === 404 ? "This document does not exist or you do not have access to it." : String(e));
    }
  }, [docId]);
  useEffect(() => { loadBranches(); }, [loadBranches]);

  const loadInfo = useCallback(async () => {
    if (!branchId) return;
    try { setInfo(await api<BranchInfo>(`/api/branches/${branchId}`)); setAccessLost(false); }
    catch (e) {
      if (e instanceof ApiError && e.status === 404) {
        // Access removed while this tab is open: keep the editor (and any unsent text) visible,
        // read-only, instead of throwing the user's view away. The server rejects all writes.
        setInfo((cur) => { if (cur) setAccessLost(true); else setError("This document does not exist or you do not have access to it."); return cur; });
      } else setError(String(e));
    }
  }, [branchId]);
  const loadComments = useCallback(async () => { if (branchId) setComments(await api<CommentT[]>(`/api/branches/${branchId}/comments`)); }, [branchId]);
  const loadRefs = useCallback(async () => { if (branchId) setRefs(await api<RefsT>(`/api/branches/${branchId}/references`)); }, [branchId]);
  const loadConflicts = useCallback(async () => { if (branchId) setConflicts(await api<ConflictT[]>(`/api/branches/${branchId}/conflicts`)); }, [branchId]);
  useEffect(() => {
    if (!branchId) return;
    router.replace(`/drafts/${docId}?branch=${branchId}`);
    setInfo(null); setComments(null); setRefs(null); setConflicts(null);
    loadInfo(); loadComments().catch(() => {}); loadRefs().catch(() => {}); loadConflicts().catch(() => {});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [branchId]);
  useAccessChanged(loadInfo);

  // refresh "unsaved changes" + anchors a moment after edits settle
  const refreshTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const scheduleRefresh = useCallback(() => {
    if (refreshTimer.current) clearTimeout(refreshTimer.current);
    refreshTimer.current = setTimeout(() => { loadInfo(); loadComments().catch(() => {}); if (panel === "Source") loadRefs().catch(() => {}); }, 1500);
  }, [loadInfo, loadComments, loadRefs, panel]);

  if (error) return <Shell><ErrorBox error={error} /><Link className="btn btn-secondary mt-3" href="/">Back to cases</Link></Shell>;
  if (!branches || !branchId) return <Shell><Loading /></Shell>;
  const can = (c: string) => info?.capabilities.includes(c) ?? false;
  const openComments = (comments || []).filter((c) => c.status === "open" && c.anchor.state !== "unresolved").map((c) => c.block_id);
  const openConflicts = (conflicts || []).filter((c) => c.status === "open").length;

  const commit = async () => {
    const r = await run("commit", () => api<{ created: boolean; revision: { label: string } }>(`/api/branches/${branchId}/commit`, { method: "POST", json: { message, idempotency_key: commitKey.current } }));
    if (r) {
      toast.ok(r.created ? `Saved version ${r.revision.label}` : "No changes since the last saved version");
      commitKey.current = uuid(); setCommitOpen(false); setMessage(""); loadInfo(); loadBranches();
    }
  };

  return (
    <Shell crumbs={info ? [{ label: "Case", href: `/matters/${info.document.matter_id}` }, { label: info.document.name }] : []}>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <div className="flex items-center gap-1 text-sm">
          <span className="text-ink-500">Branch</span>
          <select className="input w-56 py-1" value={branchId} onChange={(e) => setBranchId(e.target.value)}>
            {branches.map((b) => <option key={b.id} value={b.id}>{b.name}{b.protected ? " 🔒" : ""} · {b.head.label}</option>)}
          </select>
        </div>
        {info && <>
          <Badge tone="purple">{ROLE_LABEL[info.role]}</Badge>
          <Badge tone="gray">Last saved version {info.head.label}</Badge>
          {info.protected ? <Badge tone="purple" title="Changes only through an approved merge">Protected — read-only</Badge> : info.dirty ? <Badge tone="amber">Unsaved changes since {info.head.label}</Badge> : <Badge tone="green">No changes since {info.head.label}</Badge>}
          {openConflicts > 0 && <button onClick={() => setPanel("Conflicts")}><Badge tone="red">{openConflicts} editing conflict(s)</Badge></button>}
        </>}
        <div className="ml-auto flex flex-wrap gap-2">
          {info && can("commit") && !info.protected && <button className="btn btn-primary btn-sm" onClick={() => { setMessage(""); setCommitOpen(true); }}>Save version</button>}
          {info && can("edit") && !info.protected && info.dirty && <button className="btn btn-secondary btn-sm" disabled={!!busy}
            onClick={() => run("discard", () => api(`/api/branches/${branchId}/discard`, { method: "POST", json: { confirm: true } }), "Unsaved changes discarded").then(loadInfo)}>Discard unsaved</button>}
          {info && can("request_review") && <button className="btn btn-secondary btn-sm" onClick={() => setReviewOpen(true)}>Request review…</button>}
          {info && <button className="btn btn-secondary btn-sm" onClick={() => run("dl", () => downloadFile(`/api/revisions/${info.head.id}/export.docx`, `${info.document.name} ${info.head.label}.docx`))}>Export {info.head.label} (.docx)</button>}
          {info && can("protect_branch") && <button className="btn btn-ghost btn-sm" onClick={() => run("p", () => api(`/api/branches/${branchId}`, { method: "PATCH", json: { protected: !info.protected } }), info.protected ? "Branch unprotected" : "Branch protected").then(() => { loadInfo(); loadBranches(); })}>{info.protected ? "Unprotect" : "Protect"}</button>}
        </div>
      </div>

      {accessLost && (
        <div className="mb-3 rounded-md border border-red-300 bg-red-50 px-4 py-2 text-sm text-red-800">
          <b>Your access to this case was removed.</b> The server now refuses reads and changes from this tab. Anything you had not yet
          saved stays visible here only and was <b>not saved</b>. (Files you downloaded earlier cannot be recalled.)
        </div>
      )}
      <div className="grid gap-3 lg:h-[calc(100vh-150px)] lg:grid-cols-[1fr_400px]">
        <div className="card flex min-h-0 flex-col overflow-hidden">
          <CollabEditor key={branchId} branchId={branchId} color={colorFor(getSessionUser()?.id || "")}
            onSelection={setSelection} highlightBlocks={openComments} focusBlock={focus}
            events={{
              onConflict: () => { loadConflicts(); toast.info("Two offline edits changed the same paragraph — both are kept in Conflicts."); },
              onHead: () => { loadInfo(); loadBranches(); },
              onComments: () => loadComments().catch(() => {}),
              onReload: (r) => { toast.info(r); loadInfo(); },
              onRemoteUpdate: scheduleRefresh,
              onSaved: scheduleRefresh,
            }} />
        </div>
        <div className="card flex min-h-0 flex-col">
          <div className="flex overflow-x-auto border-b border-ink-200">
            {PANELS.map((p) => <button key={p} className={cx("tab flex-1 text-xs", panel === p && "tab-active")} onClick={() => { setPanel(p); if (p === "Source") loadRefs(); if (p === "Conflicts") loadConflicts(); if (p === "Comments") loadComments(); }}>
              {p}{p === "Comments" && comments ? ` (${comments.filter((c) => c.status === "open").length})` : ""}{p === "Conflicts" && openConflicts ? ` (${openConflicts})` : ""}</button>)}
          </div>
          <div className="min-h-0 flex-1 overflow-y-auto p-3">
            {!info ? <Loading /> : <>
              {panel === "Comments" && <CommentsPanel branchId={branchId} selection={selection} canComment={can("comment")} comments={comments} reload={() => loadComments()} onFocus={(b) => setFocus(b + ":" + Date.now())} />}
              {panel === "Source" && <SourcePanel refs={refs} selection={selection} onFocus={(b) => setFocus(b + ":" + Date.now())} reload={() => loadRefs()} />}
              {panel === "History" && <HistoryPanel documentId={docId} branchId={branchId} branchProtected={info.protected} headId={info.head.id} dirty={info.dirty}
                canCommit={can("commit")} canBranch={can("create_branch")} onChanged={(nb) => { loadBranches(); loadInfo(); if (nb) setBranchId(nb); }} />}
              {panel === "AI" && <AIPanel branchId={branchId} selection={selection} canUse={can("ai_rewrite")} branchProtected={info.protected} onFocus={(b) => setFocus(b + ":" + Date.now())} />}
              {panel === "Conflicts" && <ConflictsPanel conflicts={conflicts} canEdit={info.can_edit} reload={() => loadConflicts()} onFocus={(b) => setFocus(b + ":" + Date.now())} />}
            </>}
          </div>
        </div>
      </div>

      <Modal open={commitOpen} title={`Save a version of “${info?.name}”`} onClose={() => setCommitOpen(false)}>
        <p className="mb-2 text-xs text-ink-500">Live edits are saved automatically. Saving a version freezes the current text as an immutable revision with your name and this note.</p>
        <textarea className="input h-20" autoFocus placeholder="Change note, e.g. Liability cap → INR 4,000,000 per client request" value={message} onChange={(e) => setMessage(e.target.value)} />
        <div className="mt-3 flex justify-end"><button className="btn btn-primary" disabled={!message.trim() || busy === "commit"} onClick={commit}>{busy === "commit" ? "Saving…" : "Save version"}</button></div>
      </Modal>
      {reviewOpen && info && <ReviewDialog docId={docId} info={info} branches={branches} onClose={() => setReviewOpen(false)} />}
    </Shell>
  );
}

function ReviewDialog({ docId, info, branches, onClose }: { docId: string; info: BranchInfo; branches: BranchLite[]; onClose: () => void }) {
  const router = useRouter();
  const { busy, run } = useAction();
  const [target, setTarget] = useState(branches.find((b) => b.id !== info.id && b.protected)?.id || branches.find((b) => b.id !== info.id)?.id || "");
  const [title, setTitle] = useState(`Merge ${info.name} (${info.head.label})`);
  const [desc, setDesc] = useState("");
  const [members, setMembers] = useState<Member[]>([]);
  const [reviewers, setReviewers] = useState<string[]>([]);
  useEffect(() => { api<Member[]>(`/api/matters/${info.document.matter_id}/members`).then((m) => { setMembers(m); setReviewers(m.filter((x) => x.role !== "editor").map((x) => x.user_id)); }).catch(() => {}); }, [info.document.matter_id]);
  const submit = async () => {
    const r = await run("rv", () => api<{ id: string }>(`/api/documents/${docId}/reviews`, { method: "POST", json: { source_branch_id: info.id, target_branch_id: target, title, description: desc, reviewer_ids: reviewers, submit: true } }), "Review requested");
    if (r) router.push(`/reviews/${r.id}`);
  };
  return (
    <Modal open title="Request review" onClose={onClose}>
      <div className="space-y-3 text-sm">
        {info.dirty && <div className="rounded border border-amber-200 bg-amber-50 p-2 text-xs">This branch has unsaved changes. The review covers saved versions only — save a version first if they should be included.</div>}
        <div>Merge <b>{info.name}</b> ({info.head.label}) into:</div>
        <select className="input" value={target} onChange={(e) => setTarget(e.target.value)}>
          {branches.filter((b) => b.id !== info.id).map((b) => <option key={b.id} value={b.id}>{b.name}{b.protected ? " 🔒" : ""}</option>)}
        </select>
        <div><label className="label">Title</label><input className="input" value={title} onChange={(e) => setTitle(e.target.value)} /></div>
        <div><label className="label">Description</label><textarea className="input h-16" value={desc} onChange={(e) => setDesc(e.target.value)} /></div>
        <div><label className="label">Reviewers</label>
          <div className="flex flex-wrap gap-2">{members.map((m) => <label key={m.user_id} className="flex items-center gap-1 text-xs">
            <input type="checkbox" checked={reviewers.includes(m.user_id)} onChange={(e) => setReviewers((x) => e.target.checked ? [...x, m.user_id] : x.filter((y) => y !== m.user_id))} />{m.name} ({ROLE_LABEL[m.role]})</label>)}</div></div>
        <div className="flex justify-end"><button className="btn btn-primary" disabled={!target || !title || !!busy} onClick={submit}>Submit for review</button></div>
      </div>
    </Modal>
  );
}

export default function Page() {
  return <Suspense><DraftPage /></Suspense>;
}
