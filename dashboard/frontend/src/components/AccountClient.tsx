"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useState } from "react";

import { apiFetch, getJson, type SessionRow } from "@/lib/api";
import { errorText } from "@/lib/auth";
import { device, when } from "@/lib/format";

import { useMe } from "./AuthGate";
import { RecoveryCodes } from "./RecoveryCodes";
import { Alert, Button, Panel, Tag } from "./ui";

function Sessions() {
  const qc = useQueryClient();
  const router = useRouter();
  const q = useQuery({ queryKey: ["sessions"], queryFn: ({ signal }) => getJson<SessionRow[]>("/api/auth/sessions", signal) });
  const [error, setError] = useState<string | null>(null);

  async function revoke(id: string) {
    setError(null);
    try {
      await apiFetch(`/api/auth/sessions/${id}`, { method: "DELETE" });
      await qc.invalidateQueries({ queryKey: ["sessions"] });
    } catch (err) {
      setError(errorText(err));
    }
  }

  async function logoutAll() {
    if (!window.confirm("Sign out on every device, this one included?")) return;
    try {
      await apiFetch("/api/auth/logout-all", { method: "POST" });
    } finally {
      qc.clear();
      router.replace("/login");
    }
  }

  return (
    <Panel
      title="Signed-in devices"
      actions={
        <Button variant="danger" onClick={logoutAll}>
          Sign out everywhere
        </Button>
      }
    >
      {error ? <Alert>{error}</Alert> : null}
      {!q.data ? (
        <p className="text-p1 text-muted">Loading sessions</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-left text-p1">
            <thead className="text-p2 uppercase tracking-wide text-muted">
              <tr>
                <th className="py-2 pr-4">Device</th>
                <th className="py-2 pr-4">IP</th>
                <th className="py-2 pr-4">Signed in</th>
                <th className="py-2 pr-4">Last active</th>
                <th className="py-2 pr-4">Ends by</th>
                <th className="py-2" />
              </tr>
            </thead>
            <tbody>
              {q.data.map((s) => (
                <tr key={s.id} className="border-t border-border-subtle">
                  <td className="py-2 pr-4" title={s.user_agent ?? undefined}>
                    {device(s.user_agent)} {s.current ? <Tag tone="primary">This device</Tag> : null}
                  </td>
                  <td className="py-2 pr-4 font-mono text-p2">{s.ip ?? "-"}</td>
                  <td className="py-2 pr-4">{when(s.created_at)}</td>
                  <td className="py-2 pr-4">{when(s.last_seen_at)}</td>
                  <td className="py-2 pr-4">{when(s.expires_at)}</td>
                  <td className="py-2 text-right">
                    {s.current ? null : (
                      <Button variant="secondary" onClick={() => revoke(s.id)}>
                        Revoke
                      </Button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <p className="mt-3 text-p2 text-subtle">
        A session ends after 30 days without use, and always 90 days after sign-in.
      </p>
    </Panel>
  );
}

function Recovery() {
  const me = useMe();
  const qc = useQueryClient();
  const [codes, setCodes] = useState<string[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function regenerate() {
    setBusy(true);
    setError(null);
    try {
      const r = await apiFetch<{ recovery_codes: string[] }>("/api/auth/recovery-codes", { method: "POST" });
      setCodes(r.recovery_codes);
      await qc.invalidateQueries({ queryKey: ["me"] });
    } catch (err) {
      setError(errorText(err, "Could not make new codes."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Panel title="Recovery codes">
      <div className="flex flex-col gap-3">
        {error ? <Alert>{error}</Alert> : null}
        <p className="text-p1 text-muted">
          {me.data?.recovery_codes_left ?? "-"} unused codes left. New codes replace all old ones and need a fresh
          2FA code.
        </p>
        {codes ? (
          <>
            <Alert tone="warning">Save these now: they are shown only once.</Alert>
            <RecoveryCodes codes={codes} email={me.data?.email} />
          </>
        ) : (
          <div>
            <Button onClick={regenerate} disabled={busy}>
              {busy ? "Working" : "Get new recovery codes"}
            </Button>
          </div>
        )}
      </div>
    </Panel>
  );
}

export function AccountClient() {
  const me = useMe();
  return (
    <div className="flex flex-col gap-4">
      <Panel title="Account">
        <p className="text-p1">
          Signed in as <strong>{me.data?.email}</strong> ({me.data?.role}). Two-factor sign-in is on.
        </p>
      </Panel>
      <Sessions />
      <Recovery />
    </div>
  );
}
