"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { apiFetch, ApiError, getJson, type StatsEpoch, type StatsPeriod, type StatsPeriods } from "@/lib/api";
import { dateTime } from "@/lib/format";
import type { UtcRange } from "@/lib/range";

import { ConfirmDialog } from "./controls";
import { Alert, Button, Field } from "./ui";

export type PeriodAccount = number | "all" | null;

export const PERIODS_KEY = ["stats-periods"];
/** Queries whose numbers move when a fresh start is added or undone. */
const FIGURES_KEYS = [PERIODS_KEY, ["analytics"], ["analytics-volume"], ["volume-current"], ["summary"]];

export function periodsUrl(account: PeriodAccount): string {
  return account === null ? "/api/stats/periods" : `/api/stats/periods?account_id=${account}`;
}

/** The range and epoch mode a picked period reads: Current keeps the page's own range (the API cuts it at the fresh
 *  start); an archive period or All time replaces it with the period's bounds and reads every ladder. */
export function periodRange(p: StatsPeriod | null, pageRange: UtcRange): { range: UtcRange; epoch: "current" | "none" } {
  if (!p || p.kind === "current") return { range: pageRange, epoch: "current" };
  return { range: { from: p.start ?? undefined, to: p.end ?? undefined }, epoch: "none" };
}

function errText(err: unknown): string {
  if (err instanceof ApiError && err.code === "not_latest") return "Only the newest fresh start can be undone.";
  if (err instanceof ApiError && err.status === 403) return "Only the owner can do this, with a 2FA code.";
  return err instanceof Error ? err.message : "That did not work. Try again.";
}

/** Period picker (Current / each archive period / All time) and, for the owner, Start fresh stats with an optional
 *  label and Undo of the newest fresh start. Both ask for a 2FA code; neither changes any trade data. */
export function FreshStats({
  account,
  isOwner,
  value,
  onChange,
}: {
  account: PeriodAccount;
  isOwner: boolean;
  value: string;
  onChange: (p: StatsPeriod | null) => void;
}) {
  const qc = useQueryClient();
  const q = useQuery({
    queryKey: [...PERIODS_KEY, account],
    queryFn: ({ signal }) => getJson<StatsPeriods>(periodsUrl(account), signal),
  });
  const [asking, setAsking] = useState<"start" | "undo" | null>(null);
  const [label, setLabel] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const periods = q.data?.periods ?? [];
  const picked = periods.find((p) => p.key === value) ?? periods[0] ?? null;
  const undo: StatsEpoch | null = q.data?.undo ?? null;
  const scopeText = account === "all" ? "every account" : "this account";

  async function run(fn: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await fn();
      onChange(null);
      await Promise.all(FIGURES_KEYS.map((k) => qc.invalidateQueries({ queryKey: k })));
    } catch (err) {
      setError(errText(err));
    } finally {
      setBusy(false);
      setAsking(null);
    }
  }

  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-end gap-3">
        <div className="flex flex-col gap-1.5">
          <label htmlFor="stats-period" className="text-p3 text-fg">
            Stats period
          </label>
          <select
            id="stats-period"
            value={picked?.key ?? "current"}
            disabled={!periods.length}
            onChange={(e) => onChange(periods.find((p) => p.key === e.target.value) ?? null)}
            className="h-11 w-fit min-w-64 rounded-md border border-border bg-sunken px-3 text-p1 text-fg"
          >
            {periods.map((p) => (
              <option key={p.key} value={p.key}>
                {p.label}
              </option>
            ))}
          </select>
        </div>
        {isOwner ? (
          <>
            <Button variant="secondary" disabled={busy} onClick={() => setAsking("start")}>
              Start fresh stats
            </Button>
            {undo ? (
              <Button variant="secondary" disabled={busy} onClick={() => setAsking("undo")}>
                Undo fresh start
              </Button>
            ) : null}
          </>
        ) : null}
      </div>
      {q.data?.current ? (
        <p className="text-p2 text-muted" data-testid="fresh-since">
          {`Figures start at the fresh start of ${dateTime(q.data.current.started_at, "UTC")} UTC${q.data.current.label ? ` (${q.data.current.label})` : ""}. Older ladders are kept: pick an archive period or All time.`}
        </p>
      ) : null}
      {error ? <Alert>{error}</Alert> : null}
      {asking === "start" ? (
        <ConfirmDialog
          title="Start fresh stats"
          confirmLabel="Start fresh stats"
          onCancel={() => setAsking(null)}
          onConfirm={() =>
            void run(() =>
              apiFetch("/api/stats/epochs", {
                method: "POST",
                body: { account_id: account === "all" ? null : account, label: label.trim() || null },
              }),
            )
          }
        >
          <p className="mb-3">{`From now on the figures for ${scopeText} start fresh. No trade is deleted: the older numbers stay under an archive period and All time. The balance stays the real balance.`}</p>
          <Field id="fresh-label" label="Label (optional)" maxLength={80} value={label} onChange={(e) => setLabel(e.target.value)} />
        </ConfirmDialog>
      ) : null}
      {asking === "undo" && undo ? (
        <ConfirmDialog
          title="Undo fresh start"
          confirmLabel="Undo"
          onCancel={() => setAsking(null)}
          onConfirm={() => void run(() => apiFetch(`/api/stats/epochs/${undo.id}`, { method: "DELETE" }))}
        >
          {`The fresh start of ${dateTime(undo.started_at, "UTC")} UTC${undo.label ? ` (${undo.label})` : ""} is removed and its period merges back into the one before.`}
        </ConfirmDialog>
      ) : null}
    </div>
  );
}
