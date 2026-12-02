"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { ApiError, apiFetch, getJson, type AccountControl, type ControlAction, type ControlVersion, type Live, type LiveLadder } from "@/lib/api";
import { errorText } from "@/lib/auth";
import { dateTime, level, money, signedMoney, tone, when } from "@/lib/format";

import { useMe } from "./AuthGate";
import { ConfirmDialog } from "./controls";
import { Alert, Button, Panel, StatCard, Tag } from "./ui";

/** How often the page asks for new data; the backend copies the bot database at most every 10 s too. */
export const POLL_MS = 10_000;
export const EPIC8_NOTE = "Takes effect when the bot reads the dashboard (Epic 8). Until then use the server.";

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

function LadderRow({ x, now }: { x: LiveLadder; now: number }) {
  const o = x.order;
  return (
    <tr className="border-t border-border-subtle" data-testid={`ladder-${x.id}`}>
      <td className={td}>
        <div className="font-semibold">{x.asset ?? "-"}</div>
        <div className="text-p2 text-muted">{x.channel ?? "-"}</div>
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
        value={money(s.balance?.value)}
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
      <StatCard label="Today (UTC)" value={signedMoney(s.today.pnl)} tone={tone(s.today.pnl)} hint={`${s.today.ladders} ladders, ${s.today.date}`} />
    </div>
  );
}

function History({ accountId }: { accountId: number }) {
  const hist = useQuery({
    queryKey: ["live-history", accountId],
    queryFn: ({ signal }) => getJson<ControlVersion[]>(`/api/live/accounts/${accountId}/history`, signal),
  });
  if (hist.isError) return <Alert>Could not load the history.</Alert>;
  if (!hist.data) return <p className="text-p1 text-muted">Loading the history</p>;
  if (hist.data.length === 0) return <p className="text-p1 text-muted">No control requests yet.</p>;
  return (
    <ol className="flex flex-col gap-1.5" aria-label="Control history">
      {hist.data.map((h) => (
        <li key={h.version} className="text-p2 text-muted">
          <span className="font-semibold text-fg">{ACTION_LABEL[h.action]}</span>, {when(h.created_at)} by {h.created_by ?? "a deleted user"},{" "}
          {h.applied_at ? `applied ${when(h.applied_at)}` : "not applied yet"}
        </li>
      ))}
    </ol>
  );
}

function Controls({ accounts, picked, setPicked, halted }: { accounts: AccountControl[]; picked: AccountControl; setPicked: (id: number) => void; halted: boolean }) {
  const qc = useQueryClient();
  const [confirm, setConfirm] = useState<ControlAction | null>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ tone: "success" | "danger"; text: string } | null>(null);
  const st = picked.state;
  const isReal = picked.kind === "real";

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
        <div className="flex flex-wrap items-end gap-3">
          <div className="flex flex-col gap-1.5">
            <label htmlFor="live-account" className="text-p3 text-fg">
              Account
            </label>
            <select
              id="live-account"
              value={picked.account_id}
              onChange={(e) => setPicked(Number(e.target.value))}
              className="h-11 min-w-64 rounded-md border border-border bg-sunken px-3 text-p1 text-fg"
            >
              {accounts.map((a) => (
                <option key={a.account_id} value={a.account_id}>
                  {a.label} ({a.kind.toUpperCase()}, {a.user_email})
                </option>
              ))}
            </select>
          </div>
          <div className="flex flex-wrap items-center gap-2 pb-2" aria-label="Desired state">
            <Tag tone={isReal ? "danger" : "primary"}>{picked.kind.toUpperCase()}</Tag>
            <Tag tone={st.new_ladders === "paused" ? "warning" : "success"}>{st.new_ladders === "paused" ? "new ladders paused" : "new ladders allowed"}</Tag>
            {st.stop_after_current ? <Tag tone="warning">stop after current ladders</Tag> : null}
            {st.halt_clear_requested_at ? <Tag tone="neutral">HALT clear asked {when(st.halt_clear_requested_at)}</Tag> : null}
          </div>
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
                <div className="text-p2 text-muted">{r.channel ?? "-"}</div>
              </td>
              <td className={td}>
                <Direction d={r.direction} />
              </td>
              <td className={td}>
                <Tag tone={r.status === "won" ? "success" : r.status === "full_loss" ? "danger" : "neutral"}>{r.status.replace("_", " ")}</Tag>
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

/** Live page (owner only until Epic 8): bot status, running and scheduled ladders with countdowns and the next
 *  level's cost, recent ladders, and the desired control state per PO account. Polls every 10 s. */
export function LiveClient() {
  const me = useMe();
  const isOwner = me.data?.role === "owner";
  const now = useNow();
  const [pickedId, setPickedId] = useState<number | null>(null);
  const live = useQuery({
    queryKey: ["live"],
    queryFn: ({ signal }) => getJson<Live>("/api/live", signal),
    refetchInterval: POLL_MS,
    enabled: isOwner,
  });
  const accounts = useQuery({
    queryKey: ["live-accounts"],
    queryFn: ({ signal }) => getJson<AccountControl[]>("/api/live/accounts", signal),
    refetchInterval: POLL_MS * 3,
    enabled: isOwner,
  });

  if (!me.data) return <p className="rounded-md border border-border-subtle bg-surface p-4 text-p1 text-muted">Loading the live view</p>;
  if (!isOwner)
    return (
      <Alert tone="warning">
        The live bot view is for the owner only until each Pocket Option account runs its own bot (Epic 8).
      </Alert>
    );

  const accs = accounts.data ?? [];
  const picked = accs.find((a) => a.account_id === pickedId) ?? accs[0] ?? null;
  const data = live.data;
  // countdowns run on the server's clock, so a browser clock that is off does not shift them
  const skewMs = data ? data.generated_at * 1000 - live.dataUpdatedAt : 0;
  const serverNow = now + skewMs;

  return (
    <div className="flex flex-col gap-5">
      <div className="flex flex-wrap items-center gap-3 text-p1 text-muted">
        <span>
          Data as of <span className="font-semibold text-fg" data-testid="as-of">{data ? clockTime(data.data_as_of) : "-"}</span>
        </span>
        <span>refreshes every {POLL_MS / 1000} s</span>
        {live.isFetching ? <span className="text-subtle">updating</span> : null}
      </div>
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
                    </tr>
                  </thead>
                  <tbody>
                    {data.running.map((x) => (
                      <LadderRow key={x.id} x={x} now={serverNow} />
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
      {picked ? (
        <Controls accounts={accs} picked={picked} setPicked={setPickedId} halted={Boolean(data?.status.halted)} />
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
