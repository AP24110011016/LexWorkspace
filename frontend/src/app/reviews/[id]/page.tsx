"use client";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { ApiError, api, downloadFile, fmtTime } from "@/lib/api";
import { Shell, useAccessChanged } from "@/components/Shell";
import { Badge, ErrorBox, Loading, Modal, REVIEW_TONE, cx, useAction } from "@/components/ui";

type RevJ = { id: string; label: string; message: string; author: { name: string } | null; created_at: string; content_hash: string; parents: string[] };
type Conflict = { id: string; block_id: string; kind: string; base: string | null; target: string | null; source: string | null;
  resolution: { choice: string; text: string | null; reason: string; by_name: string; at: string } | null; open_comments: { id: string; body: string; quote: string; author: { name: string } | null }[] };
type Preview = { id: string; status: string; fresh: boolean; stale_reason: string | null; base: RevJ; source: RevJ; target: RevJ;
  rows: { block_id: string; label: string; base: string | null; target: string | null; source: string | null; decision: string; conflict_id: string | null }[];
  conflicts: Conflict[]; order_conflict: boolean; order_resolution: { choice: string } | null; unresolved: string[]; merged_hash: string | null;
  merged_blocks: { id: string; type: string; text: string }[] };
type Review = { id: string; title: string; description: string; status: string; status_label: string; document_id: string;
  source: { id: string; name: string; head: RevJ }; target: { id: string; name: string; protected: boolean; head: RevJ; dirty?: boolean };
  reviewers: { name: string }[]; created_by: { name: string }; preview: Preview | null;
  approvals: { id: string; approver: { name: string }; status: string; invalidated_reason: string | null; source_rev: RevJ; target_rev: RevJ; merged_hash: string; created_at: string }[];
  events: { action: string; body: string; user: { name: string } | null; at: string; data: Record<string, unknown> }[];
  merge: { merge_revision: RevJ; base_rev_id: string; merged_by: { name: string }; created_at: string } | null;
  my_role: string; can: Record<string, boolean> };

const DECISION: Record<string, { label: string; tone: "gray" | "green" | "blue" | "red" | "amber" | "purple" }> = {
  unchanged: { label: "unchanged", tone: "gray" }, same_change: { label: "same change on both", tone: "green" },
  from_source: { label: "take source change", tone: "blue" }, from_target: { label: "keep target change", tone: "blue" },
  added_in_source: { label: "added in source", tone: "green" }, added_in_target: { label: "added in target", tone: "green" },
  deleted_in_source: { label: "deleted in source", tone: "amber" }, deleted_in_target: { label: "deleted in target", tone: "amber" },
  deleted_in_both: { label: "deleted in both", tone: "gray" }, conflict: { label: "CONFLICT", tone: "red" },
};
const KIND: Record<string, string> = {
  both_modified: "Both branches changed this paragraph differently",
  edited_in_target_deleted_in_source: "Target edited it; source deleted it",
  deleted_in_target_edited_in_source: "Target deleted it; source edited it",
  both_added: "Both added different text with the same id",
};

export default function ReviewPage() {
  const { id } = useParams<{ id: string }>();
  const [r, setR] = useState<Review | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState("");
  const [resolve, setResolve] = useState<{ c: Conflict | "order"; choice: string; text: string; reason: string } | null>(null);
  const { busy, run } = useAction();
  const load = useCallback(async () => {
    try { setR(await api<Review>(`/api/reviews/${id}`)); }
    catch (e) { setError(e instanceof ApiError && e.status === 404 ? "This review does not exist or you do not have access to it." : String(e)); }
  }, [id]);
  useEffect(() => { load(); }, [load]);
  useAccessChanged(load);
  if (error) return <Shell><ErrorBox error={error} /></Shell>;
  if (!r) return <Shell><Loading /></Shell>;
  const p = r.preview;
  const act = (key: string, path: string, json: unknown, ok?: string) => run(key, () => api<Review | { review: Review }>(path, { method: "POST", json }), ok).then((x) => {
    if (x) setR("review" in x ? x.review : x);
  });
  const validApproval = r.approvals.find((a) => a.status === "valid");

  return (
    <Shell crumbs={[{ label: "Draft", href: `/drafts/${r.document_id}?branch=${r.source.id}` }, { label: "Review" }]}>
      <div className="mb-4 flex flex-wrap items-start gap-3">
        <div className="flex-1">
          <div className="flex items-center gap-2"><Badge tone={REVIEW_TONE[r.status]}>{r.status_label}</Badge><h1 className="text-lg font-semibold">{r.title}</h1></div>
          <div className="mt-1 text-sm text-ink-600">Merge <b>{r.source.name}</b> <span className="font-mono">{r.source.head.label}</span> → <b>{r.target.name}</b> <span className="font-mono">{r.target.head.label}</span>
            {r.target.protected && " 🔒"} · requested by {r.created_by.name} · reviewers: {r.reviewers.map((x) => x.name).join(", ") || "—"}</div>
          {r.description && <p className="mt-1 text-sm text-ink-500">{r.description}</p>}
          <div className="mt-2 flex items-center gap-1 text-xs text-ink-500">
            {["draft", "in_review", "changes_requested", "approved", "merged"].map((s, i) => (
              <span key={s} className="flex items-center gap-1">{i > 0 && <span>→</span>}<span className={cx("rounded px-1.5 py-0.5", r.status === s ? "bg-brand-600 text-white" : "bg-ink-100")}>{DECISION[s]?.label || s.replace("_", " ")}</span></span>
            ))}
          </div>
        </div>
        <div className="flex flex-wrap gap-2">
          {r.status !== "merged" && r.status !== "closed" && r.can.review && <button className="btn btn-secondary" disabled={!!busy} onClick={() => act("pv", `/api/reviews/${id}/preview`, {}, "Fresh merge preview generated")}>{p ? "Generate new preview" : "Prepare merge preview"}</button>}
          {r.status === "approved" && r.can.merge && <button className="btn btn-primary" disabled={!!busy || r.target.dirty} title={r.target.dirty ? "Target has unsaved live edits" : ""}
            onClick={() => act("merge", `/api/reviews/${id}/merge`, { idempotency_key: `merge-${id}-${validApproval?.id}` }, "Merged")}>Merge approved version</button>}
          {r.merge && <button className="btn btn-secondary" onClick={() => downloadFile(`/api/revisions/${r.merge!.merge_revision.id}/export.docx`, `approved ${r.merge!.merge_revision.label}.docx`)}>Export approved {r.merge.merge_revision.label} (.docx)</button>}
        </div>
      </div>
      {r.target.dirty && r.status !== "merged" && <div className="mb-3"><ErrorBox error={`Branch '${r.target.name}' has unsaved live edits. Save or discard them before merging.`} /></div>}
      {r.merge && <div className="mb-3 rounded-md border border-purple-200 bg-purple-50 p-3 text-sm">Merged by {r.merge.merged_by.name} at {fmtTime(r.merge.created_at)} as <b>{r.merge.merge_revision.label}</b> — parents: {r.merge.merge_revision.parents.length} (target + source). The approval, both input versions and the merged text were saved in one transaction.</div>}

      <div className="grid gap-4 xl:grid-cols-[1fr_380px]">
        <div className="space-y-4">
          {!p ? <div className="card p-6 text-sm text-ink-500">No merge preview yet. Prepare one to compare both drafts with their shared starting version, clause by clause.</div> : (
            <div className="card p-4">
              <div className="mb-3 flex flex-wrap items-center gap-2 text-sm">
                <b>Merge preview</b>
                <Badge tone="gray">starting version {p.base.label}</Badge><Badge tone="blue">{r.target.name} {p.target.label}</Badge><Badge tone="blue">{r.source.name} {p.source.label}</Badge>
                {p.fresh ? <Badge tone="green">up to date</Badge> : <Badge tone="red">out of date</Badge>}
                {p.merged_hash ? <Badge tone="green">combined text #{p.merged_hash.slice(0, 10)}</Badge> : <Badge tone="amber">{p.unresolved.length} decision(s) needed</Badge>}
              </div>
              {!p.fresh && <ErrorBox error={p.stale_reason} />}
              <div className="mb-2 text-xs text-ink-500">Shared starting version found from saved history: <b>{p.base.label}</b> — “{p.base.message}”. Changes that do not clash are combined automatically; clashing ones need a lawyer’s decision with a reason.</div>
              <table className="w-full text-xs">
                <thead><tr className="border-b border-ink-100 text-left uppercase text-ink-500"><th className="py-1">Starting {p.base.label}</th><th>{r.target.name} {p.target.label}</th><th>{r.source.name} {p.source.label}</th><th>Decision</th></tr></thead>
                <tbody>
                  {p.rows.filter((x) => x.decision !== "unchanged").map((row) => {
                    const c = row.conflict_id ? p.conflicts.find((x) => x.id === row.conflict_id) : null;
                    return (
                      <tr key={row.block_id} className={cx("border-b border-ink-50 align-top", row.decision === "conflict" && "bg-red-50/50")}>
                        <td className="py-2 pr-2 text-ink-500">{row.base ?? <i>not included</i>}</td>
                        <td className={cx("pr-2", (row.decision === "from_target" || row.decision === "added_in_target") && "font-medium text-brand-700")}>{row.target ?? <i className="text-ink-400">— deleted/absent</i>}</td>
                        <td className={cx("pr-2", (row.decision === "from_source" || row.decision === "added_in_source") && "font-medium text-brand-700")}>{row.source ?? <i className="text-ink-400">— deleted/absent</i>}</td>
                        <td className="w-48">
                          <Badge tone={DECISION[row.decision].tone}>{DECISION[row.decision].label}</Badge>
                          {c && <div className="mt-1 text-[11px] text-ink-600">{KIND[c.kind]}</div>}
                          {c?.open_comments.map((oc) => <div key={oc.id} className="mt-1 rounded bg-amber-50 p-1 text-[11px]">💬 {oc.author?.name}: {oc.body}</div>)}
                          {c?.resolution && <div className="mt-1 rounded bg-green-50 p-1 text-[11px]">Chosen: <b>{c.resolution.choice}</b>{c.resolution.text ? ` “${c.resolution.text}”` : ""} — {c.resolution.reason} ({c.resolution.by_name})</div>}
                          {c && p.fresh && r.can.edit && r.status !== "merged" && <button className="btn btn-secondary btn-sm mt-1" onClick={() => setResolve({ c, choice: c.resolution?.choice || "target", text: c.resolution?.text || c.target || c.source || "", reason: c.resolution?.reason || "" })}>{c.resolution ? "Change decision" : "Resolve"}</button>}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
              {p.order_conflict && <div className="mt-2 rounded border border-red-200 bg-red-50 p-2 text-xs">Both branches re-ordered paragraphs differently. {p.order_resolution ? `Using ${p.order_resolution.choice} order.` : ""}
                {p.fresh && r.can.edit && <button className="btn btn-secondary btn-sm ml-2" onClick={() => setResolve({ c: "order", choice: "target", text: "", reason: "" })}>Choose order</button>}</div>}
              {p.merged_hash && (
                <details className="mt-3" open={r.status === "in_review"}><summary className="cursor-pointer text-sm font-semibold">Combined text that would be approved (#{p.merged_hash.slice(0, 10)})</summary>
                  <div className="mt-2 max-h-80 overflow-y-auto rounded border border-ink-100 bg-ink-50 p-3 font-serif text-sm">
                    {p.merged_blocks.map((b) => <p key={b.id} className={cx("my-1", b.type === "heading" && "font-bold")}>{b.text}</p>)}</div></details>
              )}
              {r.can.approve && p.fresh && p.merged_hash && ["in_review", "approved"].includes(r.status) && !validApproval && (
                <div className="mt-3 rounded-md border border-green-200 bg-green-50 p-3 text-sm">
                  <div className="mb-2">Approving records exactly: <b>{r.source.name} {p.source.label}</b>, <b>{r.target.name} {p.target.label}</b>, starting version <b>{p.base.label}</b> and combined text <span className="font-mono">#{p.merged_hash.slice(0, 10)}</span>. Any later change needs a new approval.</div>
                  <button className="btn btn-primary" disabled={!!busy} onClick={() => act("ap", `/api/reviews/${id}/approve`, { preview_id: p.id, note }, "Approved this exact version")}>Approve as partner</button>
                </div>
              )}
              {!r.can.approve && r.status === "in_review" && p.merged_hash && <div className="mt-3 text-xs text-ink-500">Waiting for a partner with current access to approve.</div>}
            </div>
          )}
        </div>

        <div className="space-y-4">
          <div className="card p-3">
            <div className="label">Approvals (history kept)</div>
            {r.approvals.length === 0 && <div className="text-xs text-ink-500">None yet.</div>}
            {r.approvals.map((a) => (
              <div key={a.id} className={cx("mb-2 rounded border p-2 text-xs", a.status === "valid" ? "border-green-200 bg-green-50" : a.status === "used" ? "border-purple-200 bg-purple-50" : "border-ink-200 bg-ink-50")}>
                <div className="flex items-center gap-2"><b>{a.approver.name}</b><Badge tone={a.status === "valid" ? "green" : a.status === "used" ? "purple" : "red"}>{a.status === "invalidated" ? "no longer valid" : a.status}</Badge><span className="text-ink-400">{fmtTime(a.created_at)}</span></div>
                <div className="mt-1">Approved {r.source.name} <b>{a.source_rev.label}</b> + {r.target.name} <b>{a.target_rev.label}</b>, text #{a.merged_hash.slice(0, 10)}</div>
                {a.invalidated_reason && <div className="mt-1 text-red-700">{a.invalidated_reason}</div>}
              </div>
            ))}
          </div>
          <div className="card p-3">
            <div className="label">Discussion & history</div>
            <div className="max-h-96 space-y-2 overflow-y-auto">
              {r.events.map((e, i) => (
                <div key={i} className="text-xs"><b>{e.user?.name ?? "system"}</b> <span className="text-ink-500">{e.action.replace(/_/g, " ")}</span> <span className="text-ink-400">{fmtTime(e.at)}</span>
                  {e.body && <div className="mt-0.5 rounded bg-ink-50 p-1">{e.body}</div>}</div>
              ))}
            </div>
            {r.status !== "merged" && r.status !== "closed" && r.can.review && (
              <div className="mt-3 space-y-2">
                <textarea className="input h-16 text-xs" placeholder="Review comment…" value={note} onChange={(e) => setNote(e.target.value)} />
                <div className="flex flex-wrap gap-2">
                  <button className="btn btn-secondary btn-sm" disabled={!note.trim() || !!busy} onClick={() => act("cm", `/api/reviews/${id}/comment`, { body: note }).then(() => setNote(""))}>Comment</button>
                  {["in_review", "approved"].includes(r.status) && <button className="btn btn-secondary btn-sm" disabled={!!busy} onClick={() => act("rc", `/api/reviews/${id}/request-changes`, { body: note }, "Changes requested").then(() => setNote(""))}>Request changes</button>}
                  {["draft", "changes_requested"].includes(r.status) && r.can.request_review && <button className="btn btn-primary btn-sm" onClick={() => act("sb", `/api/reviews/${id}/submit`, { body: note }, "Submitted for review")}>{r.status === "draft" ? "Submit" : "Resubmit"}</button>}
                </div>
              </div>
            )}
            <Link className="mt-3 inline-block text-xs text-brand-700 hover:underline" href={`/drafts/${r.document_id}/compare?from=${r.target.head.id}&to=${r.source.head.id}`}>Plain diff {r.target.name} → {r.source.name}</Link>
          </div>
        </div>
      </div>

      <Modal open={!!resolve} title={resolve?.c === "order" ? "Choose paragraph order" : "Resolve conflict"} onClose={() => setResolve(null)} wide>
        {resolve && p && (
          <div className="space-y-3 text-sm">
            {resolve.c !== "order" && <div className="grid gap-2 md:grid-cols-3 text-xs">
              <div className="rounded bg-ink-50 p-2"><div className="label">Starting {p.base.label}</div>{resolve.c.base ?? <i>not included</i>}</div>
              <div className="rounded bg-brand-50 p-2"><div className="label">{r.target.name}</div>{resolve.c.target ?? <i>deleted</i>}</div>
              <div className="rounded bg-brand-50 p-2"><div className="label">{r.source.name}</div>{resolve.c.source ?? <i>deleted</i>}</div>
            </div>}
            <div className="flex flex-wrap gap-3">
              {(resolve.c === "order" ? ["target", "source"] : ["target", "source", "both", "custom", "delete"]).map((ch) => (
                <label key={ch} className="flex items-center gap-1"><input type="radio" checked={resolve.choice === ch} onChange={() => setResolve({ ...resolve, choice: ch })} />
                  {ch === "target" ? `Use ${r.target.name}` : ch === "source" ? `Use ${r.source.name}` : ch === "both" ? "Keep both" : ch === "custom" ? "Write wording" : "Delete paragraph"}</label>
              ))}
            </div>
            {resolve.choice === "custom" && <textarea className="input h-20" value={resolve.text} onChange={(e) => setResolve({ ...resolve, text: e.target.value })} />}
            <div><label className="label">Reason (recorded)</label><input className="input" value={resolve.reason} onChange={(e) => setResolve({ ...resolve, reason: e.target.value })} placeholder="e.g. Client confirmed INR 4,000,000 on 19 June 2027" /></div>
            <div className="flex justify-end"><button className="btn btn-primary" disabled={resolve.reason.trim().length < 3 || !!busy} onClick={() =>
              act("res", `/api/previews/${p.id}/resolve`, { conflict_id: resolve.c === "order" ? "order" : resolve.c.id, choice: resolve.choice, text: resolve.choice === "custom" ? resolve.text : null, reason: resolve.reason }, "Decision recorded").then(() => setResolve(null))}>Save decision</button></div>
          </div>
        )}
      </Modal>
    </Shell>
  );
}
