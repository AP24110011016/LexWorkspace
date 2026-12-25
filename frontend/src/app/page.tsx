"use client";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { api } from "@/lib/api";
import { Shell, useAccessChanged } from "@/components/Shell";
import { Badge, Empty, Loading, Modal, ROLE_LABEL, useAction } from "@/components/ui";

type MatterCard = { id: string; code: string; name: string; description: string; role: string; firm: { name: string };
  client: { name: string }; document_count: number; open_reviews: number };
type Firm = { id: string; name: string; role: string; clients: { id: string; name: string }[] };
type SearchResult = { document: { id: string; name: string; kind: string; matter_id: string }; hits: { where: string; snippet: string; version_id?: string; paragraph_index?: number; branch_id?: string }[] };

export default function Dashboard() {
  const [matters, setMatters] = useState<MatterCard[] | null>(null);
  const [firms, setFirms] = useState<Firm[]>([]);
  const [q, setQ] = useState("");
  const [results, setResults] = useState<SearchResult[] | null>(null);
  const [modal, setModal] = useState<null | { kind: "client" | "matter"; firm: Firm }>(null);
  const { busy, run } = useAction();

  const load = useCallback(async () => {
    setMatters(await api<MatterCard[]>("/api/matters"));
    setFirms(await api<Firm[]>("/api/firms"));
  }, []);
  useEffect(() => { load().catch(() => {}); }, [load]);
  useAccessChanged(load);

  const search = async () => {
    if (q.trim().length < 2) return;
    const r = await run("search", () => api<SearchResult[]>(`/api/search?q=${encodeURIComponent(q)}`));
    if (r) setResults(r);
  };

  const byFirm = (matters || []).reduce<Record<string, MatterCard[]>>((acc, m) => {
    (acc[m.firm.name] ||= []).push(m);
    return acc;
  }, {});

  return (
    <Shell>
      <div className="mb-5 flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold">Your cases</h1>
          <p className="text-sm text-ink-500">Only cases you are a member of are listed. Search covers only these cases.</p>
        </div>
        <form className="flex w-full max-w-md gap-2" onSubmit={(e) => { e.preventDefault(); search(); }}>
          <input className="input" placeholder="Search your cases (names and text)…" value={q} onChange={(e) => setQ(e.target.value)} />
          <button className="btn btn-secondary" disabled={busy === "search"}>Search</button>
        </form>
      </div>

      {results && (
        <div className="card mb-6 p-4">
          <div className="mb-2 flex items-center justify-between">
            <div className="text-sm font-semibold">{results.length} document(s) match “{q}”</div>
            <button className="btn btn-ghost btn-sm" onClick={() => setResults(null)}>Clear</button>
          </div>
          {results.length === 0 ? <div className="text-sm text-ink-500">No matches in the cases you can access.</div> : (
            <ul className="divide-y divide-ink-100">
              {results.map((r) => (
                <li key={r.document.id} className="py-2">
                  <Link className="text-sm font-medium text-brand-700 hover:underline"
                    href={r.document.kind === "draft" ? `/drafts/${r.document.id}` : `/matters/${r.document.matter_id}?doc=${r.document.id}`}>{r.document.name}</Link>
                  {r.hits.map((h, i) => (
                    <div key={i} className="text-xs text-ink-600"><span className="text-ink-400">{h.where}: </span>{h.snippet}</div>
                  ))}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {!matters ? <Loading /> : matters.length === 0 ? <Empty title="No cases yet">You have not been added to any case.</Empty> : (
        Object.entries(byFirm).map(([firm, ms]) => (
          <section key={firm} className="mb-6">
            <h2 className="mb-2 text-xs font-semibold uppercase tracking-wide text-ink-500">{firm}</h2>
            <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
              {ms.map((m) => (
                <Link key={m.id} href={`/matters/${m.id}`} className="card block p-4 transition hover:border-brand-500 hover:shadow">
                  <div className="flex items-start justify-between gap-2">
                    <div>
                      <div className="text-xs font-mono text-ink-500">{m.code}</div>
                      <div className="font-semibold">{m.client.name}</div>
                      <div className="text-sm text-ink-600">{m.name}</div>
                    </div>
                    <Badge tone={m.role === "partner" ? "purple" : m.role === "editor" ? "blue" : "gray"}>{ROLE_LABEL[m.role]}</Badge>
                  </div>
                  <p className="mt-2 text-sm text-ink-500">{m.description}</p>
                  <div className="mt-3 flex gap-4 text-xs text-ink-500">
                    <span>{m.document_count} documents</span><span>{m.open_reviews} open reviews</span>
                  </div>
                </Link>
              ))}
            </div>
          </section>
        ))
      )}

      {firms.filter((f) => f.role === "partner").map((f) => (
        <section key={f.id} className="card mt-4 p-4">
          <div className="mb-2 flex items-center justify-between">
            <div>
              <div className="text-sm font-semibold">{f.name} — firm administration</div>
              <div className="text-xs text-ink-500">Firm partners can add clients and open new cases. Case contents stay visible to case members only.</div>
            </div>
            <div className="flex gap-2">
              <button className="btn btn-secondary btn-sm" onClick={() => setModal({ kind: "client", firm: f })}>Add client</button>
              <button className="btn btn-secondary btn-sm" onClick={() => setModal({ kind: "matter", firm: f })}>Open case</button>
            </div>
          </div>
          <div className="flex flex-wrap gap-2">{f.clients.map((c) => <Badge key={c.id}>{c.name}</Badge>)}</div>
        </section>
      ))}
      {modal && <FirmModal modal={modal} onClose={() => setModal(null)} onDone={() => { setModal(null); load(); }} />}
    </Shell>
  );
}

function FirmModal({ modal, onClose, onDone }: { modal: { kind: "client" | "matter"; firm: Firm }; onClose: () => void; onDone: () => void }) {
  const [name, setName] = useState("");
  const [code, setCode] = useState("");
  const [clientId, setClientId] = useState(modal.firm.clients[0]?.id || "");
  const [desc, setDesc] = useState("");
  const { busy, run } = useAction();
  const submit = async () => {
    const r = modal.kind === "client"
      ? await run("s", () => api(`/api/firms/${modal.firm.id}/clients`, { method: "POST", json: { name } }), "Client added")
      : await run("s", () => api(`/api/firms/${modal.firm.id}/matters`, { method: "POST", json: { client_id: clientId, code, name, description: desc } }), "Case opened");
    if (r) onDone();
  };
  return (
    <Modal open title={modal.kind === "client" ? "Add client" : "Open a new case"} onClose={onClose}>
      <div className="space-y-3">
        {modal.kind === "matter" && (
          <>
            <div><label className="label">Client</label>
              <select className="input" value={clientId} onChange={(e) => setClientId(e.target.value)}>
                {modal.firm.clients.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
              </select></div>
            <div><label className="label">Case code</label><input className="input" value={code} onChange={(e) => setCode(e.target.value)} placeholder="A-NEW-003" /></div>
          </>
        )}
        <div><label className="label">Name</label><input className="input" value={name} onChange={(e) => setName(e.target.value)} /></div>
        {modal.kind === "matter" && <div><label className="label">Description</label><input className="input" value={desc} onChange={(e) => setDesc(e.target.value)} /></div>}
        <div className="flex justify-end"><button className="btn btn-primary" onClick={submit} disabled={!!busy || !name}>Save</button></div>
      </div>
    </Modal>
  );
}
