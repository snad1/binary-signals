"use client";

import { useInfiniteQuery } from "@tanstack/react-query";
import { useState } from "react";

import { getJson, type AuditRow } from "@/lib/api";
import { device, when } from "@/lib/format";

import { Button, Panel } from "./ui";

const PAGE = 100;

const ACTIONS = [
  "login_success",
  "login_failure",
  "login_locked",
  "2fa_enrolled",
  "recovery_code_used",
  "recovery_codes_regenerated",
  "step_up",
  "step_up_failure",
  "invite_created",
  "invite_used",
  "invite_revoked",
  "user_disabled",
  "user_enabled",
  "session_revoked",
  "logout",
  "logout_all",
  "owner_created",
];

function detailText(d: Record<string, unknown>): string {
  return Object.entries(d)
    .map(([k, v]) => `${k}: ${String(v)}`)
    .join(", ");
}

export function AuditClient() {
  const [action, setAction] = useState("");
  const q = useInfiniteQuery({
    queryKey: ["audit", action],
    initialPageParam: null as number | null,
    queryFn: ({ pageParam, signal }) => {
      const p = new URLSearchParams({ limit: String(PAGE) });
      if (pageParam) p.set("before", String(pageParam));
      if (action) p.set("action", action);
      return getJson<AuditRow[]>(`/api/admin/audit?${p}`, signal);
    },
    getNextPageParam: (last) => (last.length === PAGE ? last[last.length - 1].id : null),
  });
  const rows = q.data?.pages.flat() ?? [];

  return (
    <Panel
      title="Audit log"
      actions={
        <select
          aria-label="Filter by action"
          value={action}
          onChange={(e) => setAction(e.target.value)}
          className="h-9 rounded-sm border border-border bg-sunken px-2 text-p1"
        >
          <option value="">All actions</option>
          {ACTIONS.map((a) => (
            <option key={a} value={a}>
              {a}
            </option>
          ))}
        </select>
      }
    >
      <div className="overflow-x-auto">
        <table className="w-full text-left text-p1">
          <thead className="text-p2 uppercase tracking-wide text-muted">
            <tr>
              <th className="py-2 pr-4">When</th>
              <th className="py-2 pr-4">Action</th>
              <th className="py-2 pr-4">User</th>
              <th className="py-2 pr-4">IP</th>
              <th className="py-2 pr-4">Device</th>
              <th className="py-2">Detail</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.id} className="border-t border-border-subtle align-top">
                <td className="py-2 pr-4 whitespace-nowrap">{when(r.at)}</td>
                <td className="py-2 pr-4 font-mono text-p2">{r.action}</td>
                <td className="py-2 pr-4">{r.email ?? "-"}</td>
                <td className="py-2 pr-4 font-mono text-p2">{r.ip ?? "-"}</td>
                <td className="py-2 pr-4" title={r.user_agent ?? undefined}>
                  {r.user_agent ? device(r.user_agent) : "-"}
                </td>
                <td className="py-2 text-p2 text-muted">{detailText(r.detail)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {q.isPending ? <p className="text-p1 text-muted">Loading the log</p> : null}
      {q.hasNextPage ? (
        <div className="mt-3">
          <Button variant="secondary" onClick={() => q.fetchNextPage()} disabled={q.isFetchingNextPage}>
            Load older entries
          </Button>
        </div>
      ) : null}
    </Panel>
  );
}
