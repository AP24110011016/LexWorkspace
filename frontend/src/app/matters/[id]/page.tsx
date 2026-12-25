"use client";
import Link from "next/link";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useRef, useState } from "react";
import { ApiError, api, downloadFile, fmtTime, getSessionUser } from "@/lib/api";
import { Shell, useAccessChanged } from "@/components/Shell";
import { FilePreview } from "@/components/FilePreview";
import { Badge, Empty, ErrorBox, Loading, Modal, REVIEW_TONE, ROLE_LABEL, cx, useAction, useConfirm, useToast } from "@/components/ui";

type Member = { user_id: string; name: string; email: string; role: string; since: string };
type Matter = { id: string; code: string; name: string; description: string; role: string; capabilities: string[];
  firm: { name: string }; client: { name: string }; members: Member[]; ai_allowed_providers: string[];
  branches: { id: string; name: string; document_id: string; document_name: string; protected: boolean }[];
  reviews: { id: string; title: string; status: string; updated_at: string }[]; activity: Activity[] };
type Activity = { id: number; at: string; actor: { name: string } | null; action: string; outcome: string; details: Record<string, unknown>; revision_id?: string };
type Version = { id: string; version_no: number; filename: string; mime: string; size: number; sha256: string; status: string; created_at: string; available: boolean; source_revision: number | null };
type Doc = { id: string; name: string; kind: "file" | "draft"; folder_id: string | null; source_key: string | null; created_at: string;
  versions?: Version[]; current_version?: Version | null; branches?: { id: string; name: string; protected: boolean }[] };
type Folder = { id: string; name: string; parent_id: string | null };

const TABS = ["Documents", "Review table", "Reviews", "Team", "AI context", "Activity"] as const;

function MatterPage() {
  const { id } = useParams<{ id: string }>();
  const params = useSearchParams();
  const router = useRouter();
  const [matter, setMatter] = useState<Matter | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tab, setTab] = useState<(typeof TABS)[number]>((params.get("tab") as (typeof TABS)[number]) || "Documents");

  const load = useCallback(async () => {
    try {
      setMatter(await api<Matter>(`/api/matters/${id}`));
      setError(null);
    } catch (e) {
      setMatter(null);
      setError(e instanceof ApiError && e.status === 404 ? "This case does not exist or you do not have access to it." : String(e));
    }
  }, [id]);
  useEffect(() => { load(); }, [load]);
  useAccessChanged(load);

  if (error) return <Shell><ErrorBox error={error} /><div className="mt-3"><Link className="btn btn-secondary" href="/">Back to cases</Link></div></Shell>;
  if (!matter) return <Shell><Loading /></Shell>;
  const can = (c: string) => matter.capabilities.includes(c);

  return (
    <Shell crumbs={[{ label: matter.firm.name }, { label: `${matter.code} · ${matter.client.name}` }]}>
      <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="font-mono text-xs text-ink-500">{matter.code}</div>
          <h1 className="text-xl font-semibold">{matter.client.name} — {matter.name}</h1>
          <p className="text-sm text-ink-500">{matter.description}</p>
        </div>
        <div className="flex items-center gap-2">
          <Badge tone="purple">You: {ROLE_LABEL[matter.role]}</Badge>
          <Badge>{matter.members.length} members</Badge>
          <Badge tone="blue">{matter.reviews.filter((r) => ["in_review", "changes_requested", "approved"].includes(r.status)).length} open reviews</Badge>
        </div>
      </div>
      <div className="tabbar mb-4">
        {TABS.map((t) => <button key={t} className={cx("tab", tab === t && "tab-active")} onClick={() => { setTab(t); router.replace(`/matters/${id}?tab=${encodeURIComponent(t)}`); }}>{t}</button>)}
      </div>
      {tab === "Documents" && <DocumentsTab matter={matter} can={can} focusDoc={params.get("doc")} />}
      {tab === "Review table" && <ReviewTableTab matter={matter} can={can} />}
      {tab === "Reviews" && <ReviewsTab matter={matter} />}
      {tab === "Team" && <TeamTab matter={matter} can={can} reload={load} />}
      {tab === "AI context" && <AIContextTab matter={matter} can={can} />}
      {tab === "Activity" && <ActivityTab matter={matter} can={can} />}
    </Shell>
  );
}

export default function Page() {
  return <Suspense><MatterPage /></Suspense>;
}

// ================================================================== Documents
function DocumentsTab({ matter, can, focusDoc }: { matter: Matter; can: (c: string) => boolean; focusDoc: string | null }) {
  const router = useRouter();
  const toast = useToast();
  const { busy, run } = useAction();
  const [tree, setTree] = useState<{ folders: Folder[]; documents: Doc[] } | null>(null);
  const [folder, setFolder] = useState<string | null>(null);
  const [selected, setSelected] = useState<string | null>(focusDoc);
  const [preview, setPreview] = useState<{ doc: Doc; versionId?: string } | null>(null);
  const [q, setQ] = useState("");
  const [hits, setHits] = useState<{ document: { id: string; name: string; kind: string }; hits: { where: string; snippet: string }[] }[] | null>(null);
  const [dialog, setDialog] = useState<null | { kind: "folder" | "rename" | "move" | "draft"; target?: Doc | Folder }>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const replaceInput = useRef<HTMLInputElement>(null);

  const load = useCallback(async () => setTree(await api(`/api/matters/${matter.id}/tree`)), [matter.id]);
  useEffect(() => { load().catch(() => {}); }, [load]);

  if (!tree) return <Loading />;
  const docsIn = (fid: string | null) => tree.documents.filter((d) => d.folder_id === fid);
  const sel = tree.documents.find((d) => d.id === selected) || null;

  const upload = async (files: FileList | null, replaceDoc?: Doc) => {
    if (!files?.length) return;
    for (const f of Array.from(files)) {
      const fd = new FormData();
      fd.append("file", f);
      if (!replaceDoc && folder) fd.append("folder_id", folder);
      await run("upload", () => api(replaceDoc ? `/api/documents/${replaceDoc.id}/versions` : `/api/matters/${matter.id}/files`, { method: "POST", body: fd }),
        replaceDoc ? `Uploaded new version of ${replaceDoc.name}. Earlier version kept as “Older version”.` : `Uploaded ${f.name} (encrypted at rest)`);
    }
    load();
  };

  const folderNode = (f: Folder | null, depth: number): JSX.Element => {
    const fid = f?.id ?? null;
    const children = tree.folders.filter((x) => x.parent_id === fid);
    return (
      <div key={fid ?? "root"}>
        <button className={cx("flex w-full items-center gap-1 rounded px-2 py-1 text-left text-sm hover:bg-ink-100", folder === fid && "bg-brand-50 font-semibold text-brand-700")}
          style={{ paddingLeft: 8 + depth * 14 }} onClick={() => setFolder(fid)}>
          <span>{f ? "📁" : "🗂"}</span> {f ? f.name : "All case files"}
          <span className="ml-auto text-xs text-ink-400">{f ? docsIn(fid).length : tree.documents.length}</span>
        </button>
        {children.map((c) => folderNode(c, depth + 1))}
      </div>
    );
  };
  const listed = folder === null ? tree.documents : docsIn(folder);
  const folderPath = (fid: string | null): string => {
    if (!fid) return "—";
    const f = tree.folders.find((x) => x.id === fid);
    return f ? (f.parent_id ? folderPath(f.parent_id) + " / " : "") + f.name : "—";
  };

  return (
    <div className="grid gap-4 lg:grid-cols-[240px_1fr_380px]">
      <div className="card h-fit p-2">
        <div className="mb-1 flex items-center justify-between px-2 pt-1 text-xs font-semibold uppercase text-ink-500">Folders
          {can("manage_files") && <button className="btn btn-ghost btn-sm" onClick={() => setDialog({ kind: "folder" })}>+ New</button>}</div>
        {folderNode(null, 0)}
        {folder && can("manage_files") && (
          <div className="mt-2 flex gap-1 border-t border-ink-100 px-2 pt-2">
            <button className="btn btn-ghost btn-sm" onClick={() => setDialog({ kind: "rename", target: tree.folders.find((f) => f.id === folder) })}>Rename</button>
            <button className="btn btn-ghost btn-sm" onClick={() => setDialog({ kind: "move", target: tree.folders.find((f) => f.id === folder) })}>Move</button>
            <button className="btn btn-ghost btn-sm text-red-700" onClick={() => run("delf", () => api(`/api/folders/${folder}`, { method: "DELETE" }), "Folder deleted").then((r) => { if (r) { setFolder(null); load(); } })}>Delete</button>
          </div>
        )}
      </div>

      <div className="card p-3">
        <div className="mb-3 flex flex-wrap items-center gap-2">
          <form className="flex flex-1 gap-2" onSubmit={async (e) => { e.preventDefault(); if (q.trim().length < 2) return; const r = await run("s", () => api<typeof hits>(`/api/matters/${matter.id}/search?q=${encodeURIComponent(q)}`)); if (r) setHits(r); }}>
            <input className="input" placeholder="Search this case…" value={q} onChange={(e) => setQ(e.target.value)} />
            <button className="btn btn-secondary">Search</button>
          </form>
          {can("upload") && <><input ref={fileInput} type="file" accept=".pdf,.docx" multiple hidden onChange={(e) => { upload(e.target.files); e.target.value = ""; }} />
            <button className="btn btn-primary" disabled={busy === "upload"} onClick={() => fileInput.current?.click()}>{busy === "upload" ? "Uploading…" : "Upload PDF/DOCX"}</button></>}
          {can("edit") && <button className="btn btn-secondary" onClick={() => setDialog({ kind: "draft" })}>New draft</button>}
        </div>
        {hits && (
          <div className="mb-3 rounded-md border border-brand-100 bg-brand-50/50 p-2 text-sm">
            <div className="mb-1 flex justify-between"><b>{hits.length} match(es) in this case</b><button className="btn btn-ghost btn-sm" onClick={() => setHits(null)}>Clear</button></div>
            {hits.map((h) => <div key={h.document.id} className="py-1"><button className="font-medium text-brand-700 hover:underline" onClick={() => setSelected(h.document.id)}>{h.document.name}</button>
              {h.hits.slice(0, 2).map((x, i) => <div key={i} className="text-xs text-ink-600">{x.where}: {x.snippet}</div>)}</div>)}
          </div>
        )}
        {listed.length === 0 ? <Empty title="No documents here">Upload a PDF or Word file, or pick another folder.</Empty> : (
          <table className="w-full text-sm">
            <thead><tr className="border-b border-ink-100 text-left text-xs uppercase text-ink-500"><th className="py-2">Name</th><th>Type</th><th>Folder</th><th>Version</th></tr></thead>
            <tbody>
              {listed.map((d) => (
                <tr key={d.id} className={cx("cursor-pointer border-b border-ink-50 hover:bg-ink-50", selected === d.id && "bg-brand-50")} onClick={() => setSelected(d.id)}>
                  <td className="py-2 font-medium">{d.kind === "draft" ? "📝" : d.current_version?.mime.includes("pdf") ? "📄" : "📃"} {d.name}</td>
                  <td>{d.kind === "draft" ? <Badge tone="blue">Editable draft</Badge> : <Badge>{d.current_version?.mime.includes("pdf") ? "PDF" : "Word"}</Badge>}</td>
                  <td className="text-xs text-ink-500">{folderPath(d.folder_id)}</td>
                  <td className="text-xs">{d.kind === "file" ? `v${d.current_version?.version_no}` : `${d.branches?.length} branches`}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      <div className="card h-fit p-4">
        {!sel ? <div className="text-sm text-ink-500">Select a document to see its details, versions and actions.</div> : (
          <div className="space-y-3">
            <div>
              <div className="text-base font-semibold">{sel.name}</div>
              <div className="text-xs text-ink-500">{sel.source_key && <span className="font-mono">{sel.source_key} · </span>}added {fmtTime(sel.created_at)}</div>
            </div>
            {sel.kind === "draft" ? (
              <div className="space-y-2">
                <Link className="btn btn-primary w-full" href={`/drafts/${sel.id}`}>Open in editor</Link>
                <div className="text-xs text-ink-500">Branches: {sel.branches?.map((b) => <Badge key={b.id} tone={b.protected ? "purple" : "gray"}>{b.name}{b.protected ? " 🔒" : ""}</Badge>)}</div>
              </div>
            ) : (
              <>
                <div className="flex flex-wrap gap-2">
                  <button className="btn btn-primary btn-sm" onClick={() => setPreview({ doc: sel })}>Preview</button>
                  {can("download") && <button className="btn btn-secondary btn-sm" onClick={() => run("dl", () => downloadFile(`/api/file-versions/${sel.current_version!.id}/download`, sel.current_version!.filename))}>Download</button>}
                  <Link className="btn btn-secondary btn-sm" href={`/sources/${sel.current_version!.id}`}>Read paragraphs</Link>
                  {can("edit") && sel.current_version?.mime.includes("word") && (
                    <button className="btn btn-secondary btn-sm" disabled={busy === "imp"} onClick={async () => {
                      const r = await run("imp", () => api<{ id: string; warnings: string[] }>(`/api/documents/${sel.id}/import-draft`, { method: "POST", json: {} }), "Editable draft created (original file unchanged)");
                      if (r) router.push(`/drafts/${r.id}`);
                    }}>Import as editable draft</button>
                  )}
                </div>
                {can("upload") && <><input ref={replaceInput} type="file" accept=".pdf,.docx" hidden onChange={(e) => { upload(e.target.files, sel); e.target.value = ""; }} />
                  <button className="btn btn-secondary btn-sm w-full" onClick={() => replaceInput.current?.click()}>Upload replacement version…</button></>}
                <div>
                  <div className="label">Versions (originals are never changed)</div>
                  <ul className="space-y-1">
                    {sel.versions?.map((v) => (
                      <li key={v.id} className="rounded border border-ink-100 p-2 text-xs">
                        <div className="flex items-center justify-between">
                          <span className="font-medium">v{v.version_no} · {v.filename}</span>
                          {!v.available ? <Badge tone="red">Source unavailable</Badge> : v.status === "current" ? <Badge tone="green">Current</Badge> : <Badge tone="amber">Older version</Badge>}
                        </div>
                        <div className="mt-1 text-ink-500">{(v.size / 1024).toFixed(1)} KB · sha256 {v.sha256.slice(0, 12)}… · {fmtTime(v.created_at)}</div>
                        <div className="mt-1 flex gap-2">
                          <button className="text-brand-700 hover:underline" onClick={() => setPreview({ doc: sel, versionId: v.id })}>Preview</button>
                          <Link className="text-brand-700 hover:underline" href={`/sources/${v.id}`}>Paragraphs</Link>
                          {can("download") && <button className="text-brand-700 hover:underline" onClick={() => run("dl", () => downloadFile(`/api/file-versions/${v.id}/download`, v.filename))}>Download</button>}
                        </div>
                      </li>
                    ))}
                  </ul>
                </div>
              </>
            )}
            {can("manage_files") && (
              <div className="flex gap-2 border-t border-ink-100 pt-3">
                <button className="btn btn-ghost btn-sm" onClick={() => setDialog({ kind: "rename", target: sel })}>Rename</button>
                <button className="btn btn-ghost btn-sm" onClick={() => setDialog({ kind: "move", target: sel })}>Move to folder</button>
              </div>
            )}
          </div>
        )}
      </div>

      <Modal open={!!preview} title={preview ? `Preview — ${preview.doc.name}` : ""} onClose={() => setPreview(null)} wide>
        {preview && <FilePreview documentId={preview.doc.id} versionId={preview.versionId} />}
      </Modal>
      {dialog && <DocDialog dialog={dialog} matterId={matter.id} folders={tree.folders} currentFolder={folder}
        onClose={() => setDialog(null)} onDone={(newId) => { setDialog(null); load(); if (newId) router.push(`/drafts/${newId}`); else toast.ok("Saved"); }} />}
    </div>
  );
}

function DocDialog({ dialog, matterId, folders, currentFolder, onClose, onDone }: {
  dialog: { kind: "folder" | "rename" | "move" | "draft"; target?: Doc | Folder }; matterId: string; folders: Folder[];
  currentFolder: string | null; onClose: () => void; onDone: (newDraftId?: string) => void }) {
  const t = dialog.target;
  const isDoc = !!t && "kind" in t;
  const [name, setName] = useState(dialog.kind === "rename" ? t?.name ?? "" : "");
  const [dest, setDest] = useState<string>("");
  const { busy, run } = useAction();
  const submit = async () => {
    let r: unknown;
    if (dialog.kind === "folder") r = await run("x", () => api(`/api/matters/${matterId}/folders`, { method: "POST", json: { name, parent_id: currentFolder } }));
    if (dialog.kind === "draft") {
      const d = await run("x", () => api<{ id: string }>(`/api/matters/${matterId}/drafts`, { method: "POST", json: { name, folder_id: currentFolder } }));
      if (d) return onDone(d.id);
      return;
    }
    if (dialog.kind === "rename") r = await run("x", () => api(isDoc ? `/api/documents/${t!.id}` : `/api/folders/${t!.id}`, { method: "PATCH", json: { name } }));
    if (dialog.kind === "move") r = await run("x", () => api(isDoc ? `/api/documents/${t!.id}` : `/api/folders/${t!.id}`, { method: "PATCH",
      json: isDoc ? { folder_id: dest || null, move: true } : { parent_id: dest || null, move: true } }));
    if (r) onDone();
  };
  const titles = { folder: "New folder", rename: "Rename", move: "Move", draft: "New blank draft" };
  return (
    <Modal open title={titles[dialog.kind]} onClose={onClose}>
      <div className="space-y-3">
        {dialog.kind !== "move" ? <div><label className="label">Name</label><input className="input" autoFocus value={name} onChange={(e) => setName(e.target.value)} /></div> : (
          <div><label className="label">Destination folder</label>
            <select className="input" value={dest} onChange={(e) => setDest(e.target.value)}>
              <option value="">(case root)</option>
              {folders.filter((f) => f.id !== t?.id).map((f) => <option key={f.id} value={f.id}>{f.name}</option>)}
            </select></div>
        )}
        <div className="flex justify-end"><button className="btn btn-primary" disabled={!!busy || (dialog.kind !== "move" && !name.trim())} onClick={submit}>Save</button></div>
      </div>
    </Modal>
  );
}

// ================================================================== Review table
type Finding = { id: string; kind: string; display: string; clause_label: string; sentence: string; paragraph_index: number | null;
  source: { document_id: string; document_name: string; file_version_id: string; version_no: number; state: string; label: string } };
type Row = { field: string; label: string; status: string; status_label: string; findings: Finding[]; older_findings: Finding[];
  corrections: { id: string; value: string; reason: string; status: string; created_by: { name: string }; created_at: string; approved_by: { name: string } | null }[] };

function FindingLine({ f }: { f: Finding }) {
  const tone = f.kind === "absent" || f.kind === "not_agreed" ? "amber" : f.kind === "proposed" ? "blue" : "green";
  return (
    <div className="rounded border border-ink-100 p-2 text-xs">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-semibold">{f.source.document_name}</span>
        <Badge tone={f.source.state === "current" ? "gray" : f.source.state === "older" ? "amber" : "red"}>{f.source.label}</Badge>
        {f.clause_label && <span className="text-ink-500">{f.clause_label}</span>}
        <Badge tone={tone}>{f.kind === "stated" ? "stated" : f.kind === "proposed" ? "proposed" : f.kind === "not_agreed" ? "not agreed" : "not found"}</Badge>
        <span className="text-sm font-semibold text-ink-900">{f.display}</span>
      </div>
      {f.sentence && <div className="mt-1 italic text-ink-600">“{f.sentence}”</div>}
      {f.paragraph_index !== null && (f.source.state === "unavailable" ? <div className="mt-1 text-red-700">Source unavailable</div> :
        <Link className="mt-1 inline-block text-brand-700 hover:underline" href={`/sources/${f.source.file_version_id}?p=${f.paragraph_index}`}>Open this sentence in v{f.source.version_no} →</Link>)}
    </div>
  );
}

function ReviewTableTab({ matter, can }: { matter: Matter; can: (c: string) => boolean }) {
  const [data, setData] = useState<{ rows: Row[]; sources: { id: string; name: string }[]; available_sources: { id: string; name: string }[]; note: string } | null>(null);
  const [srcSel, setSrcSel] = useState<string[] | null>(null);
  const [corr, setCorr] = useState<{ field: string; value: string; reason: string } | null>(null);
  const { busy, run } = useAction();
  const load = useCallback(async () => {
    const qs = srcSel ? `?docs=${srcSel.join(",")}` : "";
    const d = await api<NonNullable<typeof data>>(`/api/matters/${matter.id}/review-table${qs}`);
    setData(d);
    if (!srcSel) setSrcSel(d.sources.map((s) => s.id));
  }, [matter.id, srcSel]);
  useEffect(() => { load().catch(() => {}); }, [load]);
  if (!data) return <Loading />;
  return (
    <div className="space-y-4">
      <div className="card p-3">
        <div className="label">Sources under review</div>
        <div className="flex flex-wrap gap-3">
          {data.available_sources.map((s) => (
            <label key={s.id} className="flex items-center gap-1 text-sm">
              <input type="checkbox" checked={srcSel?.includes(s.id) ?? false}
                onChange={(e) => setSrcSel((x) => (e.target.checked ? [...(x || []), s.id] : (x || []).filter((y) => y !== s.id)))} /> {s.name}
            </label>
          ))}
        </div>
        <p className="mt-2 text-xs text-ink-500">{data.note}</p>
      </div>
      {data.rows.map((r) => (
        <div key={r.field} className="card p-4">
          <div className="mb-3 flex flex-wrap items-center gap-3">
            <h3 className="font-semibold">{r.label}</h3>
            <span className={cx("rounded-md border px-2 py-0.5 text-sm font-semibold", r.status === "conflict" && "border-red-200 bg-red-50 text-red-700",
              r.status === "unknown" && "border-amber-200 bg-amber-50 text-amber-800", r.status === "proposed" && "border-brand-100 bg-brand-50 text-brand-700",
              r.status === "consistent" && "border-green-200 bg-green-50 text-green-800")}>{r.status_label}</span>
          </div>
          <div className="grid gap-2 md:grid-cols-2">{r.findings.map((f) => <FindingLine key={f.id} f={f} />)}</div>
          {r.older_findings.length > 0 && (
            <details className="mt-2"><summary className="cursor-pointer text-xs text-amber-700">Values from older source versions ({r.older_findings.length}) — kept, labelled “Older version”</summary>
              <div className="mt-2 grid gap-2 md:grid-cols-2">{r.older_findings.map((f) => <FindingLine key={f.id} f={f} />)}</div></details>
          )}
          <div className="mt-3 border-t border-ink-100 pt-2">
            <div className="label">Lawyer corrections (not approvals)</div>
            {r.corrections.length === 0 && <div className="text-xs text-ink-500">None.</div>}
            {r.corrections.map((c) => (
              <div key={c.id} className="flex flex-wrap items-center gap-2 py-1 text-sm">
                <b>{c.value}</b><span className="text-xs text-ink-500">entered by {c.created_by.name} · {fmtTime(c.created_at)} · “{c.reason}”</span>
                {c.status === "approved" ? <Badge tone="green">Approved by {c.approved_by?.name}</Badge> : <Badge tone="amber">Lawyer correction — not approved</Badge>}
                {c.status === "proposed" && can("approve_correction") && <button className="btn btn-secondary btn-sm" onClick={() => run("a", () => api(`/api/corrections/${c.id}/approve`, { method: "POST" }), "Correction approved").then(load)}>Approve (partner)</button>}
                {c.status === "proposed" && can("correct_finding") && <button className="btn btn-ghost btn-sm" onClick={() => run("w", () => api(`/api/corrections/${c.id}/withdraw`, { method: "POST" })).then(load)}>Withdraw</button>}
              </div>
            ))}
            {can("correct_finding") && <button className="btn btn-ghost btn-sm mt-1" onClick={() => setCorr({ field: r.field, value: "", reason: "" })}>+ Enter correction</button>}
          </div>
        </div>
      ))}
      <Modal open={!!corr} title="Enter lawyer correction" onClose={() => setCorr(null)}>
        {corr && <div className="space-y-3">
          <p className="text-xs text-ink-500">The original document values and their sources stay visible. A correction is labelled as yours and is not a partner approval.</p>
          <div><label className="label">Corrected value</label><input className="input" value={corr.value} onChange={(e) => setCorr({ ...corr, value: e.target.value })} placeholder="INR 4,000,000" /></div>
          <div><label className="label">Reason / source</label><input className="input" value={corr.reason} onChange={(e) => setCorr({ ...corr, reason: e.target.value })} placeholder="Client change request dated 19 June 2027" /></div>
          <div className="flex justify-end"><button className="btn btn-primary" disabled={!!busy || !corr.value || corr.reason.length < 3}
            onClick={() => run("c", () => api(`/api/matters/${matter.id}/corrections`, { method: "POST", json: corr }), "Correction recorded").then((x) => { if (x) { setCorr(null); load(); } })}>Save correction</button></div>
        </div>}
      </Modal>
    </div>
  );
}

// ================================================================== Reviews
function ReviewsTab({ matter }: { matter: Matter }) {
  const [rows, setRows] = useState<{ id: string; title: string; status: string; status_label: string; document_id: string; document_name: string; source: string; target: string; updated_at: string; created_by: { name: string } }[] | null>(null);
  useEffect(() => { api<NonNullable<typeof rows>>(`/api/matters/${matter.id}/reviews`).then(setRows).catch(() => {}); }, [matter.id]);
  if (!rows) return <Loading />;
  if (!rows.length) return <Empty title="No review requests yet">Open a draft, create a branch, save a version and request review into another branch.</Empty>;
  return (
    <div className="card divide-y divide-ink-100">
      {rows.map((r) => (
        <Link key={r.id} href={`/reviews/${r.id}`} className="flex items-center gap-3 p-3 hover:bg-ink-50">
          <Badge tone={REVIEW_TONE[r.status]}>{r.status_label}</Badge>
          <div className="flex-1"><div className="text-sm font-medium">{r.title}</div>
            <div className="text-xs text-ink-500">{r.document_name}: <b>{r.source}</b> → <b>{r.target}</b> · by {r.created_by.name}</div></div>
          <div className="text-xs text-ink-400">{fmtTime(r.updated_at)}</div>
        </Link>
      ))}
    </div>
  );
}

// ================================================================== Team
function TeamTab({ matter, can, reload }: { matter: Matter; can: (c: string) => boolean; reload: () => void }) {
  const me = getSessionUser();
  const { busy, run } = useAction();
  const { confirm, dialog } = useConfirm();
  const [invites, setInvites] = useState<{ id: string; email: string; role: string; state: string; expires_at: string; used_at: string | null }[]>([]);
  const [email, setEmail] = useState("");
  const [role, setRole] = useState("invited_reviewer");
  const [link, setLink] = useState<string | null>(null);
  const loadInv = useCallback(async () => { if (can("manage_members")) setInvites(await api(`/api/matters/${matter.id}/invitations`)); }, [matter.id, can]);
  useEffect(() => { loadInv().catch(() => {}); }, [loadInv]);
  return (
    <div className="grid gap-4 lg:grid-cols-2">
      <div className="card p-4">
        <h3 className="mb-3 font-semibold">Case team</h3>
        <table className="w-full text-sm">
          <tbody>
            {matter.members.map((m) => (
              <tr key={m.user_id} className="border-b border-ink-50">
                <td className="py-2"><div className="font-medium">{m.name}</div><div className="text-xs text-ink-500">{m.email}</div></td>
                <td>{can("manage_members") && m.user_id !== me?.id ? (
                  <select className="input py-1" value={m.role} onChange={(e) => run("role", () => api(`/api/matters/${matter.id}/members/${m.user_id}`, { method: "PATCH", json: { role: e.target.value } }), "Role updated — open sessions refreshed").then(reload)}>
                    <option value="partner">Partner</option><option value="editor">Editor</option><option value="invited_reviewer">Invited reviewer</option>
                  </select>) : <Badge>{ROLE_LABEL[m.role]}</Badge>}</td>
                <td className="text-right">{can("manage_members") && m.user_id !== me?.id && (
                  <button className="btn btn-ghost btn-sm text-red-700" disabled={!!busy} onClick={async () => {
                    if (await confirm(`Remove ${m.name} from ${matter.code}? Their open editor tabs are disconnected immediately and unsent edits will not be saved. (Files they already downloaded cannot be recalled.)`, true))
                      run("rm", () => api(`/api/matters/${matter.id}/members/${m.user_id}`, { method: "DELETE" }), `${m.name} removed from the case`).then(reload);
                  }}>Remove</button>)}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <div className="mt-3 text-xs text-ink-500">
          <b>What roles may do:</b> Partner — everything incl. approve, merge, manage members. Editor — edit, branch, save versions, request review, merge after partner approval.
          Invited reviewer — read, download, comment and request changes only.
        </div>
      </div>
      {can("manage_members") ? (
        <div className="card p-4">
          <h3 className="mb-3 font-semibold">Invitations</h3>
          <div className="flex gap-2">
            <input className="input" placeholder="email@example.com" value={email} onChange={(e) => setEmail(e.target.value)} />
            <select className="input w-44" value={role} onChange={(e) => setRole(e.target.value)}>
              <option value="invited_reviewer">Invited reviewer</option><option value="editor">Editor</option><option value="partner">Partner</option>
            </select>
            <button className="btn btn-primary" disabled={!!busy || !email.includes("@")} onClick={async () => {
              const r = await run("inv", () => api<{ link: string }>(`/api/matters/${matter.id}/invitations`, { method: "POST", json: { email, role } }));
              if (r) { setLink(`${window.location.origin}${r.link}`); setEmail(""); loadInv(); }
            }}>Invite</button>
          </div>
          {link && <div className="mt-3 rounded border border-amber-200 bg-amber-50 p-2 text-xs">
            <b>Single-use link (shown once, expires in 72 h):</b><div className="mt-1 break-all font-mono">{link}</div>
            <button className="btn btn-secondary btn-sm mt-2" onClick={() => navigator.clipboard?.writeText(link)}>Copy</button></div>}
          <ul className="mt-3 divide-y divide-ink-100 text-sm">
            {invites.map((i) => (
              <li key={i.id} className="flex items-center gap-2 py-2">
                <span className="flex-1">{i.email} <span className="text-xs text-ink-500">· {ROLE_LABEL[i.role]}</span></span>
                <Badge tone={i.state === "pending" ? "blue" : i.state === "used" ? "green" : "gray"}>{i.state}</Badge>
                {i.state === "pending" && <button className="btn btn-ghost btn-sm" onClick={() => run("rv", () => api(`/api/invitations/${i.id}`, { method: "DELETE" }), "Invitation revoked").then(loadInv)}>Revoke</button>}
              </li>
            ))}
          </ul>
        </div>
      ) : <div className="card p-4 text-sm text-ink-500">Only a partner of this case can invite people or change access.</div>}
      {dialog}
    </div>
  );
}

// ================================================================== AI context
function AIContextTab({ matter, can }: { matter: Matter; can: (c: string) => boolean }) {
  const [data, setData] = useState<{ items: { id: string; title: string; body: string; source_label: string; version: number; deleted: boolean; updated_at: string; created_by: { name: string } }[]; allowed_providers: string[] } | null>(null);
  const [edit, setEdit] = useState<{ id?: string; title: string; body: string; source_label: string } | null>(null);
  const { busy, run } = useAction();
  const load = useCallback(async () => setData(await api(`/api/matters/${matter.id}/ai-context`)), [matter.id]);
  useEffect(() => { load().catch(() => {}); }, [load]);
  if (!data) return <Loading />;
  return (
    <div className="space-y-3">
      <div className="card p-4 text-sm">
        <b>What the AI assistant may receive:</b> only the selected sentence, its paragraph, your instruction and the active instructions below — from this case only.
        Allowed AI services for this case: {data.allowed_providers.map((p) => <Badge key={p} tone="green">{p} (local, no data leaves this machine)</Badge>)}
      </div>
      {can("manage_ai_context") && <button className="btn btn-secondary btn-sm" onClick={() => setEdit({ title: "", body: "", source_label: "" })}>+ Add case instruction</button>}
      {data.items.map((i) => (
        <div key={i.id} className={cx("card p-3", i.deleted && "opacity-50")}>
          <div className="flex items-center gap-2"><b className="text-sm">{i.title}</b><Badge>v{i.version}</Badge>{i.deleted && <Badge tone="red">deleted</Badge>}
            <span className="ml-auto text-xs text-ink-500">source: {i.source_label || "—"}</span></div>
          <p className="mt-1 text-sm text-ink-700">{i.body}</p>
          {!i.deleted && can("manage_ai_context") && <div className="mt-2 flex gap-2">
            <button className="btn btn-ghost btn-sm" onClick={() => setEdit({ id: i.id, title: i.title, body: i.body, source_label: i.source_label })}>Correct</button>
            <button className="btn btn-ghost btn-sm text-red-700" onClick={() => run("d", () => api(`/api/ai-context/${i.id}`, { method: "DELETE" }), "Instruction deleted").then(load)}>Delete</button></div>}
        </div>
      ))}
      <Modal open={!!edit} title={edit?.id ? "Correct instruction" : "Add case instruction"} onClose={() => setEdit(null)}>
        {edit && <div className="space-y-3">
          <div><label className="label">Title</label><input className="input" value={edit.title} onChange={(e) => setEdit({ ...edit, title: e.target.value })} /></div>
          <div><label className="label">Instruction</label><textarea className="input h-24" value={edit.body} onChange={(e) => setEdit({ ...edit, body: e.target.value })} /></div>
          {!edit.id && <div><label className="label">Source</label><input className="input" value={edit.source_label} onChange={(e) => setEdit({ ...edit, source_label: e.target.value })} /></div>}
          <div className="flex justify-end"><button className="btn btn-primary" disabled={!!busy || !edit.title || !edit.body} onClick={() =>
            run("s", () => edit.id ? api(`/api/ai-context/${edit.id}`, { method: "PATCH", json: { title: edit.title, body: edit.body } })
              : api(`/api/matters/${matter.id}/ai-context`, { method: "POST", json: edit }), "Saved").then((x) => { if (x) { setEdit(null); load(); } })}>Save</button></div>
        </div>}
      </Modal>
    </div>
  );
}

// ================================================================== Activity
function ActivityTab({ matter, can }: { matter: Matter; can: (c: string) => boolean }) {
  const [rows, setRows] = useState<Activity[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { if (can("view_audit")) api<Activity[]>(`/api/matters/${matter.id}/activity`).then(setRows).catch((e) => setErr(e.message)); }, [matter.id, can]);
  if (!can("view_audit")) return <div className="card p-4 text-sm text-ink-500">Your role cannot view the case audit log.</div>;
  if (err) return <ErrorBox error={err} />;
  if (!rows) return <Loading />;
  return (
    <div className="card overflow-x-auto">
      <table className="w-full text-sm">
        <thead><tr className="border-b border-ink-100 text-left text-xs uppercase text-ink-500"><th className="p-2">When</th><th>Who</th><th>Action</th><th>Result</th><th>Details (IDs only — no document text)</th></tr></thead>
        <tbody>{rows.map((a) => (
          <tr key={a.id} className="border-b border-ink-50 align-top">
            <td className="whitespace-nowrap p-2 text-xs text-ink-500">{fmtTime(a.at)}</td>
            <td className="whitespace-nowrap text-xs">{a.actor?.name ?? "system"}</td>
            <td className="font-mono text-xs">{a.action}</td>
            <td>{a.outcome === "ok" ? <Badge tone="green">ok</Badge> : <Badge tone="red">{a.outcome}</Badge>}</td>
            <td className="max-w-md truncate font-mono text-[11px] text-ink-500">{JSON.stringify(a.details)}</td>
          </tr>))}</tbody>
      </table>
    </div>
  );
}
