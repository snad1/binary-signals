"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import type { Volume, VolumeGroup, VolumePeriod, VolumeRow } from "@/lib/api";
import { getJson } from "@/lib/api";
import { level, money as fmtMoney, pct, signedMoney as fmtSigned } from "@/lib/format";
import { pageLabel } from "@/lib/paging";
import { TRADED_ANCHOR } from "@/lib/volumeLink";

import { Button, Panel } from "./ui";

export const VOLUME_PAGE = 31;

const th = "px-3 py-2 text-left text-p2 font-semibold uppercase tracking-wide text-muted";
const td = "px-3 py-2 text-p1";
const num = `${td} text-right tabular-nums`;
const pnlCls = (x: number) => (x < 0 ? "text-danger" : x > 0 ? "text-success" : "");

const PERIODS: { key: VolumePeriod; label: string }[] = [
  { key: "day", label: "Per day" },
  { key: "week", label: "Per week (ISO, Monday first)" },
  { key: "month", label: "Per month" },
];

/** The volume API/CSV URL: the page's own range/account/tz query (from analyticsUrl) plus period, group, paging. */
export function volumeUrl(base: string, period: VolumePeriod, group: VolumeGroup, offset?: number): string {
  const [path, query = ""] = base.split("?");
  const q = new URLSearchParams(query);
  q.set("period", period);
  q.set("group", group);
  if (offset !== undefined) {
    q.set("limit", String(VOLUME_PAGE));
    q.set("offset", String(offset));
  }
  return `${path}?${q}`;
}

function Cells({ r, money, signedMoney }: { r: VolumeRow; money: (x: number | null) => string; signedMoney: (x: number | null) => string }) {
  return (
    <>
      <td className={num}>{money(r.volume)}</td>
      <td className={num}>{r.orders}</td>
      <td className={num}>{r.ladders}</td>
      <td className={num}>{r.won}</td>
      <td className={num}>{r.full_loss}</td>
      <td className={num}>{r.stopped}</td>
      <td className={`${num} ${pnlCls(r.pnl)}`}>{signedMoney(r.pnl)}</td>
      <td className={`${num} ${r.return_pct === null ? "" : pnlCls(r.return_pct)}`}>{pct(r.return_pct, 1)}</td>
      <td className={num}>{money(r.avg_ladder_volume)}</td>
      <td className={num}>{money(r.max_ladder_volume)}</td>
      <td className={num}>{money(r.biggest_stake)}</td>
      <td className={num}>{level(r.deepest_level)}</td>
    </>
  );
}

/** Traded volume: the stakes the bot placed (every Martingale level) per day, week or month, overall, per channel or
 *  per account, with P&L and the return on that volume. `apiBase()` (called at fetch time, so a rolling range ends
 *  now) and `csvBase` carry the page's range, account and time zone; `rangeKey` names that choice for caching and
 *  sends the table back to its first page when it changes. */
export function VolumePanel({
  apiBase,
  csvBase,
  rangeKey,
  allAccounts,
  tz,
  initialPeriod = "day",
}: {
  apiBase: () => string;
  csvBase: string;
  rangeKey: string;
  allAccounts: boolean;
  tz: string;
  initialPeriod?: VolumePeriod;
}) {
  const [period, setPeriod] = useState<VolumePeriod>(initialPeriod);
  const anchor = useRef<HTMLDivElement>(null);
  useEffect(() => {
    // the panel mounts after the account list loads, too late for the browser's own jump to the Live page's link
    if (window.location.hash === `#${TRADED_ANCHOR}`) anchor.current?.scrollIntoView?.({ block: "start" });
  }, []);
  const [groupPick, setGroup] = useState<VolumeGroup>("total");
  const [page, setPage] = useState({ key: "", offset: 0 });
  const group: VolumeGroup = groupPick === "account" && !allAccounts ? "total" : groupPick;
  const pageKey = `${rangeKey}|${period}|${group}`;
  const offset = page.key === pageKey ? page.offset : 0;
  const q = useQuery({
    queryKey: ["analytics-volume", rangeKey, period, group, offset],
    queryFn: ({ signal }) => getJson<Volume>(volumeUrl(apiBase(), period, group, offset), signal),
    refetchInterval: 60_000,
    placeholderData: keepPreviousData,
  });
  const d = q.data;
  const unit = d?.unit ?? "$";
  const money = (x: number | null) => fmtMoney(x, unit);
  const signedMoney = (x: number | null) => fmtSigned(x, unit);
  const go = (o: number) => setPage({ key: pageKey, offset: Math.max(0, o) });
  const groupLabel = group === "channel" ? "Channel" : group === "account" ? "Account" : null;

  return (
    <div id={TRADED_ANCHOR} ref={anchor} className="scroll-mt-4">
    <Panel
      title={`Traded volume (${tz})`}
      actions={
        <a className="text-p1 text-primary-3 underline-offset-2 hover:underline" href={volumeUrl(csvBase, period, group)} download>
          Export volume (CSV)
        </a>
      }
    >
      <p className="mb-3 text-p2 text-muted">
        Volume = the stakes of every order placed, all Martingale levels added up. A ladder counts on the day of its entry; one that never placed an order adds nothing.
        Return = P&amp;L as a share of the volume. Biggest ladder = the most staked in one ladder, the Martingale exposure.
      </p>
      <div className="mb-3 flex flex-wrap items-end gap-3">
        <label className="flex flex-col gap-1 text-p3">
          Period
          <select
            aria-label="Volume period"
            value={period}
            onChange={(e) => setPeriod(e.target.value as VolumePeriod)}
            className="h-9 rounded-sm border border-border bg-sunken px-2 text-p1"
          >
            {PERIODS.map((p) => (
              <option key={p.key} value={p.key}>
                {p.label}
              </option>
            ))}
          </select>
        </label>
        <label className="flex flex-col gap-1 text-p3">
          Split
          <select
            aria-label="Volume split"
            value={group}
            onChange={(e) => setGroup(e.target.value as VolumeGroup)}
            className="h-9 rounded-sm border border-border bg-sunken px-2 text-p1"
          >
            <option value="total">All channels together</option>
            <option value="channel">Each channel</option>
            {allAccounts ? <option value="account">Each account</option> : null}
          </select>
        </label>
      </div>
      {q.isError ? <p className="text-p1 text-danger">Could not load the volume. See Health.</p> : null}
      {!d && q.isPending ? <p className="text-p1 text-muted">Loading the volume</p> : null}
      {d && d.total_rows === 0 ? <p className="text-p1 text-muted">Nothing was traded in this range.</p> : null}
      {d && d.total_rows > 0 ? (
        <div className={q.isFetching ? "opacity-80 transition-opacity" : undefined}>
          <div className="overflow-x-auto">
            <table className="w-full min-w-[1100px]" aria-label="Traded volume">
              <thead>
                <tr className="border-b border-border-subtle">
                  <th className={th}>Period</th>
                  {groupLabel ? <th className={th}>{groupLabel}</th> : null}
                  <th className={`${th} text-right`}>Volume</th>
                  <th className={`${th} text-right`}>Orders</th>
                  <th className={`${th} text-right`}>Ladders</th>
                  <th className={`${th} text-right`}>Won</th>
                  <th className={`${th} text-right`}>Lost all</th>
                  <th className={`${th} text-right`}>Stopped</th>
                  <th className={`${th} text-right`}>P&amp;L</th>
                  <th className={`${th} text-right`}>Return</th>
                  <th className={`${th} text-right`}>Avg ladder</th>
                  <th className={`${th} text-right`}>Biggest ladder</th>
                  <th className={`${th} text-right`}>Biggest stake</th>
                  <th className={`${th} text-right`}>Deepest</th>
                </tr>
              </thead>
              <tbody>
                {d.rows.map((r) => (
                  <tr key={`${r.period}-${r.key}`} className="border-b border-border-subtle">
                    <td className={`${td} font-mono text-p2`}>{r.period}</td>
                    {groupLabel ? <td className={`${td} font-semibold`}>{r.label}</td> : null}
                    <Cells r={r} money={money} signedMoney={signedMoney} />
                  </tr>
                ))}
              </tbody>
              <tfoot>
                <tr className="border-t-2 border-border font-semibold" data-testid="volume-totals">
                  <td className={td}>{`Total (${d.periods} ${d.period}${d.periods === 1 ? "" : "s"})`}</td>
                  {groupLabel ? <td className={td} /> : null}
                  <Cells r={d.totals} money={money} signedMoney={signedMoney} />
                </tr>
              </tfoot>
            </table>
          </div>
          <div className="mt-3 flex flex-wrap items-center gap-3 text-p2 text-muted">
            <span>{pageLabel(d.offset, d.rows.length, d.total_rows)}</span>
            <Button variant="secondary" onClick={() => go(offset - VOLUME_PAGE)} disabled={offset === 0}>
              Newer
            </Button>
            <Button variant="secondary" onClick={() => go(offset + VOLUME_PAGE)} disabled={offset + VOLUME_PAGE >= d.total_rows}>
              Older
            </Button>
          </div>
        </div>
      ) : null}
    </Panel>
    </div>
  );
}
