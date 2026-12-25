"use client";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import { api, setSession } from "@/lib/api";
import { ErrorBox } from "@/components/ui";

// Local test accounts from seed_data.json (documented in the README). Fictional, local only.
const DEMO = [
  { name: "Maya Sen", role: "Partner · Mehta & Rao", email: "maya@mehtarao.example", password: "Maya-Lex-2026!" },
  { name: "Arjun Rao", role: "Editor · Mehta & Rao", email: "arjun@mehtarao.example", password: "Arjun-Lex-2026!" },
  { name: "Nisha Verma", role: "Editor · Sahyadri only", email: "nisha@mehtarao.example", password: "Nisha-Lex-2026!" },
  { name: "Kabir Das", role: "Invited reviewer · Sahyadri only", email: "kabir@reviewer.example", password: "Kabir-Lex-2026!" },
  { name: "Leena Shah", role: "Partner · Iyer & Menon", email: "leena@iyermenon.example", password: "Leena-Lex-2026!" },
];

function LoginForm() {
  const router = useRouter();
  const params = useSearchParams();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(params.get("expired") ? "Your session expired. Please sign in again." : null);
  const [busy, setBusy] = useState(false);

  const submit = async (e?: string, p?: string) => {
    setBusy(true);
    setError(null);
    try {
      const r = await api<{ access_token: string; user: { id: string; name: string; email: string } }>("/api/auth/login", {
        method: "POST", json: { email: e ?? email, password: p ?? password },
      });
      setSession(r.access_token, r.user);
      router.replace(params.get("next") || "/");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex min-h-screen items-center justify-center p-6">
      <div className="grid w-full max-w-4xl gap-6 md:grid-cols-2">
        <div className="card p-6">
          <div className="mb-6 flex items-center gap-2">
            <span className="flex h-8 w-8 items-center justify-center rounded bg-brand-600 font-bold text-white">L</span>
            <div>
              <div className="font-semibold">LexWorkspace</div>
              <div className="text-xs text-ink-500">Secure collaborative legal documents</div>
            </div>
          </div>
          <form onSubmit={(ev) => { ev.preventDefault(); submit(); }} className="space-y-3">
            <div><label className="label">Email</label><input className="input" value={email} onChange={(e) => setEmail(e.target.value)} autoComplete="username" /></div>
            <div><label className="label">Password</label><input className="input" type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" /></div>
            <ErrorBox error={error} />
            <button className="btn btn-primary w-full" disabled={busy}>{busy ? "Signing in…" : "Sign in"}</button>
          </form>
          <p className="mt-4 text-xs text-ink-500">Each browser tab keeps its own session, so you can sign in as two different people in two tabs or browser profiles to test shared editing.</p>
        </div>
        <div className="card p-6">
          <div className="mb-3 text-sm font-semibold">Local test accounts</div>
          <div className="space-y-2">
            {DEMO.map((d) => (
              <button key={d.email} className="flex w-full items-center justify-between rounded-md border border-ink-200 px-3 py-2 text-left hover:border-brand-500 hover:bg-brand-50"
                onClick={() => submit(d.email, d.password)} disabled={busy}>
                <span><span className="block text-sm font-medium">{d.name}</span><span className="text-xs text-ink-500">{d.role}</span></span>
                <span className="text-xs text-brand-600">Sign in →</span>
              </button>
            ))}
          </div>
          <p className="mt-3 text-xs text-ink-400">Fictional demo data for the assignment. Passwords are listed in the README.</p>
        </div>
      </div>
    </div>
  );
}

export default function LoginPage() {
  return <Suspense><LoginForm /></Suspense>;
}
