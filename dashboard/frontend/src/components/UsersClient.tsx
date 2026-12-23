"use client";

import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { apiFetch, getJson, type InviteRow, type UserRow } from "@/lib/api";
import { errorText } from "@/lib/auth";
import { when } from "@/lib/format";
import { nextBefore, pagedUrl } from "@/lib/paging";

import { Alert, Button, Field, Panel, Tag, type Tone } from "./ui";

const INVITE_TONE: Record<InviteRow["status"], Tone> = {
  pending: "primary",
  used: "success",
  revoked: "neutral",
  expired: "warning",
};

// the server's default page size of /api/admin/invites
const INVITES_PAGE = 200;

function Invites() {
  const qc = useQueryClient();
  const q = useInfiniteQuery({
    queryKey: ["invites"],
    initialPageParam: null as number | null,
    queryFn: ({ pageParam, signal }) => getJson<InviteRow[]>(pagedUrl("/api/admin/invites", pageParam), signal),
    getNextPageParam: (last) => nextBefore(last, INVITES_PAGE, (i) => i.id),
  });
  const [email, setEmail] = useState("");
  const [link, setLink] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function create(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    setLink(null);
    try {
      const inv = await apiFetch<InviteRow>("/api/admin/invites", { method: "POST", body: { email } });
      setLink(`${window.location.origin}${inv.path}`);
      setEmail("");
      await qc.invalidateQueries({ queryKey: ["invites"] });
    } catch (err) {
      setError(errorText(err, "Could not create the invite."));
    } finally {
      setBusy(false);
    }
  }

  async function revoke(id: number) {
    try {
      await apiFetch(`/api/admin/invites/${id}`, { method: "DELETE" });
      await qc.invalidateQueries({ queryKey: ["invites"] });
    } catch (err) {
      setError(errorText(err));
    }
  }

  return (
    <Panel title="Invites">
      <div className="flex flex-col gap-4">
        <form onSubmit={create} className="flex flex-col gap-3 sm:flex-row sm:items-end">
          <div className="flex-1">
            <Field id="invite-email" label="Email to invite" type="email" value={email} onChange={(e) => setEmail(e.target.value)} />
          </div>
          <Button type="submit" disabled={busy || !email}>
            {busy ? "Creating" : "Create invite"}
          </Button>
        </form>
        {error ? <Alert>{error}</Alert> : null}
        {link ? (
          <Alert tone="success">
            Send this link to them. It works once, for 7 days, and is not shown again:
            <code className="mt-1 block break-all font-mono text-p2 text-fg">{link}</code>
          </Alert>
        ) : null}
        <table className="w-full text-left text-p1">
          <thead className="text-p2 uppercase tracking-wide text-muted">
            <tr>
              <th className="py-2 pr-4">Email</th>
              <th className="py-2 pr-4">Status</th>
              <th className="py-2 pr-4">Expires</th>
              <th className="py-2" />
            </tr>
          </thead>
          <tbody>
            {(q.data?.pages.flat() ?? []).map((i) => (
              <tr key={i.id} className="border-t border-border-subtle">
                <td className="py-2 pr-4">{i.email}</td>
                <td className="py-2 pr-4">
                  <Tag tone={INVITE_TONE[i.status]}>{i.status}</Tag>
                </td>
                <td className="py-2 pr-4">{when(i.expires_at)}</td>
                <td className="py-2 text-right">
                  {i.status === "pending" ? (
                    <Button variant="secondary" onClick={() => revoke(i.id)}>
                      Revoke
                    </Button>
                  ) : null}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {q.isSuccess && (q.data?.pages[0]?.length ?? 0) === 0 ? <p className="text-p1 text-muted">No invites yet.</p> : null}
        {q.hasNextPage ? (
          <div>
            <Button variant="secondary" onClick={() => void q.fetchNextPage()} disabled={q.isFetchingNextPage}>
              Load older invites
            </Button>
          </div>
        ) : null}
      </div>
    </Panel>
  );
}

function Users() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["users"], queryFn: ({ signal }) => getJson<UserRow[]>("/api/admin/users", signal) });
  const [error, setError] = useState<string | null>(null);

  async function toggle(u: UserRow) {
    if (!u.disabled && !window.confirm(`Disable ${u.email}? They are signed out everywhere at once.`)) return;
    setError(null);
    try {
      await apiFetch(`/api/admin/users/${u.id}/${u.disabled ? "enable" : "disable"}`, { method: "POST" });
      await qc.invalidateQueries({ queryKey: ["users"] });
    } catch (err) {
      setError(errorText(err));
    }
  }

  return (
    <Panel title="Users">
      {error ? <Alert>{error}</Alert> : null}
      <table className="w-full text-left text-p1">
        <thead className="text-p2 uppercase tracking-wide text-muted">
          <tr>
            <th className="py-2 pr-4">Email</th>
            <th className="py-2 pr-4">Role</th>
            <th className="py-2 pr-4">2FA</th>
            <th className="py-2 pr-4">Sessions</th>
            <th className="py-2 pr-4">Status</th>
            <th className="py-2" />
          </tr>
        </thead>
        <tbody>
          {(q.data ?? []).map((u) => (
            <tr key={u.id} className="border-t border-border-subtle">
              <td className="py-2 pr-4">{u.email}</td>
              <td className="py-2 pr-4">{u.role}</td>
              <td className="py-2 pr-4">{u.two_factor ? <Tag tone="success">On</Tag> : <Tag tone="warning">Not set up</Tag>}</td>
              <td className="py-2 pr-4">{u.active_sessions}</td>
              <td className="py-2 pr-4">{u.disabled ? <Tag tone="danger">Disabled</Tag> : <Tag tone="success">Active</Tag>}</td>
              <td className="py-2 text-right">
                {u.role === "owner" ? null : (
                  <Button variant={u.disabled ? "secondary" : "danger"} onClick={() => toggle(u)}>
                    {u.disabled ? "Enable" : "Disable"}
                  </Button>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </Panel>
  );
}

export function UsersClient() {
  return (
    <div className="flex flex-col gap-4">
      <Users />
      <Invites />
    </div>
  );
}
