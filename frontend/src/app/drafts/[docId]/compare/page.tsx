"use client";
import Link from "next/link";
import { useParams, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";
import { api } from "@/lib/api";
import { Shell } from "@/components/Shell";
import { Badge, ErrorBox, Loading } from "@/components/ui";

type Row = { block_id: string; op: string; type: string; old: string | null; new: string | null; words?: { op: string; text: string }[]; format_only?: boolean };
type Cmp = { from: { label: string; message?: string }; to: { label: string; message?: string }; rows: Row[]; summary: Record<string, number> };

const OP: Record<string, { label: string; tone: "green" | "red" | "amber" | "blue" | "gray" }> = {
  added: { label: "added", tone: "green" }, removed: { label: "removed", tone: "red" }, modified: { label: "changed", tone: "amber" },
  moved: { label: "moved", tone: "blue" }, moved_modified: { label: "moved + changed", tone: "amber" }, unchanged: { label: "same", tone: "gray" },
};

function ComparePage() {
  const { docId } = useParams<{ docId: string }>();
  const sp = useSearchParams();
  const [data, setData] = useState<Cmp | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [all, setAll] = useState(false);
  const from = sp.get("from") || "";
  const to = sp.get("to") || "";
  useEffect(() => {
    if (!from || !to) return; // nothing to compare yet: the page explains how to choose two versions
    api<Cmp>(`/api/documents/${docId}/compare?from=${encodeURIComponent(from)}&to=${encodeURIComponent(to)}`).then(setData).catch((e) => setError(e.message));
  }, [docId, from, to]);
  if (!from || !to) return (
    <Shell crumbs={[{ label: "Draft", href: `/drafts/${docId}` }, { label: "Compare" }]}>
      <div className="card p-6 text-sm text-ink-600">
        <h1 className="mb-1 text-lg font-semibold text-ink-900">Choose two versions to compare</h1>
        <p className="mb-3">Open the draft, go to the <b>History</b> tab, tick two saved versions (or compare the last saved version with the live text), then press Compare.</p>
        <Link className="btn btn-primary btn-sm" href={`/drafts/${docId}`}>Back to the draft</Link>
      </div>
    </Shell>
  );
  if (error) return <Shell><ErrorBox error={error} /></Shell>;
  if (!data) return <Shell><Loading /></Shell>;
  const rows = all ? data.rows : data.rows.filter((r) => r.op !== "unchanged");
  return (
    <Shell crumbs={[{ label: "Draft", href: `/drafts/${docId}` }, { label: "Compare" }]}>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <h1 className="text-lg font-semibold">Compare {data.from.label} → {data.to.label}</h1>
        {Object.entries(data.summary).filter(([, n]) => n).map(([k, n]) => <Badge key={k} tone={OP[k].tone}>{n} {OP[k].label}</Badge>)}
        <label className="ml-auto flex items-center gap-1 text-sm"><input type="checkbox" checked={all} onChange={(e) => setAll(e.target.checked)} /> show unchanged paragraphs</label>
      </div>
      <div className="card divide-y divide-ink-100">
        {rows.length === 0 && <div className="p-4 text-sm text-ink-500">No differences.</div>}
        {rows.map((r) => (
          <div key={r.block_id + r.op} className="grid grid-cols-[120px_1fr] gap-3 p-3 text-sm">
            <div><Badge tone={OP[r.op].tone}>{OP[r.op].label}</Badge><div className="mt-1 text-[10px] text-ink-400">{r.type} · {r.block_id.slice(0, 8)}</div></div>
            <div className="font-serif">
              {r.op === "added" && <span className="diff-ins">{r.new}</span>}
              {r.op === "removed" && <span className="diff-del">{r.old}</span>}
              {(r.op === "unchanged" || r.op === "moved") && <span>{r.new}</span>}
              {(r.op === "modified" || r.op === "moved_modified") && (r.format_only ? <span>{r.new} <i className="text-xs text-ink-500">(formatting changed)</i></span>
                : r.words?.map((w, i) => <span key={i} className={w.op === "ins" ? "diff-ins" : w.op === "del" ? "diff-del" : ""}>{w.text}</span>))}
            </div>
          </div>
        ))}
      </div>
    </Shell>
  );
}

export default function Page() {
  return <Suspense><ComparePage /></Suspense>;
}
