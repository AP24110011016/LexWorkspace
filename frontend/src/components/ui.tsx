"use client";
import React, { createContext, useCallback, useContext, useState } from "react";

export function cx(...c: (string | false | null | undefined)[]) {
  return c.filter(Boolean).join(" ");
}

type Tone = "gray" | "blue" | "green" | "amber" | "red" | "purple";
const TONES: Record<Tone, string> = {
  gray: "bg-ink-100 text-ink-700 border-ink-200",
  blue: "bg-brand-50 text-brand-700 border-brand-100",
  green: "bg-green-50 text-green-800 border-green-200",
  amber: "bg-amber-50 text-amber-800 border-amber-200",
  red: "bg-red-50 text-red-700 border-red-200",
  purple: "bg-purple-50 text-purple-700 border-purple-200",
};

export function Badge({ tone = "gray", children, title }: { tone?: Tone; children: React.ReactNode; title?: string }) {
  return <span title={title} className={cx("inline-flex items-center gap-1 whitespace-nowrap rounded-full border px-2 py-0.5 text-[11px] font-semibold", TONES[tone])}>{children}</span>;
}

export const REVIEW_TONE: Record<string, Tone> = { draft: "gray", in_review: "blue", changes_requested: "amber", approved: "green", merged: "purple", closed: "gray" };
export const ROLE_LABEL: Record<string, string> = { partner: "Partner", editor: "Editor", invited_reviewer: "Invited reviewer" };

export function Spinner({ className = "" }: { className?: string }) {
  return <span className={cx("inline-block h-4 w-4 animate-spin rounded-full border-2 border-ink-300 border-t-brand-600", className)} />;
}

export function Loading({ label = "Loading…" }: { label?: string }) {
  return <div className="flex items-center gap-2 p-6 text-sm text-ink-500"><Spinner /> {label}</div>;
}

export function Empty({ title, children }: { title: string; children?: React.ReactNode }) {
  return (
    <div className="rounded-lg border border-dashed border-ink-200 bg-white/60 p-6 text-center">
      <div className="text-sm font-semibold text-ink-700">{title}</div>
      {children && <div className="mt-1 text-sm text-ink-500">{children}</div>}
    </div>
  );
}

export function ErrorBox({ error }: { error: string | null | undefined }) {
  if (!error) return null;
  return <div className="rounded-md border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-800">{error}</div>;
}

export function Modal({ open, title, onClose, children, wide }: { open: boolean; title: string; onClose: () => void; children: React.ReactNode; wide?: boolean }) {
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-ink-900/40 p-6" onMouseDown={onClose}>
      <div className={cx("card mt-12 w-full p-5", wide ? "max-w-3xl" : "max-w-lg")} onMouseDown={(e) => e.stopPropagation()}>
        <div className="mb-4 flex items-center justify-between">
          <h2 className="text-base font-semibold">{title}</h2>
          <button className="btn btn-ghost btn-sm" onClick={onClose} aria-label="Close">✕</button>
        </div>
        {children}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- toasts & confirm
type Toast = { id: number; kind: "ok" | "err" | "info"; text: string };
const ToastCtx = createContext<{ push: (kind: Toast["kind"], text: string) => void }>({ push: () => {} });

export function ToastProvider({ children }: { children: React.ReactNode }) {
  const [items, setItems] = useState<Toast[]>([]);
  const push = useCallback((kind: Toast["kind"], text: string) => {
    const id = Date.now() + Math.random();
    setItems((x) => [...x, { id, kind, text }]);
    setTimeout(() => setItems((x) => x.filter((t) => t.id !== id)), kind === "err" ? 7000 : 3500);
  }, []);
  return (
    <ToastCtx.Provider value={{ push }}>
      {children}
      <div className="fixed bottom-4 right-4 z-[60] flex w-96 flex-col gap-2">
        {items.map((t) => (
          <div key={t.id} className={cx("rounded-md border px-3 py-2 text-sm shadow-lg",
            t.kind === "ok" && "border-green-200 bg-green-50 text-green-900",
            t.kind === "err" && "border-red-200 bg-red-50 text-red-900",
            t.kind === "info" && "border-brand-100 bg-white text-ink-800")}>{t.text}</div>
        ))}
      </div>
    </ToastCtx.Provider>
  );
}

export function useToast() {
  const { push } = useContext(ToastCtx);
  return {
    ok: (t: string) => push("ok", t),
    err: (e: unknown) => push("err", e instanceof Error ? e.message : String(e)),
    info: (t: string) => push("info", t),
  };
}

export function useConfirm() {
  const [state, setState] = useState<{ text: string; resolve: (v: boolean) => void; danger?: boolean } | null>(null);
  const confirm = (text: string, danger = false) => new Promise<boolean>((resolve) => setState({ text, resolve, danger }));
  const dialog = (
    <Modal open={!!state} title="Please confirm" onClose={() => { state?.resolve(false); setState(null); }}>
      <p className="mb-5 text-sm text-ink-700">{state?.text}</p>
      <div className="flex justify-end gap-2">
        <button className="btn btn-secondary" onClick={() => { state?.resolve(false); setState(null); }}>Cancel</button>
        <button className={cx("btn", state?.danger ? "btn-danger" : "btn-primary")} onClick={() => { state?.resolve(true); setState(null); }}>Confirm</button>
      </div>
    </Modal>
  );
  return { confirm, dialog };
}

/** Run an async action with busy state + toast on error. */
export function useAction() {
  const toast = useToast();
  const [busy, setBusy] = useState<string | null>(null);
  const run = async <T,>(key: string, fn: () => Promise<T>, okText?: string): Promise<T | undefined> => {
    setBusy(key);
    try {
      const r = await fn();
      if (okText) toast.ok(okText);
      return r;
    } catch (e) {
      toast.err(e);
      return undefined;
    } finally {
      setBusy(null);
    }
  };
  return { busy, run };
}
