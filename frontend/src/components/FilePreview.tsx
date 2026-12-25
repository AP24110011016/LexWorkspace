"use client";
import { useEffect, useState } from "react";
import { apiBlob } from "@/lib/api";
import { ErrorBox, Loading } from "./ui";

/** Fetches the preview with the Authorization header (never a bare URL) and shows it in a
 * sandboxed iframe. PDFs use the browser viewer; Word files are rendered to safe HTML by the server. */
export function FilePreview({ documentId, versionId, height = "75vh" }: { documentId: string; versionId?: string; height?: string }) {
  const [url, setUrl] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [isPdf, setIsPdf] = useState(false);
  useEffect(() => {
    let u: string | null = null;
    setUrl(null);
    setError(null);
    apiBlob(`/api/documents/${documentId}/preview${versionId ? `?version_id=${versionId}` : ""}`)
      .then((b) => { setIsPdf(b.type.includes("pdf")); u = URL.createObjectURL(b); setUrl(u); })
      .catch((e) => setError(e.status === 410 ? "Source unavailable — the stored file cannot be opened." : e.message));
    return () => { if (u) URL.revokeObjectURL(u); };
  }, [documentId, versionId]);
  if (error) return <ErrorBox error={error} />;
  if (!url) return <Loading label="Decrypting preview…" />;
  return <iframe title="preview" src={url} className="w-full rounded border border-ink-200 bg-white" style={{ height }} sandbox={isPdf ? undefined : ""} />;
}
