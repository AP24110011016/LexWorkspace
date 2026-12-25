"use client";
import { useCallback, useEffect, useState } from "react";
import { api, fmtTime } from "@/lib/api";
import { Badge, Empty, cx, useAction } from "../ui";
import type { SelectionInfo } from "./CollabEditor";

type AIReq = { id: string; status: string; outcome: string | null; status_reason: string; progress: number; scenario: string; instruction: string;
  branch: { name: string }; input_revision: { label: string }; block_id: string; selection: string; paragraph: string; proposal: string | null;
  proposal_attempt_no: number | null; current_attempt_no: number; context_used: { id: string; version: number; title: string }[]; context_changed_now: boolean;
  attempts: { no: number; status: string; error: string | null }[]; replies: { attempt_no: number; reply_id: string; decision: string; at: string }[];
  duplicates_ignored: number; result_revision_id: string | null; feedback: { rating: string | null }; requester: { name: string } | null; created_at: string };

const STATUS: Record<string, { label: string; tone: "gray" | "blue" | "green" | "amber" | "red" | "purple" }> = {
  queued: { label: "Queued", tone: "gray" }, running: { label: "Running", tone: "blue" }, failed: { label: "Failed", tone: "red" },
  waiting_for_review: { label: "Waiting for review", tone: "amber" }, completed: { label: "Completed", tone: "green" }, cancelled: { label: "Cancelled", tone: "gray" },
};
const DEFAULT_INSTRUCTION = "Make this clause clearer without changing the liability amount.";

function WordDiff({ a, b }: { a: string; b: string }) {
  const ta = a.split(/(\s+)/), tb = b.split(/(\s+)/);
  // LCS over tokens (sentences are short)
  const m = ta.length, n = tb.length;
  const dp = Array.from({ length: m + 1 }, () => new Array<number>(n + 1).fill(0));
  for (let i = m - 1; i >= 0; i--) for (let j = n - 1; j >= 0; j--) dp[i][j] = ta[i] === tb[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
  const out: JSX.Element[] = [];
  let i = 0, j = 0, k = 0;
  while (i < m || j < n) {
    if (i < m && j < n && ta[i] === tb[j]) { out.push(<span key={k++}>{ta[i]}</span>); i++; j++; }
    else if (i < m && (j >= n || dp[i + 1][j] >= dp[i][j + 1])) { out.push(<span key={k++} className="diff-del">{ta[i]}</span>); i++; }
    else { out.push(<span key={k++} className="diff-ins">{tb[j]}</span>); j++; }
  }
  return <span>{out}</span>;
}

export function AIPanel({ branchId, selection, canUse, branchProtected, onFocus }: { branchId: string; selection: SelectionInfo; canUse: boolean; branchProtected: boolean; onFocus: (b: string) => void }) {
  const [reqs, setReqs] = useState<AIReq[]>([]);
  const [instruction, setInstruction] = useState(DEFAULT_INSTRUCTION);
  const [scenario, setScenario] = useState("NORMAL");
  const [scenarios, setScenarios] = useState<string[]>(["NORMAL"]);
  const { busy, run } = useAction();
  const load = useCallback(async () => setReqs(await api<AIReq[]>(`/api/branches/${branchId}/ai/requests`)), [branchId]);
  useEffect(() => { load().catch(() => {}); api<{ scenarios: string[] }>("/api/ai/scenarios").then((s) => setScenarios(s.scenarios)).catch(() => {}); }, [load]);
  const active = reqs.some((r) => r.status === "queued" || r.status === "running");
  useEffect(() => {
    if (!active) return;
    const t = setInterval(() => load().catch(() => {}), 700);
    return () => clearInterval(t);
  }, [active, load]);

  const start = async () => {
    if (!selection?.text) return;
    const r = await run("start", () => api(`/api/branches/${branchId}/ai/rewrite`, { method: "POST", json: { block_id: selection.blockId, selection: selection.text, offset: selection.offset, instruction, scenario } }));
    if (r) load();
  };
  const act = (id: string, action: string, json: unknown = {}, ok?: string) => run(`${id}:${action}`, () => api(`/api/ai/requests/${id}/${action}`, { method: "POST", json }), ok).then(load);

  return (
    <div className="space-y-3">
      {!canUse ? <div className="rounded border border-ink-200 p-2 text-xs text-ink-500">Your role cannot use AI rewrite on this case.</div>
        : branchProtected ? <div className="rounded border border-ink-200 p-2 text-xs text-ink-500">This branch is protected. Use AI suggestions on a working branch, then merge through review.</div> : (
        <div className="rounded-md border border-ink-200 p-2">
          <div className="label">Rewrite selected text</div>
          {selection?.text ? <div className="mb-2 rounded bg-ink-50 p-1 text-xs italic">“{selection.text}”</div> : <div className="mb-2 text-xs text-ink-500">Select text inside one paragraph.</div>}
          <textarea className="input h-14 text-xs" value={instruction} onChange={(e) => setInstruction(e.target.value)} />
          <div className="mt-2 flex items-center gap-2">
            <select className="input w-44 py-1 text-xs" value={scenario} onChange={(e) => setScenario(e.target.value)} title="Demo AI timing scenario (ai_cases.json)">
              {scenarios.map((s) => <option key={s}>{s}</option>)}
            </select>
            <button className="btn btn-primary btn-sm" disabled={!selection?.text || !instruction.trim() || busy === "start"} onClick={start}>Ask AI</button>
          </div>
          <div className="mt-1 text-[11px] text-ink-500">Demo provider: prepared replies, runs locally. The scenario only changes reply timing — every check below is real.</div>
        </div>
      )}
      {reqs.length === 0 ? <Empty title="No AI requests on this branch" /> : reqs.map((r) => {
        const s = STATUS[r.status];
        const held = (r.status === "running" || r.status === "cancelled" || (r.status === "queued" && r.current_attempt_no > 1)) && ["DELAYED_RESULT", "CANCELLED", "ACCESS_REMOVED", "CONTEXT_REMOVED", "RETRY_OLD_REPLY"].includes(r.scenario);
        return (
          <div key={r.id} className="rounded-md border border-ink-200 p-2 text-xs">
            <div className="flex flex-wrap items-center gap-1">
              <Badge tone={s.tone}>{s.label}</Badge>
              {r.outcome && <Badge tone={r.outcome === "accepted" ? "green" : r.outcome === "rejected" || r.outcome === "undone" ? "gray" : "red"}>{r.outcome.replace("_", " ")}</Badge>}
              <Badge>{r.scenario}</Badge><span className="text-ink-500">attempt {r.current_attempt_no} · input {r.input_revision.label} on {r.branch.name}</span>
              <span className="ml-auto text-ink-400">{fmtTime(r.created_at)}</span>
            </div>
            {(r.status === "running" || r.status === "queued") && <div className="mt-2 h-1.5 w-full rounded bg-ink-100"><div className="h-1.5 rounded bg-brand-500 transition-all" style={{ width: `${r.progress}%` }} /></div>}
            <div className="mt-1 text-ink-600">{r.status_reason}</div>
            <div className="mt-2"><span className="text-ink-500">Instruction:</span> {r.instruction}</div>
            <div className="mt-1"><span className="text-ink-500">Original:</span> <span className="italic">{r.selection}</span></div>
            {r.proposal && (
              <div className={cx("mt-1 rounded border p-1", r.outcome === "stale" || r.outcome === "context_changed" ? "border-red-200 bg-red-50" : "border-green-200 bg-green-50/50")}>
                <div className="text-ink-500">Proposal (attempt {r.proposal_attempt_no}) — changes:</div>
                <WordDiff a={r.selection} b={r.proposal} />
              </div>
            )}
            <div className="mt-1 text-ink-500">Context used: {r.context_used.map((c) => `${c.title} (v${c.version})`).join("; ") || "none"}
              {r.context_changed_now && <span className="ml-1 font-semibold text-red-700">· case instructions changed since</span>}</div>
            {r.replies.length > 0 && <details className="mt-1"><summary className="cursor-pointer text-ink-500">Replies received ({r.replies.length}{r.duplicates_ignored ? `, ${r.duplicates_ignored} duplicate ignored` : ""})</summary>
              {r.replies.map((x, i) => <div key={i} className="font-mono text-[10px]">attempt {x.attempt_no} · {x.reply_id} → {x.decision}</div>)}</details>}
            {canUse && <div className="mt-2 flex flex-wrap gap-1">
              <button className="btn btn-ghost btn-sm" onClick={() => onFocus(r.block_id)}>Show</button>
              {r.status === "waiting_for_review" && !r.outcome && <>
                <button className="btn btn-primary btn-sm" disabled={!!busy} onClick={() => act(r.id, "accept", { idempotency_key: `accept-${r.id}` }, "Accepted — saved as a new version")}>Accept</button>
                <button className="btn btn-secondary btn-sm" onClick={() => act(r.id, "reject", {}, "Proposal rejected")}>Reject</button></>}
              {r.outcome === "accepted" && <button className="btn btn-secondary btn-sm" onClick={() => act(r.id, "undo", {}, "Undone with a new version")}>Undo</button>}
              {["queued", "running", "waiting_for_review"].includes(r.status) && <button className="btn btn-secondary btn-sm" onClick={() => act(r.id, "cancel", {}, "Cancelled")}>Cancel</button>}
              {(r.status === "failed" && r.outcome !== "blocked") || r.status === "cancelled" || r.status === "running" || r.outcome === "stale" || r.outcome === "context_changed" ? (
                <button className="btn btn-secondary btn-sm" onClick={() => act(r.id, "retry", { refresh_input: r.outcome === "stale" || r.outcome === "context_changed" }, `Retry started (attempt ${r.current_attempt_no + 1})`)}>
                  {r.outcome === "stale" || r.outcome === "context_changed" ? "Regenerate from current text" : "Retry"}</button>) : null}
              {held && <button className="btn btn-ghost btn-sm border-dashed border-ink-300" title="Demo control: deliver the reply the demo provider is holding back" onClick={() => act(r.id, "demo/deliver", {}, "Held reply delivered")}>Deliver held reply now</button>}
              {r.status === "completed" && <>
                <button className={cx("btn btn-ghost btn-sm", r.feedback.rating === "up" && "bg-green-100")} onClick={() => act(r.id, "feedback", { rating: "up" })}>👍</button>
                <button className={cx("btn btn-ghost btn-sm", r.feedback.rating === "down" && "bg-red-100")} onClick={() => act(r.id, "feedback", { rating: "down" })}>👎</button></>}
            </div>}
          </div>
        );
      })}
      <div className="text-[11px] text-ink-400">Late or duplicate replies are matched by request, attempt number and reply id — never by text — and re-checked against your current access, the live paragraph and the case instructions.</div>
    </div>
  );
}
