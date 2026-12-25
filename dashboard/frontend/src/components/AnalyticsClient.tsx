"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useState, useSyncExternalStore } from "react";

import type { Analytics, AnalyticsInstant, AnalyticsReverse, AssetRow, Claims, ClaimsChannel, FeatureTable, PoAccount, RateRow, StatsPeriod } from "@/lib/api";
import { ApiError, getJson } from "@/lib/api";
import { dateTime, level, money as fmtMoney, pct, signedMoney as fmtSigned } from "@/lib/format";
import { browserTimeZone, offsetLabel, presetRange, rangeQuery, type UtcRange } from "@/lib/range";
import { parseVolumeLink } from "@/lib/volumeLink";

import { useMe } from "./AuthGate";
import { BalanceChart, Bars, HBars, RateBars } from "./charts";
import { FreshStats, periodRange } from "./FreshStats";
import { RangePicker, type RangeState, useMinuteClock } from "./RangePicker";
import { SummaryView } from "./SummaryView";
import { Panel, Tag } from "./ui";
import { VolumePanel } from "./VolumePanel";

const noop = () => () => {};
export const NO_ACCOUNTS = "Add a Pocket Option account to see its bot figures here.";
export type AccountChoice = number | "all" | null;
type RangePick = Omit<RangeState, "tz"> & { tz: string | null };

const th = "px-3 py-2 text-left text-p2 font-semibold uppercase tracking-wide text-muted";
const td = "px-3 py-2 text-p1";
const num = `${td} text-right tabular-nums`;
const pnlCls = (x: number) => (x < 0 ? "text-danger" : x > 0 ? "text-success" : "");

/** API URL with the range, the account (a number or "all") and, when not UTC, the time zone. */
export function analyticsUrl(path: string, r: UtcRange, account: AccountChoice, tz?: string, epoch: "current" | "none" = "current"): string {
  const q = new URLSearchParams(rangeQuery(r).replace(/^\?/, ""));
  if (account !== null) q.set("account_id", String(account));
  if (tz && tz !== "UTC") q.set("tz", tz);
  if (epoch === "none") q.set("epoch", "none");
  const s = q.toString();
  return s ? `${path}?${s}` : path;
}

/** The UTC range a request reads right now: the page range, or the picked stats period's bounds. */
function rangeNow(range: RangePick, tz: string, period: StatsPeriod | null, at: number = Date.now()): UtcRange {
  return periodRange(period, presetRange(range.preset, at, tz, { from: range.customFrom, to: range.customTo })).range;
}

function errorText(err: unknown): string {
  if (err instanceof ApiError && err.status === 403) return NO_ACCOUNTS;
  if (err instanceof ApiError && err.status === 422) return "Check the dates: From must be before To.";
  if (err instanceof ApiError && err.status === 503) return "The data is not readable right now. See Health.";
  return "Could not load the numbers. See Health for what is down.";
}

function interval(lo: number | null, hi: number | null): string {
  return lo === null || hi === null ? "-" : `${pct(lo)}-${pct(hi)}`;
}

/** Analytics: every number of the retired 07:00 report for any range, per account (the owner also an
 *  all-accounts total), with charts, per-asset rows, skip reasons, signal features against outcome, CSV export and
 *  the channels' own claims. */
export function AnalyticsClient() {
  const me = useMe();
  const isOwner = me.data?.role === "owner";
  const localTz = useSyncExternalStore(noop, browserTimeZone, () => "UTC");
  const link = parseVolumeLink(useSyncExternalStore(noop, () => window.location.search, () => ""));
  // a link from the Live page's traded cards opens on that period's range (UTC, like the cards) and account
  const [rangePick, setRange] = useState<RangePick | null>(null);
  const range: RangePick = rangePick ?? { preset: link?.from ? "custom" : "7d", tz: "UTC", customFrom: link?.from ?? "", customTo: "" };
  const [accountPick, setAccount] = useState<AccountChoice | undefined>(undefined);
  const account = accountPick === undefined ? (link?.account ?? null) : accountPick;
  const tz = range.tz ?? localTz;

  const accounts = useQuery({
    queryKey: ["analytics-accounts"],
    queryFn: ({ signal }) => getJson<PoAccount[]>("/api/po-accounts", signal),
    enabled: Boolean(me.data),
  });
  const list = accounts.data ?? [];
  const canTotal = isOwner || list.length > 1;
  const chosen: AccountChoice =
    account === "all" && canTotal ? "all" : (list.find((a) => a.id === account)?.id ?? list[0]?.id ?? null);
  const nowMs = useMinuteClock();
  // the stats period: Current (default) cuts the range at the newest fresh start; an archive period or All time
  // replaces the range with its own bounds and reads every ladder
  const [periodPick, setPeriod] = useState<{ account: AccountChoice; p: StatsPeriod } | null>(null);
  const period = periodPick && periodPick.account === chosen ? periodPick.p : null;
  const periodKey = period?.key ?? "current";
  const utc = (at?: number) => rangeNow(range, tz, period, at);
  const epoch = periodRange(period, {}).epoch;

  const data = useQuery({
    queryKey: ["analytics", chosen, range.preset, tz, range.customFrom, range.customTo, periodKey],
    queryFn: ({ signal }) => getJson<Analytics>(analyticsUrl("/api/analytics", utc(), chosen, tz, epoch), signal),
    refetchInterval: 60_000,
    placeholderData: keepPreviousData,
    enabled: accounts.isSuccess && (chosen !== null || isOwner),
  });
  const claims = useQuery({
    queryKey: ["analytics-claims", range.preset, tz, range.customFrom, range.customTo, periodKey],
    queryFn: ({ signal }) => getJson<Claims>(analyticsUrl("/api/analytics/claims", utc(), null), signal),
    refetchInterval: 60_000,
    placeholderData: keepPreviousData,
    enabled: Boolean(me.data),
  });

  if (accounts.isSuccess && list.length === 0 && !isOwner)
    return (
      <div role="alert" className="rounded-md border border-warning-strong bg-warning-bg px-4 py-3 text-p1 text-warning">
        {NO_ACCOUNTS}
      </div>
    );

  const exportHref = (kind: "ladders" | "orders") =>
    analyticsUrl(`/api/analytics/export/${kind}.csv`, utc(nowMs), chosen, undefined, epoch);

  return (
    <div className="flex flex-col gap-5">
      <div className="flex flex-wrap items-end gap-4">
        {list.length ? (
          <div className="flex flex-col gap-1.5">
            <label htmlFor="analytics-account" className="text-p3 text-fg">
              Account
            </label>
            <select
              id="analytics-account"
              value={chosen ?? ""}
              onChange={(e) => setAccount(e.target.value === "all" ? "all" : Number(e.target.value))}
              className="h-11 w-fit min-w-64 rounded-md border border-border bg-sunken px-3 text-p1 text-fg"
            >
              {list.map((a) => (
                <option key={a.id} value={a.id}>
                  {`${a.label} (${a.kind.toUpperCase()}${isOwner ? `, ${a.user_email}` : ""})`}
                </option>
              ))}
              {canTotal ? <option value="all">All accounts (total)</option> : null}
            </select>
          </div>
        ) : null}
        <div className="flex gap-3 text-p1">
          <a className="text-primary-3 underline-offset-2 hover:underline" href={exportHref("ladders")} download>
            Export ladders (CSV)
          </a>
          <a className="text-primary-3 underline-offset-2 hover:underline" href={exportHref("orders")} download>
            Export orders (CSV)
          </a>
        </div>
      </div>
      {accounts.isSuccess && (chosen !== null || isOwner) ? (
        <FreshStats account={chosen} isOwner={isOwner} value={periodKey} onChange={(p) => setPeriod(p && p.kind !== "current" ? { account: chosen, p } : null)} />
      ) : null}
      {period ? (
        <p className="text-p2 text-muted" data-testid="period-note">{`Showing ${period.label}. Pick Current to use the date range again.`}</p>
      ) : (
        <RangePicker value={{ ...range, tz }} localTz={localTz} onChange={(next) => setRange(next)} />
      )}
      <p className="text-p2 text-muted">
        Times and days in {tz === "UTC" ? "UTC" : `${tz} (${offsetLabel(tz, nowMs)})`}. The 07:00 report used UTC.
      </p>
      {data.isError ? (
        <div role="alert" className="rounded-md border border-danger-strong bg-danger-bg px-4 py-3 text-p1 text-danger">
          {errorText(data.error)}
        </div>
      ) : null}
      {data.data ? (
        <div className={data.isFetching ? "opacity-80 transition-opacity" : undefined}>
          <AnalyticsView data={data.data} tz={tz} />
        </div>
      ) : data.isPending && data.fetchStatus !== "idle" ? (
        <p className="rounded-md border border-border-subtle bg-surface p-4 text-p1 text-muted">Loading the numbers</p>
      ) : null}
      {accounts.isSuccess && (chosen !== null || isOwner) ? (
        <VolumePanel
          apiBase={() => analyticsUrl("/api/analytics/volume", utc(), chosen, tz, epoch)}
          csvBase={analyticsUrl("/api/analytics/export/volume.csv", utc(nowMs), chosen, tz, epoch)}
          rangeKey={JSON.stringify([chosen, range.preset, tz, range.customFrom, range.customTo, periodKey])}
          allAccounts={chosen === "all"}
          tz={tz}
          initialPeriod={link?.period}
        />
      ) : null}
      {claims.data ? <ClaimsView data={claims.data} /> : null}
      {claims.isError ? (
        <p className="text-p1 text-muted">The channels&apos; claims could not be loaded. See Health.</p>
      ) : null}
    </div>
  );
}

function topBottom(assets: AssetRow[], n = 10): AssetRow[] {
  if (assets.length <= 2 * n) return assets;
  return [...assets.slice(0, n), ...assets.slice(-n)];
}

/** Money formatters in the account's unit: "T" for a tournament dry run, "$" otherwise. */
function fmt(unit: string | undefined) {
  const u = unit ?? "$";
  return {
    money: (x: number | null | undefined) => fmtMoney(x, u),
    signedMoney: (x: number | null | undefined) => fmtSigned(x, u),
  };
}

/** Everything /api/analytics returns, as cards, charts and tables. */
export function AnalyticsView({ data, tz }: { data: Analytics; tz: string }) {
  const s = data.summary;
  const unit = data.unit ?? "$";
  const { money } = fmt(unit);
  const payout = data.features.find((f) => f.key === "payout")?.rows ?? [];
  const hours = data.features.find((f) => f.key === "hour")?.rows ?? [];
  return (
    <div className="flex flex-col gap-5">
      {data.kind === "tournament" ? (
        <div role="note" className="rounded-md border border-warning-strong bg-warning-bg px-4 py-3 text-p1 text-warning">
          Tournament dry run, in tournament units (T): what the tournament would have traded on the demo account&apos;s
          own ladders and results. Nothing here was sent to Pocket Option, and it is never added to the demo total.
        </div>
      ) : null}
      {data.unavailable.length ? (
        <div role="alert" className="rounded-md border border-warning-strong bg-warning-bg px-4 py-3 text-p1 text-warning">
          {`Not readable right now, left out of the total: account ${data.unavailable.join(", ")}.`}
        </div>
      ) : null}
      {data.accounts ? <AccountsTable data={data} /> : null}
      <SummaryView data={s} tz={tz} dayZone={data.tz} unit={unit} />

      <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
        <Panel title="Balance and drawdown">
          <BalanceChart
            points={data.balance_curve}
            unit={unit}
            label={`Balance after each settled order; red = drop from the high (biggest ${money(s.biggest_drop)})`}
          />
        </Panel>
        <Panel title={`P&L per day (${data.tz})`}>
          <Bars
            label="Profit or loss of the ladders that started that day"
            format={fmt(unit).signedMoney}
            bars={s.per_day.map((d) => ({ label: d.date.slice(5), value: d.pnl, hint: `${d.ladders} ladders` }))}
          />
        </Panel>
        <Panel title="Won at level">
          <Bars
            label="Won ladders by the level that won (direct = first entry)"
            signed={false}
            format={(v) => String(v)}
            bars={s.wins_per_level.map((w) => ({ label: w.label, value: w.count }))}
          />
        </Panel>
        <Panel title="P&L by channel">
          <HBars unit={unit} label="Profit or loss per source" bars={s.channels.map((c) => ({ label: c.name, value: c.pnl }))} />
        </Panel>
        <Panel title="First entry right, by payout">
          <RateBars rows={payout} label="Bar = win rate, line = 95% interval, yellow tick = break-even at that payout" />
        </Panel>
        <Panel title={`First entry right, by hour (${data.tz})`}>
          <RateBars rows={hours} label={`Greyed = fewer than ${data.min_n} first entries`} />
        </Panel>
      </div>

      <Panel title="P&L by asset (best and worst 10)">
        <HBars unit={unit} label="Profit or loss per Pocket Option asset" bars={topBottom(data.assets).map((a) => ({ label: a.asset, value: a.pnl }))} />
      </Panel>

      <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
        <SkipsPanel data={data} />
        <StoppedPanel data={data} tz={tz} />
      </div>

      <AssetsTable assets={data.assets} unit={unit} />
      {data.reverse ? <ReversePanel reverse={data.reverse} minN={data.min_n} unit={unit} /> : null}
      {data.instant ? <InstantPanel instant={data.instant} minN={data.min_n} unit={unit} /> : null}
      <FeatureTables tables={data.features} minN={data.min_n} total={data.first_entries} />
    </div>
  );
}

function rateCell(r: RateRow): string {
  return r.n ? `${pct(r.rate)} (${interval(r.ci_low, r.ci_high)})` : "-";
}

function seconds(s: number | null): string {
  if (s === null) return "-";
  const r = Math.round(s);
  return `${r > 0 ? "+" : ""}${r} s`;
}

/** Channel Instant entry: ladders whose first order waited for the entry time vs went in as soon as the signal
 *  arrived, with the report's figures and how far from the scheduled time the first order went in. */
export function InstantPanel({ instant, minN, unit }: { instant: AnalyticsInstant; minN: number; unit: string }) {
  const { signedMoney } = fmt(unit);
  return (
    <Panel title="Instant entry vs at the entry time">
      <p className="mb-3 text-p2 text-muted">
        {`A channel switched to Instant entry gets its first order as soon as the signal arrives. "From schedule" is the average time between the entry time the normal rule gives and the first order (negative = earlier). Rows with fewer than ${minN} entries are greyed.`}
      </p>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[640px]" aria-label="Instant vs scheduled">
          <thead>
            <tr className="border-b border-border-subtle">
              <th className={th}>First order</th>
              <th className={`${th} text-right`}>Ladders</th>
              <th className={`${th} text-right`}>Won</th>
              <th className={`${th} text-right`}>Lost all</th>
              <th className={`${th} text-right`}>P&amp;L</th>
              <th className={`${th} text-right`}>First entry (95%)</th>
              <th className={`${th} text-right`}>Break-even</th>
              <th className={`${th} text-right`}>From schedule</th>
            </tr>
          </thead>
          <tbody>
            {instant.groups.map((g) => (
              <tr key={g.key} className={`border-b border-border-subtle last:border-0 ${g.first_entry.n < minN ? "text-subtle" : ""}`}>
                <td className={`${td} font-semibold`}>{g.label}</td>
                <td className={num}>{g.ladders}</td>
                <td className={num}>{g.won}</td>
                <td className={num}>{g.full_loss}</td>
                <td className={`${num} ${pnlCls(g.pnl)}`}>{signedMoney(g.pnl)}</td>
                <td className={num}>
                  {g.first_entry.n ? `${pct(g.first_entry.rate)} of ${g.first_entry.n} (${interval(g.first_entry.ci_low, g.first_entry.ci_high)})` : "-"}
                </td>
                <td className={num}>{pct(g.first_entry.break_even)}</td>
                <td className={num}>{seconds(g.avg_schedule_to_place_s)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Panel>
  );
}

/** Channel Reverse: ladders traded as posted vs reversed with the report's figures, and the shadow comparison of
 *  every channel's first entries judged as posted and as the opposite direction (from recorded outcomes only). */
export function ReversePanel({ reverse, minN, unit }: { reverse: AnalyticsReverse; minN: number; unit: string }) {
  const { signedMoney } = fmt(unit);
  return (
    <Panel title="Reverse: as posted vs opposite">
      <p className="mb-3 text-p2 text-muted">
        {`A channel switched to Reverse is traded the opposite way (PUT becomes CALL). First entry = the first order of each ladder; ties count on neither side. Rows with fewer than ${minN} entries are greyed: compare them after two or three weeks.`}
      </p>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[640px]" aria-label="Reversed vs as posted">
          <thead>
            <tr className="border-b border-border-subtle">
              <th className={th}>Traded</th>
              <th className={`${th} text-right`}>Ladders</th>
              <th className={`${th} text-right`}>Won</th>
              <th className={`${th} text-right`}>Lost all</th>
              <th className={`${th} text-right`}>P&amp;L</th>
              <th className={`${th} text-right`}>First entry (95%)</th>
              <th className={`${th} text-right`}>Break-even</th>
            </tr>
          </thead>
          <tbody>
            {reverse.groups.map((g) => (
              <tr key={g.key} className={`border-b border-border-subtle last:border-0 ${g.first_entry.n < minN ? "text-subtle" : ""}`}>
                <td className={`${td} font-semibold`}>{g.label}</td>
                <td className={num}>{g.ladders}</td>
                <td className={num}>{g.won}</td>
                <td className={num}>{g.full_loss}</td>
                <td className={`${num} ${pnlCls(g.pnl)}`}>{signedMoney(g.pnl)}</td>
                <td className={num}>
                  {g.first_entry.n ? `${pct(g.first_entry.rate)} of ${g.first_entry.n} (${interval(g.first_entry.ci_low, g.first_entry.ci_high)})` : "-"}
                </td>
                <td className={num}>{pct(g.first_entry.break_even)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <h3 className="mb-1 mt-4 text-p1 font-semibold">Shadow: what the opposite direction would have scored</h3>
      <p className="mb-2 text-p2 text-muted">
        Every channel, switched or not: each settled first entry judged as posted and as the opposite (a win as posted is a loss the other way). No extra trades.
      </p>
      {reverse.shadow.length ? (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[640px]" aria-label="Shadow comparison">
            <thead>
              <tr className="border-b border-border-subtle">
                <th className={th}>Channel</th>
                <th className={`${th} text-right`}>n</th>
                <th className={`${th} text-right`}>Reversed</th>
                <th className={`${th} text-right`}>As posted (95%)</th>
                <th className={`${th} text-right`}>Opposite (95%)</th>
                <th className={`${th} text-right`}>Break-even</th>
              </tr>
            </thead>
            <tbody>
              {reverse.shadow.map((r) => (
                <tr key={r.all ? "*all" : r.channel} className={`border-b border-border-subtle last:border-0 ${r.as_posted.small ? "text-subtle" : ""}`}>
                  <td className={`${td} ${r.all ? "font-semibold" : ""}`}>
                    {r.channel} {r.as_posted.small ? <Tag>too small</Tag> : null}
                  </td>
                  <td className={num}>{r.n}</td>
                  <td className={num}>{r.reversed_n}</td>
                  <td className={num}>{rateCell(r.as_posted)}</td>
                  <td className={num}>{rateCell(r.opposite)}</td>
                  <td className={num}>{pct(r.as_posted.break_even)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="text-p1 text-muted">No settled first entries in this range.</p>
      )}
    </Panel>
  );
}

function AccountsTable({ data }: { data: Analytics }) {
  const { money, signedMoney } = fmt("$");
  return (
    <Panel title="Per account">
      <div className="overflow-x-auto">
        <table className="w-full min-w-[640px]">
          <thead>
            <tr className="border-b border-border-subtle">
              <th className={th}>Account</th>
              <th className={`${th} text-right`}>Balance</th>
              <th className={`${th} text-right`}>P&amp;L</th>
              <th className={`${th} text-right`}>Finished</th>
              <th className={`${th} text-right`}>Won</th>
              <th className={`${th} text-right`}>Lost all</th>
              <th className={`${th} text-right`}>First entry</th>
            </tr>
          </thead>
          <tbody>
            {(data.accounts ?? []).map((a) => (
              <tr key={a.account_id} className="border-b border-border-subtle last:border-0">
                <td className={`${td} font-semibold`}>{a.label ?? `Account ${a.account_id}`}</td>
                <td className={num}>
                  {money(a.balance.start)} to {money(a.balance.end)}
                </td>
                <td className={`${num} ${pnlCls(a.balance.pnl)}`}>{signedMoney(a.balance.pnl)}</td>
                <td className={num}>{a.finished}</td>
                <td className={num}>{a.won}</td>
                <td className={num}>{a.full_loss}</td>
                <td className={num}>{a.first_entry.n ? `${pct(a.first_entry.rate)} of ${a.first_entry.n}` : "-"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Panel>
  );
}

function SkipsPanel({ data }: { data: Analytics }) {
  return (
    <Panel title="Signals not traded, by reason">
      {data.skips.length ? (
        <table className="w-full">
          <tbody>
            {data.skips.map((k) => (
              <tr key={`${k.stage}-${k.reason}`} className="border-b border-border-subtle last:border-0">
                <td className={td}>{k.label}</td>
                <td className={`${td} text-muted`}>{k.stage === "signal" ? "signal" : "ladder not started"}</td>
                <td className={num}>{k.count}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <p className="text-p1 text-muted">Every signal in this range was traded.</p>
      )}
    </Panel>
  );
}

function StoppedPanel({ data, tz }: { data: Analytics; tz: string }) {
  const st = data.stopped;
  const { signedMoney } = fmt(data.unit);
  return (
    <Panel title={`Stopped early: ${st.count} (${signedMoney(st.pnl)})`}>
      {st.count ? (
        <div className="flex flex-col gap-3">
          <div className="flex flex-wrap gap-2">
            {st.by_reason.map((r) => (
              <Tag key={r.reason} tone="warning">
                {r.label}: {r.count}
              </Tag>
            ))}
          </div>
          <div className="max-h-64 overflow-y-auto">
            {st.ladders.length < st.count ? (
              <p className="px-3 pb-1 text-p2 text-muted">{`The latest ${st.ladders.length} of ${st.count}; the ladders CSV has all of them.`}</p>
            ) : null}
            <table className="w-full">
              <tbody>
                {st.ladders.map((x) => (
                  <tr key={`${x.account_id}-${x.ladder_id}`} className="border-b border-border-subtle last:border-0">
                    <td className={td}>{dateTime(x.time, tz)}</td>
                    <td className={td}>{x.asset}</td>
                    <td className={`${td} text-muted`}>{x.note ?? x.status}</td>
                    <td className={`${num} ${pnlCls(x.pnl)}`}>{signedMoney(x.pnl)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      ) : (
        <p className="text-p1 text-muted">No ladder was cut short in this range.</p>
      )}
    </Panel>
  );
}

function AssetsTable({ assets, unit }: { assets: AssetRow[]; unit: string }) {
  const { signedMoney } = fmt(unit);
  return (
    <Panel title="Per asset">
      {assets.length ? (
        <div className="max-h-[28rem] overflow-auto">
          <table className="w-full min-w-[760px]">
            <thead className="sticky top-0 bg-surface">
              <tr className="border-b border-border-subtle">
                <th className={th}>Asset</th>
                <th className={th}>Class</th>
                <th className={`${th} text-right`}>Ladders</th>
                <th className={`${th} text-right`}>Won</th>
                <th className={`${th} text-right`}>Lost all</th>
                <th className={`${th} text-right`}>P&amp;L</th>
                <th className={`${th} text-right`}>Deepest</th>
                <th className={`${th} text-right`}>First entry</th>
                <th className={`${th} text-right`}>Skipped</th>
              </tr>
            </thead>
            <tbody>
              {assets.map((a) => (
                <tr key={a.asset} className="border-b border-border-subtle last:border-0">
                  <td className={`${td} font-semibold`}>{a.asset}</td>
                  <td className={`${td} text-muted`}>{a.asset_class.replace("_", " ")}</td>
                  <td className={num}>{a.ladders}</td>
                  <td className={num}>{a.won}</td>
                  <td className={num}>{a.full_loss}</td>
                  <td className={`${num} ${pnlCls(a.pnl)}`}>{signedMoney(a.pnl)}</td>
                  <td className={num}>{level(a.deepest_level)}</td>
                  <td className={num}>{a.first_entry.n ? `${pct(a.first_entry.rate)} of ${a.first_entry.n}` : "-"}</td>
                  <td className={num}>{a.skipped}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="text-p1 text-muted">No assets in this range.</p>
      )}
    </Panel>
  );
}

/** First-entry win rate split by signal features, each row with n, a 95% interval and the break-even at that
 *  row's payout. Rows under the minimum sample are greyed and tagged; no verdicts are drawn. */
export function FeatureTables({ tables, minN, total }: { tables: FeatureTable[]; minN: number; total: number }) {
  return (
    <Panel title={`Signal features vs outcome (${total} first entries)`}>
      <p className="mb-3 text-p2 text-muted">
        {`Win rate of the first order of each ladder, split by one feature at a time. Rows with fewer than ${minN} entries are greyed: too small to read anything into. The numbers are shown as they are; overlapping intervals mean the data cannot tell the splits apart.`}
      </p>
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
        {tables.map((t) => (
          <div key={t.key} className="overflow-x-auto">
            <h3 className="mb-1 text-p1 font-semibold">{t.title}</h3>
            <table className="w-full min-w-[420px]" aria-label={t.title}>
              <thead>
                <tr className="border-b border-border-subtle">
                  <th className={th}>Split</th>
                  <th className={`${th} text-right`}>n</th>
                  <th className={`${th} text-right`}>Win rate</th>
                  <th className={`${th} text-right`}>95% interval</th>
                  <th className={`${th} text-right`}>Break-even</th>
                </tr>
              </thead>
              <tbody>
                {t.rows.map((r) => (
                  <tr key={r.key} className={`border-b border-border-subtle last:border-0 ${r.small ? "text-subtle" : ""}`}>
                    <td className={td}>
                      {r.label} {r.small ? <Tag>too small</Tag> : null}
                    </td>
                    <td className={num}>{r.n}</td>
                    <td className={num}>{pct(r.rate)}</td>
                    <td className={num}>{interval(r.ci_low, r.ci_high)}</td>
                    <td className={num}>{pct(r.break_even)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ))}
      </div>
    </Panel>
  );
}

function ClaimCard({ c }: { c: ClaimsChannel }) {
  return (
    <div className="flex flex-col gap-2 rounded-md border border-border-subtle bg-sunken p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-p3 font-semibold">{c.label}</h3>
        <span className="text-p2 text-muted">
          {`${c.signals} signals, ${c.per_day.toFixed(1)}/day | OTC ${pct(c.otc)} | Deriv ${pct(c.deriv)}${c.late >= 0.05 ? ` | late ${pct(c.late)}` : ""}`}
        </span>
      </div>
      {!c.posts_results && c.decided ? (
        <p className="text-p2 text-warning">This source never posts results, so every signal counts as no result (X).</p>
      ) : null}
      {c.decided ? (
        <>
          <p className="text-p1">
            {`First entry right (claimed): ${pct(c.first_entry.rate, 1)} of ${c.first_entry.n} (95% ${interval(c.first_entry.ci_low, c.first_entry.ci_high)}), break-even ${pct(c.first_entry.break_even, 1)}`}
          </p>
          <p className="text-p1">
            {`Sequences won: ${pct(c.sequences_won.rate, 1)} vs ${pct(c.sequences_won.break_even, 1)} needed at its ${c.max_mg} levels (${pct(c.break_even_l7, 1)} at 7 levels, a full 7-level loss costs ${c.full_loss_l7_units.toFixed(0)} units) | no result posted ${c.no_result} | after the day's first full loss, next: ${c.after_first_full_loss.won}/${c.after_first_full_loss.taken}`}
          </p>
          <div className="flex flex-wrap gap-1.5" aria-label={`${c.label} levels`}>
            {c.levels.map((l) => (
              <Tag key={l.level} tone={l.level === "0" ? "success" : l.level === "X" || l.level === "L" ? "danger" : "primary"}>
                {l.level}: {l.count}
              </Tag>
            ))}
          </div>
          <details>
            <summary className="cursor-pointer text-p2 text-muted">As posted, per day ({c.tz})</summary>
            <ul className="mt-1 flex flex-col gap-0.5 font-mono text-p2">
              {c.days.map((d) => (
                <li key={d.day}>
                  {d.day}: {d.sequence}
                </li>
              ))}
            </ul>
          </details>
        </>
      ) : (
        <p className="text-p1 text-muted">No finished signals in this range.</p>
      )}
    </div>
  );
}

/** The channels' own claimed results (the old 07:00 appendix), clearly marked as unverified paper numbers. */
export function ClaimsView({ data }: { data: Claims }) {
  return (
    <Panel title="Channels' own claims (paper, unverified)">
      <p className="mb-3 text-p2 text-muted">
        {`What each channel itself posted as results, counted the way the 07:00 report did: 0 = direct win, 1-3 = won at that Martingale level, G = won at an unstated gale, L = loss posted, X = no result posted (counted as a full loss), C = cancelled. Mostly broker OTC prices that nobody outside can check; stakes in units at ${pct(data.payout)} payout.`}
      </p>
      {data.channels.length ? (
        <div className="grid grid-cols-1 gap-3 xl:grid-cols-2">
          {data.channels.map((c) => (
            <ClaimCard key={c.chat_id} c={c} />
          ))}
        </div>
      ) : (
        <p className="text-p1 text-muted">No recorded channels yet.</p>
      )}
    </Panel>
  );
}
