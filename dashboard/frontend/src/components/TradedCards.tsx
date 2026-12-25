"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";

import { getJson, type VolumeCurrent, type VolumePeriod, type VolumeSoFar } from "@/lib/api";
import { dateTime, money, signedMoney } from "@/lib/format";
import { volumeLink } from "@/lib/volumeLink";

/** The backend keeps this figure 60 s, so asking more often only returns the same numbers. */
export const TRADED_POLL_MS = 60_000;

const CARDS: { period: VolumePeriod; label: string; none: string }[] = [
  { period: "day", label: "Traded today", none: "nothing traded yet today" },
  { period: "week", label: "Traded this week", none: "nothing traded yet this week" },
  { period: "month", label: "Traded this month", none: "nothing traded yet this month" },
];

export function tradedUrl(accountId: number | null): string {
  return accountId === null ? "/api/analytics/volume/current" : `/api/analytics/volume/current?account_id=${accountId}`;
}

const plural = (n: number, word: string) => `${n.toLocaleString("en-US")} ${word}${n === 1 ? "" : "s"}`;

type CardProps = { period: VolumePeriod; label: string; none: string; p: VolumeSoFar | null; failed: boolean; unit: string; href: string };

function Card({ period, label, none, p, failed, unit, href }: CardProps) {
  const pnlTone = p === null || p.pnl === 0 ? "text-muted" : p.pnl > 0 ? "text-success" : "text-danger";
  return (
    <Link
      href={href}
      data-testid={`traded-${period}`}
      className="block rounded-md border border-border-subtle bg-surface p-4 shadow-soft transition-colors hover:border-primary focus-visible:border-primary"
    >
      <div className="text-p2 font-semibold uppercase tracking-wide text-muted">{label}</div>
      <div className="mt-1 flex flex-wrap items-baseline gap-x-3">
        <span className="text-h3 font-bold tabular-nums">{p ? money(p.volume, unit) : "-"}</span>
        {p ? <span className={`text-p1 font-semibold tabular-nums ${pnlTone}`}>{`${signedMoney(p.pnl, unit)} P&L`}</span> : null}
      </div>
      <div className="mt-1 text-p2 text-muted">
        {p === null ? (failed ? "not available" : "Loading") : p.orders === 0 ? none : `${plural(p.orders, "order")}, ${plural(p.ladders, "ladder")}`}
      </div>
    </Link>
  );
}

/** Traded today / this week / this month for the account the Live page shows: every stake placed (first entries and
 *  every Martingale level, won or lost) with the P&L beside it, in UTC days and ISO weeks. Each card opens the
 *  Traded volume panel on Analytics for the same account and period. */
export function TradedCards({ accountId, label, enabled }: { accountId: number | null; label: string | null; enabled: boolean }) {
  const q = useQuery({
    queryKey: ["volume-current", accountId],
    queryFn: ({ signal }) => getJson<VolumeCurrent>(tradedUrl(accountId), signal),
    refetchInterval: TRADED_POLL_MS,
    enabled,
  });
  const d = q.data;
  return (
    <section aria-label="Amount traded" className="flex flex-col gap-2">
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
        {CARDS.map((c) => (
          <Card
            key={c.period}
            period={c.period}
            label={c.label}
            none={c.none}
            p={d ? d[c.period] : null}
            failed={q.isError && !d}
            unit={d?.unit ?? "$"}
            href={volumeLink(c.period, d ? d[c.period].start : null, accountId)}
          />
        ))}
      </div>
      <p className="text-p2 text-subtle">
        {q.isError && !d
          ? "Could not load the amounts traded. See Health."
          : `${label ? `${label}: amount` : "Amount"} staked, every first entry plus every Martingale level, won or lost (UTC days, weeks from Monday). Updates every minute.${d?.epoch ? ` Nothing before the fresh start of ${dateTime(d.epoch.started_at, "UTC")} UTC counts.` : ""}`}
      </p>
    </section>
  );
}
