"use client";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { api, downloadFile, fmtTime, uuid } from "@/lib/api";
import { Badge, Empty, Loading, Modal, cx, useAction } from "../ui";
import type { SelectionInfo } from "./CollabEditor";

type U = { id: string; name: string } | null;

// ================================================================== comments
export type CommentT = { id: string; block_id: string; quote: string; body: string; author: U; status: string; created_at: string;
  revision_id: string; origin_comment_id: string | null; resolved_by: U; anchor: { state: string; label: string };
  events: { action: string; body: string; user: U; at: string }[] };

const ANCHOR_TONE: Record<string, "green" | "blue" | "amber" | "red"> = { anchored: "green", moved: "blue", needs_review: "amber", unresolved: "red" };

export function CommentsPanel({ branchId, selection, canComment, comments, reload, onFocus }: {
  branchId: string; selection: SelectionInfo; canComment: boolean; comments: CommentT[] | null; reload: () => void; onFocus: (b: string) => void }) {
  const [body, setBody] = useState("");
  const [reply, setReply] = useState<Record<string, string>>({});
  const [show, setShow] = useState<"open" | "all">("open");
  const { busy, run } = useAction();
  const add = async () => {
    if (!selection) return;
    const r = await run("add", () => api(`/api/branches/${branchId}/comments`, { method: "POST", json: { block_id: selection.blockId, quote: selection.text, body } }), "Comment added");
    if (r) { setBody(""); reload(); }
  };
  const act = (id: string, action: string, text = "") => run(action, () => api(`/api/comments/${id}/${action}`, { method: "POST", json: { body: text } })).then(() => { setReply((x) => ({ ...x, [id]: "" })); reload(); });
  const list = (comments || []).filter((c) => show === "all" || c.status === "open");
  return (
    <div className="space-y-3">
      {canComment && (
        <div className="rounded-md border border-ink-200 p-2">
          {selection ? (
            <div className="mb-2 text-xs text-ink-600">Commenting on {selection.text ? <>“<i>{selection.text.slice(0, 120)}</i>”</> : "this paragraph"}</div>
          ) : <div className="mb-2 text-xs text-ink-500">Place the cursor in a paragraph (or select a passage) to comment on it.</div>}
          <textarea className="input h-16" placeholder="Write a comment…" value={body} onChange={(e) => setBody(e.target.value)} />
          <button className="btn btn-primary btn-sm mt-2" disabled={!selection || !body.trim() || !!busy} onClick={add}>Comment</button>
        </div>
      )}
      <div className="flex gap-2 text-xs"><button className={cx("btn btn-sm", show === "open" ? "btn-primary" : "btn-secondary")} onClick={() => setShow("open")}>Open</button>
        <button className={cx("btn btn-sm", show === "all" ? "btn-primary" : "btn-secondary")} onClick={() => setShow("all")}>All</button></div>
      {!comments ? <Loading /> : list.length === 0 ? <Empty title="No comments" /> : list.map((c) => (
        <div key={c.id} className={cx("rounded-md border p-2 text-sm", c.status === "resolved" ? "border-ink-100 bg-ink-50" : "border-amber-200 bg-amber-50/40")}>
          <div className="flex items-center gap-2 text-xs">
            <b>{c.author?.name}</b><span className="text-ink-400">{fmtTime(c.created_at)}</span>
            <Badge tone={ANCHOR_TONE[c.anchor.state]} title={c.anchor.label}>{c.anchor.state === "unresolved" ? "location unresolved" : c.anchor.state.replace("_", " ")}</Badge>
            {c.status === "resolved" && <Badge tone="green">resolved</Badge>}
            {c.origin_comment_id && <Badge tone="purple" title="Carried over by a merge">from merge</Badge>}
          </div>
          {c.quote && <div className="mt-1 border-l-2 border-amber-300 pl-2 text-xs italic text-ink-600">{c.quote}</div>}
          <div className="mt-1">{c.body}</div>
          <div className="mt-1 text-[11px] text-ink-500">{c.anchor.label}</div>
          {c.events.filter((e) => e.action === "reply").map((e, i) => <div key={i} className="mt-1 rounded bg-white p-1 text-xs"><b>{e.user?.name}:</b> {e.body}</div>)}
          <div className="mt-2 flex flex-wrap items-center gap-1">
            {c.anchor.state !== "unresolved" && <button className="btn btn-ghost btn-sm" onClick={() => onFocus(c.block_id)}>Show</button>}
            {canComment && (c.status === "open"
              ? <button className="btn btn-ghost btn-sm" onClick={() => act(c.id, "resolve")}>Resolve</button>
              : <button className="btn btn-ghost btn-sm" onClick={() => act(c.id, "reopen")}>Reopen</button>)}
            {canComment && <><input className="input flex-1 py-0.5 text-xs" placeholder="Reply…" value={reply[c.id] || ""} onChange={(e) => setReply((x) => ({ ...x, [c.id]: e.target.value }))} />
              <button className="btn btn-secondary btn-sm" disabled={!reply[c.id]} onClick={() => act(c.id, "reply", reply[c.id])}>Reply</button></>}
          </div>
        </div>
      ))}
    </div>
  );
}

// ================================================================== source & references
type Citation = { id: string; block_id: string; quote: string; file_version_id: string; paragraph_index: number;
  source: { state: string; label: string }; draft: { state: string; label: string }; later_version: { state: string; label: string; version_no?: number } | null;
  needs_review: boolean; source_document: { id: string; filename: string } | null };
export type RefsT = { citations: Citation[]; comments: CommentT[]; summary: Record<string, number> };

export function SourcePanel({ refs, selection, onFocus, reload }: { refs: RefsT | null; selection: SelectionInfo; onFocus: (b: string) => void; reload: () => void }) {
  if (!refs) return <Loading />;
  const current = selection ? refs.citations.find((c) => c.block_id === selection.blockId) : null;
  const tone = (s: string) => (s === "current" || s === "same" || s === "unchanged" ? "green" : s === "unavailable" || s === "unresolved" || s === "changed" ? "red" : "amber");
  return (
    <div className="space-y-3">
      <div className="rounded-md border border-brand-100 bg-brand-50/40 p-2 text-sm">
        <div className="label">Source of the paragraph at the cursor</div>
        {!selection ? <div className="text-xs text-ink-500">Click a paragraph in the draft.</div> : !current ? <div className="text-xs text-ink-500">This paragraph has no source link (written in the editor).</div> : (
          <div>
            <div className="text-xs"><b>{current.source_document?.filename}</b> · ¶{current.paragraph_index + 1} <Badge tone={tone(current.source.state)}>{current.source.label}</Badge></div>
            <div className="mt-1 border-l-2 border-brand-500 pl-2 text-sm italic">{current.quote}</div>
            <div className="mt-1 text-xs"><Badge tone={tone(current.draft.state)}>{current.draft.label}</Badge></div>
            {current.later_version && <div className="mt-1 text-xs"><Badge tone={tone(current.later_version.state)}>{current.later_version.label}</Badge></div>}
            {current.source.state !== "unavailable" ? <Link className="mt-1 inline-block text-xs text-brand-700 hover:underline" href={`/sources/${current.file_version_id}?p=${current.paragraph_index}`} target="_blank">Open source passage →</Link>
              : <div className="text-xs text-red-700">Source unavailable</div>}
          </div>
        )}
      </div>
      <div className="flex items-center justify-between">
        <div className="text-xs text-ink-600"><b>{refs.summary.citations_needing_review}</b> source links and <b>{refs.summary.comments_needing_review + refs.summary.comments_unresolved_location}</b> comments need another review</div>
        <button className="btn btn-ghost btn-sm" onClick={reload}>Re-check</button>
      </div>
      <div className="space-y-1">
        {refs.citations.map((c) => (
          <div key={c.id} className={cx("rounded border p-2 text-xs", c.needs_review ? "border-amber-200 bg-amber-50/50" : "border-ink-100")}>
            <div className="flex flex-wrap items-center gap-1">
              <Badge tone={c.needs_review ? "amber" : "green"}>{c.needs_review ? "needs review" : "valid"}</Badge>
              <Badge tone={tone(c.draft.state)}>{c.draft.label}</Badge>
              <Badge tone={tone(c.source.state)}>{c.source.label}</Badge>
              {c.later_version && <Badge tone={tone(c.later_version.state)}>{c.later_version.label}</Badge>}
            </div>
            <div className="mt-1 truncate text-ink-600" title={c.quote}>“{c.quote}”</div>
            <div className="mt-1 flex gap-2">
              {c.draft.state !== "unresolved" && <button className="text-brand-700 hover:underline" onClick={() => onFocus(c.block_id)}>Show in draft</button>}
              {c.source.state !== "unavailable" && <Link className="text-brand-700 hover:underline" href={`/sources/${c.file_version_id}?p=${c.paragraph_index}`} target="_blank">Source ¶{c.paragraph_index + 1}</Link>}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

// ================================================================== history
export type Rev = { id: string; seq: number; label: string; branch_name: string | null; author: U; message: string; kind: string;
  parents: string[]; created_at: string; head_of: string[]; content_hash: string; restored_from_id: string | null };

export function HistoryPanel({ documentId, branchId, branchProtected, headId, dirty, canCommit, canBranch, onChanged }: {
  documentId: string; branchId: string; branchProtected: boolean; headId: string; dirty: boolean; canCommit: boolean; canBranch: boolean; onChanged: (branchId?: string) => void }) {
  const [revs, setRevs] = useState<Rev[] | null>(null);
  const [view, setView] = useState<{ rev: Rev; html: string } | null>(null);
  const [newBranch, setNewBranch] = useState<Rev | null>(null);
  const [name, setName] = useState("");
  const [cmp, setCmp] = useState<string[]>([]);
  const { busy, run } = useAction();
  const load = useCallback(async () => setRevs(await api<Rev[]>(`/api/documents/${documentId}/revisions`)), [documentId]);
  useEffect(() => { load().catch(() => {}); }, [load, headId]);
  const bySeq = Object.fromEntries((revs || []).map((r) => [r.id, r.label]));
  const open = async (r: Rev) => {
    const full = await api<{ content: { blocks: { id: string; type: string; level?: number; list?: string; runs: { text: string; marks: string[] }[]; rows?: unknown }[] } }>(`/api/revisions/${r.id}`);
    const esc = (s: string) => s.replace(/[&<>]/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" })[ch]!);
    const html = full.content.blocks.map((b) => {
      const inner = b.runs.map((x) => { let s = esc(x.text); if (x.marks.includes("bold")) s = `<b>${s}</b>`; if (x.marks.includes("italic")) s = `<i>${s}</i>`; if (x.marks.includes("underline")) s = `<u>${s}</u>`; return s; }).join("");
      if (b.type === "heading") return `<h${b.level} class="font-bold mt-3">${inner}</h${b.level}>`;
      if (b.type === "list_item") return `<div class="pl-5">${b.list === "ordered" ? "1." : "•"} ${inner}</div>`;
      if (b.type === "table") return `<div class="text-xs text-ink-500">[table]</div>`;
      return `<p class="my-2">${inner}</p>`;
    }).join("");
    setView({ rev: r, html });
  };
  if (!revs) return <Loading />;
  return (
    <div className="space-y-2">
      <div className="text-xs text-ink-500">Saved versions never change. Restoring creates a new version after the current one. Select two to compare.</div>
      {cmp.length === 2 && <Link className="btn btn-primary btn-sm w-full" href={`/drafts/${documentId}/compare?from=${cmp[0]}&to=${cmp[1]}`}>Compare {bySeq[cmp[0]]} → {bySeq[cmp[1]]}</Link>}
      <Link className="btn btn-secondary btn-sm w-full" href={`/drafts/${documentId}/compare?from=${headId}&to=working:${branchId}`}>Compare last saved version → unsaved live text</Link>
      {revs.map((r) => (
        <div key={r.id} className={cx("rounded-md border p-2 text-xs", r.id === headId ? "border-brand-500 bg-brand-50/50" : "border-ink-100")}>
          <div className="flex items-center gap-2">
            <input type="checkbox" checked={cmp.includes(r.id)} onChange={(e) => setCmp((x) => (e.target.checked ? [...x, r.id].slice(-2) : x.filter((y) => y !== r.id)))} />
            <b className="font-mono">{r.label}</b>
            <Badge tone={r.kind === "merge" ? "purple" : r.kind === "ai" ? "blue" : r.kind === "restore" ? "amber" : "gray"}>{r.kind}</Badge>
            <span className="text-ink-500">{r.branch_name}</span>
            {r.head_of.map((h) => <Badge key={h} tone="green">head: {h}</Badge>)}
          </div>
          <div className="mt-1 text-ink-800">{r.message}</div>
          <div className="mt-1 text-ink-500">{r.author?.name ?? "system"} · {fmtTime(r.created_at)} · parents: {r.parents.map((p) => bySeq[p] || p.slice(0, 6)).join(" + ") || "none"}
            {r.restored_from_id && <> · restores {bySeq[r.restored_from_id]}</>} · #{r.content_hash.slice(0, 8)}</div>
          <div className="mt-1 flex flex-wrap gap-2">
            <button className="text-brand-700 hover:underline" onClick={() => open(r)}>View</button>
            <button className="text-brand-700 hover:underline" onClick={() => downloadFile(`/api/revisions/${r.id}/export.docx`, `${r.label}.docx`)}>Export DOCX</button>
            {canBranch && <button className="text-brand-700 hover:underline" onClick={() => { setNewBranch(r); setName(""); }}>Branch from here</button>}
            {canCommit && !branchProtected && r.id !== headId && <button className="text-brand-700 hover:underline" disabled={!!busy}
              onClick={() => dirty ? run("x", async () => { throw new Error("Save or discard the unsaved changes on this branch first."); })
                : run("restore", () => api(`/api/branches/${branchId}/restore`, { method: "POST", json: { revision_id: r.id, idempotency_key: uuid() } }), `Restored ${r.label}'s text as a new version`).then(() => { load(); onChanged(); })}>Restore as new version</button>}
          </div>
        </div>
      ))}
      <Modal open={!!view} title={view ? `${view.rev.label} — ${view.rev.message}` : ""} onClose={() => setView(null)} wide>
        <div className="max-h-[70vh] overflow-y-auto font-serif text-sm" dangerouslySetInnerHTML={{ __html: view?.html || "" }} />
      </Modal>
      <Modal open={!!newBranch} title={`New branch from ${newBranch?.label}`} onClose={() => setNewBranch(null)}>
        <div className="space-y-3">
          <input className="input" placeholder="e.g. arjun-liability" value={name} onChange={(e) => setName(e.target.value)} />
          <button className="btn btn-primary" disabled={!name.trim() || !!busy} onClick={async () => {
            const b = await run("br", () => api<{ id: string }>(`/api/documents/${documentId}/branches`, { method: "POST", json: { name, from_revision_id: newBranch!.id } }), "Branch created");
            if (b) { setNewBranch(null); onChanged(b.id); }
          }}>Create branch</button>
        </div>
      </Modal>
    </div>
  );
}

// ================================================================== conflicts (offline same-paragraph edits)
export type ConflictT = { id: string; block_id: string; base_text: string; versions: { user_name: string; label: string; text: string }[]; status: string; resolution: string | null; created_at: string };

export function ConflictsPanel({ conflicts, canEdit, reload, onFocus }: { conflicts: ConflictT[] | null; canEdit: boolean; reload: () => void; onFocus: (b: string) => void }) {
  const [custom, setCustom] = useState<Record<string, string>>({});
  const { busy, run } = useAction();
  if (!conflicts) return <Loading />;
  if (!conflicts.length) return <Empty title="No editing conflicts">If two people change the same paragraph while offline, both versions are kept here for a decision.</Empty>;
  const resolve = (c: ConflictT, text: string, choice: string) =>
    run(c.id, () => api(`/api/conflicts/${c.id}/resolve`, { method: "POST", json: { text, choice } }), "Conflict resolved").then(reload);
  return (
    <div className="space-y-3">
      {conflicts.map((c) => (
        <div key={c.id} className={cx("rounded-md border p-2 text-xs", c.status === "open" ? "border-red-200 bg-red-50/40" : "border-ink-100 bg-ink-50")}>
          <div className="flex items-center gap-2"><Badge tone={c.status === "open" ? "red" : "green"}>{c.status === "open" ? "needs a decision" : "resolved"}</Badge>
            <span className="text-ink-500">{fmtTime(c.created_at)}</span><button className="ml-auto text-brand-700 hover:underline" onClick={() => onFocus(c.block_id)}>Show paragraph</button></div>
          <div className="mt-2 text-ink-500">Before (shared starting text):</div><div className="rounded bg-white p-1">{c.base_text}</div>
          {c.versions.map((v, i) => (
            <div key={i} className="mt-2">
              <div className="text-ink-500">{v.user_name} — {v.label}:</div>
              <div className="rounded bg-white p-1">{v.text}</div>
              {c.status === "open" && canEdit && <button className="btn btn-secondary btn-sm mt-1" disabled={busy === c.id} onClick={() => resolve(c, v.text, `use ${v.user_name}`)}>Use this version</button>}
            </div>
          ))}
          {c.status === "open" && canEdit && (
            <div className="mt-2"><textarea className="input h-14 text-xs" placeholder="Or write the combined wording…" value={custom[c.id] || ""} onChange={(e) => setCustom((x) => ({ ...x, [c.id]: e.target.value }))} />
              <button className="btn btn-primary btn-sm mt-1" disabled={!custom[c.id]} onClick={() => resolve(c, custom[c.id], "custom")}>Use combined wording</button></div>
          )}
          {c.resolution && <div className="mt-2 text-ink-600">Decision: {c.resolution}</div>}
        </div>
      ))}
    </div>
  );
}
