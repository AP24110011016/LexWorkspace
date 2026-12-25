"use client";
import { useParams, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { api, getToken, setSession } from "@/lib/api";
import { ErrorBox, Loading } from "@/components/ui";

type Info = { email: string; role: string; matter: { code: string; name: string }; firm: string; existing_user: boolean; expires_at: string };

export default function InvitePage() {
  const { token } = useParams<{ token: string }>();
  const router = useRouter();
  const [info, setInfo] = useState<Info | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api<Info>(`/api/invitations/${token}`).then(setInfo).catch((e) => setError(e.message));
  }, [token]);

  const accept = async () => {
    setBusy(true);
    setError(null);
    try {
      const r = await api<{ access_token: string; user: { id: string; name: string; email: string }; matter_id: string }>(
        `/api/invitations/${token}/accept`, { method: "POST", json: info?.existing_user ? {} : { name, password } });
      setSession(r.access_token, r.user);
      router.replace(`/matters/${r.matter_id}`);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex min-h-screen items-center justify-center p-6">
      <div className="card w-full max-w-md p-6">
        <h1 className="mb-1 text-lg font-semibold">Case invitation</h1>
        {!info && !error && <Loading />}
        <ErrorBox error={error} />
        {info && (
          <div className="space-y-3">
            <p className="text-sm text-ink-700"><b>{info.firm}</b> invited <b>{info.email}</b> to case <b>{info.matter.code}</b> ({info.matter.name}) as <b>{info.role.replace("_", " ")}</b>.</p>
            <p className="text-xs text-ink-500">This link works once and expires {new Date(info.expires_at).toLocaleString()}.</p>
            {info.existing_user ? (
              <p className="text-sm text-ink-600">{getToken() ? "You are signed in — accept to join the case." : "Sign in as this account first, then open the link again."}</p>
            ) : (
              <>
                <div><label className="label">Your name</label><input className="input" value={name} onChange={(e) => setName(e.target.value)} /></div>
                <div><label className="label">Choose a password (min. 10 characters)</label><input className="input" type="password" value={password} onChange={(e) => setPassword(e.target.value)} /></div>
              </>
            )}
            <button className="btn btn-primary w-full" disabled={busy || (!info.existing_user && (!name || password.length < 10))} onClick={accept}>Accept invitation</button>
          </div>
        )}
      </div>
    </div>
  );
}
