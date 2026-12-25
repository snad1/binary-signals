"use client";

import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import {
  ApiError,
  apiFetch,
  getJson,
  type AccountControl,
  type BotLink,
  type ControlAction,
  type ControlVersion,
  type LadderAction,
  type LadderControlState,
  type Live,
  type LiveLadder,
} from "@/lib/api";
import { errorText } from "@/lib/auth";
import { ago, dateTime, level, money, signedMoney, tone, when } from "@/lib/format";
import { nextBefore, pagedUrl } from "@/lib/paging";

import { useMe } from "./AuthGate";
import { ConfirmDialog } from "./controls";
import { RealMoneyPanel } from "./RealMoney";
import { TradedCards } from "./TradedCards";
import { Alert, Button, Panel, StatCard, Tag } from "./ui";

/** How often the page asks for new data; the backend copies the bot database at most every 10 s too. */
export const POLL_MS = 10_000;
export const EPIC8_NOTE = "A bot in dashboard mode applies this within about 30 s; a bot in file mode does not read the dashboard (use the server).";

const SOURCE_LABEL: Record<BotLink["source"], string> = {
  dashboard: "settings from the dashboard",
  cache: "dashboard unreachable: last good settings from its cache",
  file: "running on config.json",
};

const ACTION_LABEL: Record<ControlAction, string> = {
  pause: "Pause new ladders",
  resume: "Resume",
  stop_after_current: "Stop after current ladders",
  clear_halt: "Clear HALT",
};

const CONFIRM: Partial<Record<ControlAction, string>> = {
  resume: "New ladders will be allowed again and a pending stop is cancelled.",
  stop_after_current: "No new ladders; the bot stops once the running ones finish.",
  clear_halt: "Asks the bot to remove its HALT file. Only do this after checking why it halted.",
};

/** Time left until `targetS` (epoch seconds) as "m:ss" or "h:mm:ss"; "due" once it has passed. */
export function countdown(targetS: number, nowMs: number): string {
  const left = Math.ceil(targetS - nowMs / 1000);
  if (left <= 0) return "due";
  const h = Math.floor(left / 3600);
  const m = Math.floor((left % 3600) / 60);
  const s = String(left % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${s}` : `${m}:${s}`;
}

/** Epoch seconds as "hh:mm:ss" in the browser's zone. */
export function clockTime(epochS: number | null | undefined): string {
  if (epochS === null || epochS === undefined) return "-";
  return new Date(epochS * 1000).toLocaleTimeString("en-GB", { hour12: false, hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

/** How long a ladder has been holding, as "12 min" or "3 h 05 min". */
export function heldFor(sinceS: number, nowMs: number): string {
  const min = Math.max(0, Math.floor((nowMs / 1000 - sinceS) / 60));
  return min < 60 ? `${min} min` : `${Math.floor(min / 60)} h ${String(min % 60).padStart(2, "0")} min`;
}

export const RESTART_NOTE = "A bot restart now would end this ladder with its losses.";

/** Rough age in words from epoch seconds. */
function age(epochS: number | null, nowMs: number): string {
  if (epochS === null) return "never";
  const s = Math.max(0, nowMs / 1000 - epochS);
  if (s < 60) return `${Math.floor(s)} s ago`;
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return `${Math.floor(s / 86400)} days ago`;
}

function useNow(): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, []);
  return now;
}

const th = "px-3 py-2 text-left text-p2 font-semibold uppercase tracking-wide text-muted";
const td = "px-3 py-2 text-p1";
const num = `${td} text-right tabular-nums`;

function Direction({ d }: { d: string | null }) {
  if (!d) return <>-</>;
  return <Tag tone={d.toUpperCase() === "CALL" ? "success" : "danger"}>{d.toUpperCase()}</Tag>;
}

const EXPIRY_FROM: Record<NonNullable<LiveLadder["expiry_source"]>, string> = {
  signal: "from the signal",
  channel: "channel default",
  money: "Money page",
};

/** An order length as people read it: "30 s", "1 min", "1 h". */
export function expiryText(s: number): string {
  if (s % 3600 === 0) return `${s / 3600} h`;
  return s % 60 === 0 ? `${s / 60} min` : `${s} s`;
}

export const OPEN_ORDER_NOTE = "Pocket Option cannot close an open order early: it always runs to its expiry.";

const LADDER_LABEL: Record<LadderAction, string> = {
  cancel: "Cancel ladder",
  stop_after_level: "Finish this level, then stop",
  continue: "Continue",
};

/** The per-ladder buttons the bot can honour right now: cancel before the first order or while holding, finish the
 *  level in flight and stop, and undo that while the order still runs. */
export function ladderActions(x: LiveLadder): LadderAction[] {
  const want = x.control?.action ?? null;
  if (want === "cancel") return [];
  if (want === "stop_after_level") return ["continue"];
  if (x.order) return ["stop_after_level"];
  return ["cancel"];
}

const LADDER_CONFIRM: Record<LadderAction, string> = {
  cancel: "No further order is placed for this ladder. A scheduled one ends with no trade; a holding one keeps the losses so far as its result. The slot is freed and normal trading carries on.",
  stop_after_level: `The order in flight runs to its expiry. If it wins, the ladder is won; if not, no next Martingale level is placed and the losses so far are kept. ${OPEN_ORDER_NOTE}`,
  continue: "The ladder carries on with its next Martingale level as normal.",
};

function requestText(c: LadderControlState): string {
  const what = c.action === "cancel" ? "cancel asked" : "stops after this level";
  return `${what}${c.applied ? "" : " (waiting for the bot)"}`;
}

function LadderActions({ x, accountId, isReal }: { x: LiveLadder; accountId: number; isReal: boolean }) {
  const qc = useQueryClient();
  const [confirm, setConfirm] = useState<LadderAction | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const actions = ladderActions(x);

  async function send(action: LadderAction) {
    setConfirm(null);
    setBusy(true);
    setErr(null);
    try {
      await apiFetch<LadderControlState>(`/api/live/accounts/${accountId}/ladders/${x.id}/control`, { method: "POST", body: { action } });
      await qc.invalidateQueries({ queryKey: ["live", accountId] });
    } catch (e) {
      setErr(errorText(e, "Could not record the request."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex flex-col items-end gap-1">
      {x.control ? (
        <Tag tone="warning" data-testid={`ladder-request-${x.id}`}>
          {requestText(x.control)}
        </Tag>
      ) : null}
      {actions.map((a) => (
        <Button key={a} variant={a === "continue" ? "secondary" : "danger"} disabled={busy} onClick={() => (a === "continue" ? void send(a) : setConfirm(a))}>
          {LADDER_LABEL[a]}
        </Button>
      ))}
      {x.order ? <span className="max-w-[14rem] text-right text-p2 text-subtle">{OPEN_ORDER_NOTE}</span> : null}
      {err ? <span className="text-p2 text-danger">{err}</span> : null}
      {confirm ? (
        <ConfirmDialog
          title={`${LADDER_LABEL[confirm]}: ${x.asset ?? "ladder"} ${x.direction ?? ""}?`}
          confirmLabel={LADDER_LABEL[confirm]}
          danger
          onCancel={() => setConfirm(null)}
          onConfirm={() => void send(confirm)}
        >
          <p>{LADDER_CONFIRM[confirm]}</p>
          <p className="mt-2">{isReal ? "REAL account: asks for a 2FA code. " : ""}{EPIC8_NOTE}</p>
        </ConfirmDialog>
      ) : null}
    </div>
  );
}

function LadderRow({ x, now, accountId, isReal }: { x: LiveLadder; now: number; accountId: number | null; isReal: boolean }) {
  const o = x.order;
  return (
    <tr className="border-t border-border-subtle" data-testid={`ladder-${x.id}`}>
      <td className={td}>
        <div className="font-semibold">{x.asset ?? "-"}</div>
        <div className="text-p2 text-muted">{x.channel ?? "-"}</div>
        {x.expiry_s ? (
          <div className="text-p2 text-muted" data-testid={`ladder-expiry-${x.id}`}>
            {expiryText(x.expiry_s)} expiry, {EXPIRY_FROM[x.expiry_source ?? "money"]}
          </div>
        ) : null}
        {x.instant ? (
          <div className="mt-1" data-testid={`ladder-instant-${x.id}`}>
            <Tag tone="primary">Instant</Tag>
          </div>
        ) : null}
      </td>
      <td className={td}>
        <Direction d={x.direction} />
      </td>
      <td className={td}>
        {x.status === "scheduled" ? (
          <Tag tone="primary">scheduled</Tag>
        ) : x.holding ? (
          <span className="flex flex-col gap-1">
            <Tag tone="warning">holding at {level(x.holding.level)}</Tag>
            <span className="text-p2 text-muted">
              payout {x.holding.payout_pct === null ? "unknown" : `${x.holding.payout_pct}%`} under {x.holding.below_pct}%
            </span>
            {x.holding.since_utc != null && (
              <span className="text-p2 text-muted" data-testid="held-for">
                holding for {heldFor(x.holding.since_utc, now)}. {RESTART_NOTE}
              </span>
            )}
          </span>
        ) : (
          <span className="font-semibold">
            {level(x.level)}
            {x.attempt ? " (tie repeat)" : ""}
          </span>
        )}
      </td>
      <td className={num}>{o ? money(o.stake) : "-"}</td>
      <td className={num}>{x.payout_at_entry === null ? "-" : `${x.payout_at_entry}%`}</td>
      <td className={num}>{o ? clockTime(o.open_utc) : x.status === "scheduled" ? clockTime(x.entry_utc) : "-"}</td>
      <td className={num}>{o ? clockTime(o.expected_close_utc) : "-"}</td>
      <td className={`${num} font-semibold`} aria-label="countdown">
        {o && o.expected_close_utc !== null ? (
          countdown(o.expected_close_utc, now)
        ) : x.status === "scheduled" && x.entry_utc !== null ? (
          <span className="text-primary">starts in {countdown(x.entry_utc, now)}</span>
        ) : (
          "-"
        )}
      </td>
      <td className={num}>{money(x.staked)}</td>
      <td className={num}>
        {x.next ? (
          <span>
            {level(x.next.level)} {money(x.next.stake)}
            <span className="block text-p2 text-muted">
              {x.next.payout_pct === null ? "base stake" : `at ${x.next.payout_pct}%`}, {money(x.next.staked_after)} in total
            </span>
          </span>
        ) : (
          <span className="text-p2 text-muted">last level</span>
        )}
      </td>
      <td className={num}>{accountId === null ? "-" : <LadderActions x={x} accountId={accountId} isReal={isReal} />}</td>
    </tr>
  );
}

function StatusCards({ data, account, now }: { data: Live; account: AccountControl | null; now: number }) {
  const s = data.status;
  return (
    <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
      <StatCard
        label="Last bot activity"
        value={age(s.last_activity_utc, now)}
        tone={s.stale ? "warning" : "neutral"}
        hint={`${s.last_activity ?? "no activity recorded"}${s.heartbeat_utc === null ? ", no heartbeat written" : ""}`}
      />
      <StatCard
        label="Balance"
        value={money(s.balance?.value, account?.unit ?? "$")}
        hint={
          <>
            {s.balance ? `before the order at ${clockTime(s.balance.at)}` : "no orders yet"}
            {account?.balance !== null && account?.balance !== undefined ? (
              <span className="block">
                {account.label} test: {money(account.balance)}
                {account.balance_at ? `, ${when(account.balance_at)}` : ""}
              </span>
            ) : null}
          </>
        }
      />
      <StatCard label="Ladders now" value={`${s.running} running`} hint={`${s.scheduled} scheduled`} />
      <StatCard label="Today (UTC)" value={signedMoney(s.today.pnl, account?.unit ?? "$")} tone={tone(s.today.pnl)} hint={`${s.today.ladders} ladders, ${s.today.date}`} />
      {s.since_epoch ? (
        <StatCard
          label="P&L since fresh start"
          value={signedMoney(s.since_epoch.pnl, account?.unit ?? "$")}
          tone={tone(s.since_epoch.pnl)}
          hint={`${s.since_epoch.ladders} ladders since ${dateTime(s.since_epoch.started_at, "UTC")} UTC${s.since_epoch.label ? `, ${s.since_epoch.label}` : ""}`}
        />
      ) : null}
    </div>
  );
}

/** Short form of a config version for people: the first 8 characters of its hash. */
export function shortVersion(v: string | null): string {
  return v ? v.slice(0, 8) : "none";
}

/** Today's P&L with the daily limits in force, e.g. "-$3.18 today (loss stop $3.00, target off)". */
export function dailyText(bot: BotLink): string {
  const limit = (x: number | null | undefined) => (x === null || x === undefined ? "off" : money(x));
  return `${signedMoney(bot.daily_pnl ?? null)} today (loss stop ${limit(bot.daily_loss_stop)}, target ${limit(bot.daily_profit_target)})`;
}

const DAILY_LABEL = { loss_stop: "daily loss stop hit", profit_target: "daily profit target hit" } as const;

/** One row per PO account the caller may see (Epic 8 phase B: one worker per account), with its bot's last
 *  report and a button to show that account below. */
export function BotRows({ accounts, picked, onPick, nowMs, showUser }: { accounts: AccountControl[]; picked: number | null; onPick: (id: number) => void; nowMs: number; showUser: boolean }) {
  return (
    <Panel title="Bots">
      <div className="overflow-x-auto">
        <table className="w-full" aria-label="Bots">
          <thead>
            <tr>
              <th className={th}>Account</th>
              <th className={th}>Bot</th>
              <th className={th}>Link</th>
              <th className={`${th} text-right`}>Heartbeat</th>
              <th className={`${th} text-right`}>Today</th>
              <th className={`${th} text-right`}>Ladders</th>
              <th className={th}>
                <span className="sr-only">Show</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {accounts.map((a) => {
              const b = a.bot;
              return (
                <tr key={a.account_id} className="border-t border-border-subtle" data-testid={`bot-row-${a.account_id}`}>
                  <td className={td}>
                    <div className="font-semibold">
                      {a.label} <Tag tone={a.kind === "real" ? "danger" : a.kind === "tournament" ? "warning" : "primary"}>{a.kind.toUpperCase()}</Tag>
                      {b?.mode ? <> <Tag tone={b.mode === "real" ? "danger" : "neutral"}>{b.mode === "dry" ? "DRY RUN" : b.mode === "real" ? "REAL MONEY" : "LIVE"}</Tag></> : null}
                    </div>
                    {showUser ? <div className="text-p2 text-muted">{a.user_email}</div> : null}
                  </td>
                  <td className={td}>
                    <span className="flex flex-wrap gap-1">
                      {!a.enabled ? (
                        <Tag tone="neutral">switched off</Tag>
                      ) : a.duplicate_of ? (
                        <Tag tone="warning">same session as account {a.duplicate_of}: not run</Tag>
                      ) : b ? (
                        <Tag tone={b.state === "running" ? "success" : b.state === "halted" ? "danger" : "warning"}>{b.state}</Tag>
                      ) : (
                        <Tag tone="neutral">no report yet</Tag>
                      )}
                      {b?.daily_stop ? <Tag tone="warning">{DAILY_LABEL[b.daily_stop]}</Tag> : null}
                      {b?.tournament_guard ? <Tag tone="danger">tournament guard tripped</Tag> : null}
                    </span>
                  </td>
                  <td className={td}>
                    {b
                      ? b.mode === "dry"
                        ? "dry run, no Pocket Option connection"
                        : a.kind === "real"
                          ? `${b.connected ? "connected" : "not connected"}, ${a.real?.verified ? "real verified" : "real not verified"}`
                          : `${b.connected ? "connected" : "not connected"}, ${b.demo_verified ? "demo verified" : "demo not verified"}`
                      : "-"}
                  </td>
                  <td className={num}>{b ? ago(b.received_at, nowMs) : "-"}</td>
                  <td className={`${num} ${b?.daily_pnl ? (b.daily_pnl > 0 ? "text-success" : "text-danger") : ""}`}>{b ? signedMoney(b.daily_pnl ?? null, a.unit ?? "$") : "-"}</td>
                  <td className={num}>{b ? `${b.running ?? "-"} / ${b.scheduled ?? "-"}` : "-"}</td>
                  <td className={td}>
                    <Button variant="secondary" aria-pressed={picked === a.account_id} disabled={picked === a.account_id} onClick={() => onPick(a.account_id)}>
                      {picked === a.account_id ? "Shown" : "Show"}
                    </Button>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </Panel>
  );
}

/** The bot's own reports for the picked account (Epic 8): connection, demo proof, heartbeat, and whether it runs
 *  the newest saved settings. Warns when it has run another version for more than 2 minutes. */
export function BotLinkPanel({ bot, nowMs }: { bot: BotLink | null; nowMs: number }) {
  if (!bot)
    return (
      <Panel title="Bot link">
        <p className="text-p1 text-muted">No report from a bot for this account yet. The bot reports here only when it runs in dashboard mode.</p>
      </Panel>
    );
  return (
    <Panel title="Bot link">
      <div className="flex flex-col gap-3" data-testid="bot-link">
        <div className="flex flex-wrap items-center gap-2">
          <Tag tone={bot.connected ? "success" : "danger"}>{bot.connected ? "connected" : "not connected"}</Tag>
          {bot.mode ? (
            <Tag tone="neutral">{bot.mode === "dry" ? "tournament DRY RUN: never sends an order" : "tournament LIVE"}</Tag>
          ) : (
            <Tag tone={bot.demo_verified ? "success" : "warning"}>{bot.demo_verified ? "demo verified" : "demo not verified"}</Tag>
          )}
          {bot.tournament_guard ? <Tag tone="danger">{`tournament guard: ${bot.tournament_guard}`}</Tag> : null}
          <Tag tone={bot.state === "running" ? "success" : bot.state === "halted" ? "danger" : "warning"}>{bot.state}</Tag>
          <Tag tone={bot.source === "dashboard" ? "primary" : "warning"}>{SOURCE_LABEL[bot.source]}</Tag>
        </div>
        <dl className="grid grid-cols-1 gap-x-6 gap-y-1 text-p1 sm:grid-cols-2">
          <div>
            <dt className="inline text-muted">Heartbeat: </dt>
            <dd className="inline" data-testid="heartbeat">{ago(bot.received_at, nowMs)}</dd>
          </div>
          <div>
            <dt className="inline text-muted">Balance: </dt>
            <dd className="inline">{money(bot.balance, bot.mode ? "T" : "$")}</dd>
          </div>
          <div>
            <dt className="inline text-muted">Settings applied: </dt>
            <dd className="inline" data-testid="applied-version">
              {shortVersion(bot.applied_version)} (money v{bot.applied_money_version ?? "-"})
            </dd>
          </div>
          <div>
            <dt className="inline text-muted">Newest saved: </dt>
            <dd className="inline" data-testid="latest-version">
              {shortVersion(bot.latest_version)} (money v{bot.latest_money_version}) {bot.in_sync ? <Tag tone="success">same</Tag> : <Tag tone="warning">differs</Tag>}
            </dd>
          </div>
          <div>
            <dt className="inline text-muted">Ladders: </dt>
            <dd className="inline">
              {bot.running ?? "-"} running, {bot.scheduled ?? "-"} scheduled
            </dd>
          </div>
          <div>
            <dt className="inline text-muted">Daily limits: </dt>
            <dd className="inline" data-testid="daily">
              {dailyText(bot)}
            </dd>
          </div>
        </dl>
        {bot.daily_stop ? (
          <Alert tone="warning">
            {bot.daily_stop === "loss_stop" ? "Daily loss stop hit" : "Daily profit target hit"}: no new ladders until the next UTC day; running ladders finish.
          </Alert>
        ) : null}
        {bot.heartbeat_stale ? <Alert tone="warning">No report from the bot since {when(bot.received_at)}: it is not running or cannot reach the dashboard.</Alert> : null}
        {bot.version_warning ? (
          <Alert tone="warning">
            The bot has run settings {shortVersion(bot.applied_version)} instead of the newest saved {shortVersion(bot.latest_version)} for more than 2 minutes
            {bot.mismatch_since ? ` (since ${when(bot.mismatch_since)})` : ""}. Running ladders keep their settings; check the bot if this lasts.
          </Alert>
        ) : null}
        {bot.halted ? <Alert>HALTED: {bot.halt_reason ?? "no reason recorded"}</Alert> : null}
        {bot.note ? <p className="text-p2 text-muted">Bot says: {bot.note}</p> : null}
      </div>
    </Panel>
  );
}

// the server's default page size of the history endpoints
const HISTORY_PAGE = 100;

function History({ accountId }: { accountId: number }) {
  const hist = useInfiniteQuery({
    queryKey: ["live-history", accountId],
    initialPageParam: null as number | null,
    queryFn: ({ pageParam, signal }) => getJson<ControlVersion[]>(pagedUrl(`/api/live/accounts/${accountId}/history`, pageParam), signal),
    getNextPageParam: (last) => nextBefore(last, HISTORY_PAGE, (h) => h.version),
  });
  if (hist.isError) return <Alert>Could not load the history.</Alert>;
  if (!hist.data) return <p className="text-p1 text-muted">Loading the history</p>;
  const versions = hist.data.pages.flat();
  if (versions.length === 0) return <p className="text-p1 text-muted">No control requests yet.</p>;
  const newestApplied = Math.max(0, ...versions.filter((h) => h.applied_at).map((h) => h.version));
  return (
    <div>
    <ol className="flex flex-col gap-1.5" aria-label="Control history">
      {versions.map((h) => (
        <li key={h.version} className="text-p2 text-muted">
          <span className="font-semibold text-fg">{ACTION_LABEL[h.action]}</span>, {when(h.created_at)} by {h.created_by ?? "a deleted user"},{" "}
          {h.applied_at ? `applied ${when(h.applied_at)}` : h.version < newestApplied ? "superseded" : "not applied yet"}
        </li>
      ))}
    </ol>
      {hist.hasNextPage ? (
        <div className="mt-2">
          <Button variant="secondary" onClick={() => void hist.fetchNextPage()} disabled={hist.isFetchingNextPage}>
            Load older requests
          </Button>
        </div>
      ) : null}
    </div>
  );
}

function Controls({ picked, halted }: { picked: AccountControl; halted: boolean }) {
  const qc = useQueryClient();
  const [confirm, setConfirm] = useState<ControlAction | null>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ tone: "success" | "danger"; text: string } | null>(null);
  const st = picked.state;
  const isReal = picked.kind !== "demo";

  async function send(action: ControlAction) {
    setConfirm(null);
    setBusy(true);
    setMsg(null);
    try {
      await apiFetch<AccountControl>(`/api/live/accounts/${picked.account_id}/control`, { method: "POST", body: { action } });
      setMsg({ tone: "success", text: `${ACTION_LABEL[action]}: recorded. ${EPIC8_NOTE}` });
      await qc.invalidateQueries({ queryKey: ["live-accounts"] });
      await qc.invalidateQueries({ queryKey: ["live-history", picked.account_id] });
    } catch (err) {
      setMsg({ tone: "danger", text: errorText(err, "Could not record the request.") });
    } finally {
      setBusy(false);
    }
  }

  function click(action: ControlAction) {
    if (CONFIRM[action]) setConfirm(action);
    else void send(action);
  }

  return (
    <Panel title="Controls">
      <div className="flex flex-col gap-4">
        <Alert tone="warning">{EPIC8_NOTE}</Alert>
        <div className="flex flex-wrap items-center gap-2" aria-label="Desired state">
          <span className="text-p3 font-semibold">{picked.label}</span>
          <Tag tone={isReal ? "danger" : "primary"}>{picked.kind.toUpperCase()}</Tag>
          <Tag tone={st.new_ladders === "paused" ? "warning" : "success"}>{st.new_ladders === "paused" ? "new ladders paused" : "new ladders allowed"}</Tag>
          {st.stop_after_current ? <Tag tone="warning">stop after current ladders</Tag> : null}
          {st.halt_clear_requested_at ? <Tag tone="neutral">HALT clear asked {when(st.halt_clear_requested_at)}</Tag> : null}
        </div>
        <div className="flex flex-wrap gap-2">
          <Button variant="secondary" disabled={busy || st.new_ladders === "paused"} onClick={() => click("pause")}>
            {ACTION_LABEL.pause}
          </Button>
          <Button variant="secondary" disabled={busy || st.stop_after_current} onClick={() => click("stop_after_current")}>
            {ACTION_LABEL.stop_after_current}
          </Button>
          <Button disabled={busy || (st.new_ladders === "allowed" && !st.stop_after_current)} onClick={() => click("resume")}>
            {ACTION_LABEL.resume}
          </Button>
          <Button variant="danger" disabled={busy} onClick={() => click("clear_halt")}>
            {ACTION_LABEL.clear_halt}
          </Button>
        </div>
        <p className="text-p2 text-subtle">
          {isReal
            ? "REAL account: every control asks for a 2FA code."
            : "Pause and stop need no code on a DEMO account; resume and clear HALT ask for a 2FA code."}{" "}
          {halted ? "The bot's HALT file is present now." : "No HALT file now."}
        </p>
        {msg ? <Alert tone={msg.tone}>{msg.text}</Alert> : null}
        <div>
          <h3 className="mb-2 text-p3 font-semibold">History</h3>
          <History accountId={picked.account_id} />
        </div>
      </div>
      {confirm ? (
        <ConfirmDialog
          title={`${ACTION_LABEL[confirm]} for "${picked.label}"?`}
          confirmLabel={ACTION_LABEL[confirm]}
          danger={confirm === "clear_halt" || isReal}
          onCancel={() => setConfirm(null)}
          onConfirm={() => void send(confirm)}
        >
          <p>{CONFIRM[confirm]}</p>
          <p className="mt-2">{EPIC8_NOTE}</p>
        </ConfirmDialog>
      ) : null}
    </Panel>
  );
}

function RecentTable({ data }: { data: Live }) {
  if (data.recent.length === 0) return <p className="text-p1 text-muted">No finished ladders yet.</p>;
  return (
    <div className="overflow-x-auto">
      <table className="w-full" aria-label="Recent ladders">
        <thead>
          <tr>
            <th className={th}>Ended</th>
            <th className={th}>Asset</th>
            <th className={th}>Dir</th>
            <th className={th}>Result</th>
            <th className={`${th} text-right`}>Level</th>
            <th className={`${th} text-right`}>Staked</th>
            <th className={`${th} text-right`}>P&amp;L</th>
          </tr>
        </thead>
        <tbody>
          {data.recent.map((r) => (
            <tr key={r.id} className="border-t border-border-subtle">
              <td className={td}>{dateTime(r.ended_utc, Intl.DateTimeFormat().resolvedOptions().timeZone)}</td>
              <td className={td}>
                <div>{r.asset ?? "-"}</div>
                <div className="text-p2 text-muted">
                  {r.channel ?? "-"}
                  {r.expiry_s ? `, ${expiryText(r.expiry_s)}` : ""}
                  {r.instant ? ", Instant" : ""}
                </div>
              </td>
              <td className={td}>
                <Direction d={r.direction} />
              </td>
              <td className={td}>
                <Tag tone={r.status === "won" ? "success" : r.status === "full_loss" ? "danger" : "neutral"}>{r.status.replaceAll("_", " ")}</Tag>
                {r.note ? <div className="mt-1 max-w-xs truncate text-p2 text-muted" title={r.note}>{r.note}</div> : null}
              </td>
              <td className={num}>{level(r.final_level)}</td>
              <td className={num}>{money(r.staked)}</td>
              <td className={`${num} font-semibold ${r.pnl ? (r.pnl > 0 ? "text-success" : "text-danger") : ""}`}>{signedMoney(r.pnl)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** The Live page's request for one account's data; without an account (owner, none in the dashboard yet) the
 *  backend serves the legacy bot database as before. */
export function liveUrl(accountId: number | null): string {
  return accountId === null ? "/api/live" : `/api/live?account_id=${accountId}`;
}

/** Live page (Epic 8 phase B: one bot per PO account): a row per account the caller may see (the owner: all, a user:
 *  their own), then for the picked account its status, running and scheduled ladders with countdowns and the next
 *  level's cost, the bot's own reports, its controls and its recent ladders. Polls every 10 s. */
export function LiveClient() {
  const me = useMe();
  const isOwner = me.data?.role === "owner";
  const now = useNow();
  const [pickedId, setPickedId] = useState<number | null>(null);
  const accounts = useQuery({
    queryKey: ["live-accounts"],
    queryFn: ({ signal }) => getJson<AccountControl[]>("/api/live/accounts", signal),
    refetchInterval: POLL_MS * 3,
    enabled: Boolean(me.data),
  });
  const accs = accounts.data ?? [];
  const picked = accs.find((a) => a.account_id === pickedId) ?? accs[0] ?? null;
  const pickedKey = picked ? picked.account_id : null;
  const canShow = Boolean(me.data) && accounts.isSuccess && (picked !== null || isOwner);
  const live = useQuery({
    queryKey: ["live", pickedKey],
    queryFn: ({ signal }) => getJson<Live>(liveUrl(pickedKey), signal),
    refetchInterval: POLL_MS,
    enabled: canShow,
  });

  if (!me.data) return <p className="rounded-md border border-border-subtle bg-surface p-4 text-p1 text-muted">Loading the live view</p>;
  if (accounts.isSuccess && accs.length === 0 && !isOwner)
    return <Alert tone="warning">Add a Pocket Option account to see its bot here: each account runs its own demo bot.</Alert>;

  const data = live.data;
  // countdowns run on the server's clock, so a browser clock that is off does not shift them
  const skewMs = data ? data.generated_at * 1000 - live.dataUpdatedAt : 0;
  const serverNow = now + skewMs;

  return (
    <div className="flex flex-col gap-5">
      {canShow ? <TradedCards accountId={pickedKey} label={picked?.label ?? null} enabled={canShow} /> : null}
      {picked?.kind === "real" && picked.real ? <RealMoneyPanel real={picked.real} label={picked.label} /> : null}
      {accs.length ? <BotRows accounts={accs} picked={pickedKey} onPick={setPickedId} nowMs={now} showUser={isOwner} /> : null}
      <div className="flex flex-wrap items-center gap-3 text-p1 text-muted">
        {picked ? (
          <span>
            Showing <span className="font-semibold text-fg" data-testid="shown-account">{picked.label}</span>
          </span>
        ) : null}
        <span>
          Data as of <span className="font-semibold text-fg" data-testid="as-of">{data ? clockTime(data.data_as_of) : "-"}</span>
        </span>
        <span>refreshes every {POLL_MS / 1000} s</span>
        {live.isFetching ? <span className="text-subtle">updating</span> : null}
      </div>
      {data && data.has_data === false ? <p className="text-p1 text-muted">No bot has written data for this account yet.</p> : null}
      {live.isError ? (
        <Alert>{live.error instanceof ApiError && live.error.status === 503 ? "The bot data is not readable right now. See Health." : "Could not load the live data."}</Alert>
      ) : null}
      {data?.status.halted ? <Alert>HALTED: the bot found data/HALT and refuses to run. Check the account before clearing it.</Alert> : null}
      {data?.status.stale ? (
        <Alert tone="warning">
          Stale: no bot activity for {data.status.stale_after_min} minutes or more while a signal from a copied channel arrived at{" "}
          {clockTime(data.status.newest_signal_utc)}. Check the po-demo service on the server.
        </Alert>
      ) : null}
      {data ? (
        <>
          <StatusCards data={data} account={picked} now={serverNow} />
          <Panel title="Running and scheduled ladders">
            {data.running.length === 0 ? (
              <p className="text-p1 text-muted">No ladder running or scheduled.</p>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full" aria-label="Running ladders">
                  <thead>
                    <tr>
                      <th className={th}>Asset</th>
                      <th className={th}>Dir</th>
                      <th className={th}>Level</th>
                      <th className={`${th} text-right`}>Stake</th>
                      <th className={`${th} text-right`}>Payout at entry</th>
                      <th className={`${th} text-right`}>Opened</th>
                      <th className={`${th} text-right`}>Closes</th>
                      <th className={`${th} text-right`}>Time left</th>
                      <th className={`${th} text-right`}>Staked so far</th>
                      <th className={`${th} text-right`}>Next level</th>
                      <th className={`${th} text-right`}>Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.running.map((x) => (
                      <LadderRow key={x.id} x={x} now={serverNow} accountId={pickedKey} isReal={picked?.kind !== undefined && picked.kind !== "demo"} />
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Panel>
        </>
      ) : live.isPending ? (
        <p className="rounded-md border border-border-subtle bg-surface p-4 text-p1 text-muted">Loading the live data</p>
      ) : null}
      {picked ? <BotLinkPanel bot={picked.bot} nowMs={now} /> : null}
      {picked ? (
        <Controls key={picked.account_id} picked={picked} halted={Boolean(data?.status.halted)} />
      ) : accounts.data ? (
        <Panel title="Controls">
          <p className="text-p1 text-muted">Add a Pocket Option account to record controls for it.</p>
        </Panel>
      ) : null}
      {data ? (
        <Panel title="Recent ladders">
          <RecentTable data={data} />
        </Panel>
      ) : null}
    </div>
  );
}
