"use client";
import Link from "next/link";
import { useParams, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useRef, useState } from "react";
import { api, downloadFile, fmtTime } from "@/lib/api";
import { Shell } from "@/components/Shell";
import { FilePreview } from "@/components/FilePreview";
import { Badge, ErrorBox, Loading, cx } from "@/components/ui";

type Data = { available: boolean; paragraphs: { index: number; text: string; style: string; clause?: string; page?: number }[];
  version: { id: string; version_no: number; filename: string; status: string; sha256: string; created_at: string; available: boolean };
  document: { id: string; name: string } };

function SourceView() {
  const { versionId } = useParams<{ versionId: string }>();
  const p = useSearchParams().get("p");
  const focus = p !== null ? Number(p) : null;
  const [data, setData] = useState<Data | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [mode, setMode] = useState<"text" | "original">("text");
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => { api<Data>(`/api/file-versions/${versionId}/paragraphs`).then(setData).catch((e) => setError(e.message)); }, [versionId]);
  useEffect(() => { ref.current?.scrollIntoView({ block: "center" }); }, [data]);

  if (error) return <Shell><ErrorBox error={error === "Not found" ? "This source does not exist or you do not have access to it." : error} /></Shell>;
  if (!data) return <Shell><Loading /></Shell>;
  const v = data.version;
  return (
    <Shell crumbs={[{ label: data.document.name }, { label: `v${v.version_no}` }]}>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <h1 className="text-lg font-semibold">{v.filename}</h1>
        {!data.available ? <Badge tone="red">Source unavailable</Badge> : v.status === "current" ? <Badge tone="green">Current version (v{v.version_no})</Badge> : <Badge tone="amber">Older version (v{v.version_no}) — a later version exists</Badge>}
        <span className="text-xs text-ink-500">sha256 {v.sha256.slice(0, 16)}… · uploaded {fmtTime(v.created_at)}</span>
        <div className="ml-auto flex gap-2">
          <button className={cx("btn btn-sm", mode === "text" ? "btn-primary" : "btn-secondary")} onClick={() => setMode("text")}>Paragraphs</button>
          <button className={cx("btn btn-sm", mode === "original" ? "btn-primary" : "btn-secondary")} onClick={() => setMode("original")}>Original file</button>
          <button className="btn btn-secondary btn-sm" onClick={() => downloadFile(`/api/file-versions/${v.id}/download`, v.filename)}>Download</button>
        </div>
      </div>
      {!data.available && <ErrorBox error="Source unavailable — the stored file is missing or cannot be decrypted. Findings that cite it are labelled accordingly." />}
      {mode === "original" ? <FilePreview documentId={data.document.id} versionId={v.id} /> : (
        <div className="card mx-auto max-w-3xl p-6">
          {data.paragraphs.map((para) => (
            <div key={para.index} ref={para.index === focus ? ref : undefined}
              className={cx("group relative my-1 rounded px-2 py-1", para.index === focus && "bg-yellow-100 ring-2 ring-yellow-300",
                para.style.startsWith("Heading") || para.style === "Title" ? "mt-3 font-semibold" : "")}>
              <span className="absolute -left-8 top-1 text-[10px] text-ink-300">¶{para.index + 1}</span>
              {para.text}
              {para.page && <span className="ml-2 text-[10px] text-ink-300">p.{para.page}</span>}
            </div>
          ))}
          <div className="mt-6 border-t border-ink-100 pt-3 text-xs text-ink-500">
            Paragraph text extracted at upload from this exact file version. The uploaded original is stored encrypted and never modified.
            <Link className="ml-2 text-brand-700 hover:underline" href={`/`}>Back to cases</Link>
          </div>
        </div>
      )}
    </Shell>
  );
}

export default function Page() {
  return <Suspense><SourceView /></Suspense>;
}
