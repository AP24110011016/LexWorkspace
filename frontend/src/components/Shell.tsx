"use client";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import React, { useEffect, useState } from "react";
import { WS_URL, api, clearSession, getSessionUser, getToken, type SessionUser } from "@/lib/api";
import { useToast } from "./ui";

/** Authenticated page frame. Also listens on /ws/events so that when a partner changes this
 * user's access, open tabs react immediately (the server already blocks the requests). */
export function Shell({ children, crumbs }: { children: React.ReactNode; crumbs?: { label: string; href?: string }[] }) {
  const router = useRouter();
  const path = usePathname();
  const toast = useToast();
  const [user, setUser] = useState<SessionUser | null>(null);

  useEffect(() => {
    if (!getToken()) {
      router.replace(`/login?next=${encodeURIComponent(path)}`);
      return;
    }
    setUser(getSessionUser());
    let ws: WebSocket | null = null;
    let stop = false;
    const open = () => {
      ws = new WebSocket(`${WS_URL}/ws/events`);
      ws.onopen = () => ws?.send(JSON.stringify({ t: "auth", token: getToken() }));
      ws.onmessage = (ev) => {
        const m = JSON.parse(String(ev.data));
        if (m.t === "access_changed") {
          window.dispatchEvent(new CustomEvent("lex:access-changed", { detail: m }));
          toast.info(m.has_access ? "Your role in a case was changed." : "Your access to a case was removed.");
        }
      };
      ws.onclose = (e) => { if (!stop && e.code !== 4401) setTimeout(open, 3000); };
    };
    open();
    return () => { stop = true; ws?.close(); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const logout = async () => {
    try { await api("/api/auth/logout", { method: "POST" }); } catch { /* ignore */ }
    clearSession();
    router.replace("/login");
  };

  return (
    <div className="min-h-screen">
      <header className="sticky top-0 z-40 border-b border-ink-200 bg-white/95 backdrop-blur">
        <div className="mx-auto flex h-12 max-w-[1600px] items-center gap-2 px-3 sm:gap-4 sm:px-4">
          <Link href="/" className="flex shrink-0 items-center gap-2 font-semibold text-ink-900">
            <span className="flex h-6 w-6 items-center justify-center rounded bg-brand-600 text-xs font-bold text-white">L</span>
            LexWorkspace
          </Link>
          <nav className="hidden min-w-0 items-center gap-1 text-sm text-ink-500 sm:flex">
            {crumbs?.map((c, i) => (
              <span key={i} className="flex min-w-0 items-center gap-1">
                <span className="text-ink-300">/</span>
                {c.href ? <Link className="truncate hover:text-ink-800" href={c.href}>{c.label}</Link> : <span className="truncate text-ink-800">{c.label}</span>}
              </span>
            ))}
          </nav>
          <div className="ml-auto flex shrink-0 items-center gap-2 text-sm sm:gap-3">
            {user && <span className="max-w-[9rem] truncate text-ink-600 sm:max-w-none">{user.name}<span className="hidden text-ink-400 md:inline"> · {user.email}</span></span>}
            <button className="btn btn-ghost btn-sm" onClick={logout}>Sign out</button>
          </div>
        </div>
      </header>
      <main className="mx-auto max-w-[1600px] px-3 py-4 sm:px-4 sm:py-5">{children}</main>
    </div>
  );
}

/** Re-run `fn` when the server says this user's access changed. */
export function useAccessChanged(fn: () => void) {
  useEffect(() => {
    const h = () => fn();
    window.addEventListener("lex:access-changed", h);
    return () => window.removeEventListener("lex:access-changed", h);
  }, [fn]);
}
