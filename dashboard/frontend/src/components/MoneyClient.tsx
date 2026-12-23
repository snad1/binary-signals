"use client";

import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";

import {
  apiFetch,
  getJson,
  type MoneyCheck,
  type MoneyExport,
  type MoneyKey,
  type MoneyMeta,
  type MoneyPreview,
  type MoneySettings,
  type MoneyValues,
  type MoneyVersion,
  type PoAccount,
} from "@/lib/api";
import { errorText } from "@/lib/auth";
import { level, money, when } from "@/lib/format";
import { nextBefore, pagedUrl } from "@/lib/paging";

import { ConfirmDialog, Switch } from "./controls";
import { Alert, Button, Field, Panel, StatCard, Tag } from "./ui";

const CHECK_DELAY_MS = 250;
const PCT_KEYS = new Set<MoneyKey>(["min_payout_pct", "min_entry_payout_pct", "hold_below_pct"]);

type Form = Record<MoneyKey, string>;
type CapsOn = Partial<Record<MoneyKey, boolean>>;

/** A value as people read it: "70 %", "5 min", "24 h", "$1.00", or "Off" for a cap that is off. */
export function showValue(key: MoneyKey, v: number | string | null): string {
  if (key === "expiry_mode") return v === "fixed" ? "Always the expiry below" : "Each signal's own expiry";
  if (v === null) return "Off";
  if (typeof v === "string") return v;
  if (PCT_KEYS.has(key)) return `${v} %`;
  if (key === "expiry_s") return v % 60 === 0 ? `${v / 60} min` : `${v} s`;
  if (key === "max_level") return v === 0 ? "0 (no Martingale)" : String(v);
  if (key === "hold_max_h") return `${v} h`;
  return money(v);
}

function toForm(v: MoneyValues, defaults: MoneyValues): { form: Form; on: CapsOn } {
  const form = {} as Form;
  const on: CapsOn = {};
  for (const k of Object.keys(defaults) as MoneyKey[]) {
    const x = v[k];
    on[k] = x !== null;
    form[k] = x === null ? "" : String(x);
  }
  return { form, on };
}

/** Form strings to API values; keys that are not numbers are returned in `bad`, caps that are off become null. */
function toValues(form: Form, on: CapsOn, caps: MoneyKey[]): { values: MoneyValues; bad: MoneyKey[] } {
  const out: Record<string, number | string | null> = {};
  const bad: MoneyKey[] = [];
  for (const k of Object.keys(form) as MoneyKey[]) {
    if (k === "expiry_mode") {
      out[k] = form[k] || "signal";
      continue;
    }
    if (caps.includes(k) && !on[k]) {
      out[k] = null;
      continue;
    }
    const n = Number(form[k]);
    if (form[k].trim() === "" || !Number.isFinite(n)) bad.push(k);
    out[k] = n;
  }
  return { values: out as unknown as MoneyValues, bad };
}

function StakeChart({ rows }: { rows: MoneyPreview["rows"] }) {
  const max = Math.max(...rows.map((r) => r.stake), 1);
  const w = 28;
  const gap = 8;
  const h = 120;
  return (
    <svg
      role="img"
      aria-label="Stake per level"
      viewBox={`0 0 ${rows.length * (w + gap)} ${h + 18}`}
      className="h-40 w-full max-w-xl"
      preserveAspectRatio="xMinYMax meet"
    >
      {rows.map((r, i) => {
        const bh = Math.max(2, (r.stake / max) * h);
        return (
          <g key={r.level}>
            <rect x={i * (w + gap)} y={h - bh} width={w} height={bh} rx={3} className="fill-primary" />
            <text x={i * (w + gap) + w / 2} y={h + 14} textAnchor="middle" className="fill-muted text-p4">
              {r.level === 0 ? "D" : `M${r.level}`}
            </text>
          </g>
        );
      })}
    </svg>
  );
}

function PreviewView({ check, invalid, payout, setPayout, meta }: { check: MoneyCheck | null; invalid: boolean; payout: number; setPayout: (n: number) => void; meta: MoneyMeta }) {
  const p = invalid ? null : (check?.preview ?? null);
  return (
    <Panel title="Live preview">
      <div className="flex flex-col gap-4">
        <div className="flex flex-col gap-1.5">
          <label htmlFor="money-payout" className="text-p3 text-fg">
            Payout: <span className="font-semibold">{payout} %</span>
          </label>
          <input
            id="money-payout"
            type="range"
            min={meta.slider[0]}
            max={meta.slider[1]}
            step={1}
            value={payout}
            onChange={(e) => setPayout(Number(e.target.value))}
            className="w-full max-w-xl accent-primary"
          />
        </div>
        {!p ? (
          <p className="text-p1 text-muted">{invalid ? "Fix the form to see the stakes." : "Calculating"}</p>
        ) : p.refused ? (
          <Alert>{p.refused}</Alert>
        ) : (
          <>
            <div className="grid gap-3 sm:grid-cols-3">
              <StatCard label="Full loss costs" value={money(p.full_loss_cost)} tone="danger" hint={`${p.rows.length} orders lost in a row`} />
              <StatCard
                label="Break-even win rate"
                value={p.break_even_ladder === null ? "-" : `${(p.break_even_ladder * 100).toFixed(1)} %`}
                hint={`first entries, whole ladder (one order: ${p.break_even_order === null ? "-" : (p.break_even_order * 100).toFixed(1)} %)`}
              />
              <StatCard
                label="Last known balance"
                value={money(p.balance)}
                hint={p.balance === null ? "run a connection test to see it" : p.balance_runs_out_at === null ? "covers the whole ladder" : `runs out at ${level(p.balance_runs_out_at)}`}
                tone={p.balance_runs_out_at === null ? "neutral" : "warning"}
              />
            </div>
            {p.blocks.map((b) => (
              <Alert key={b} tone="warning">
                {b}
              </Alert>
            ))}
            <StakeChart rows={p.rows} />
            <div className="overflow-x-auto">
              <table className="w-full text-left text-p1" aria-label="Stakes per level">
                <thead className="text-p2 uppercase tracking-wide text-muted">
                  <tr>
                    <th className="py-2 pr-4 font-semibold">Level</th>
                    <th className="py-2 pr-4 font-semibold">Stake</th>
                    <th className="py-2 pr-4 font-semibold">Staked so far</th>
                    <th className="py-2 font-semibold">Net if it wins</th>
                  </tr>
                </thead>
                <tbody>
                  {p.rows.map((r) => (
                    <tr key={r.level} className="border-t border-border-subtle">
                      <td className="py-1.5 pr-4">{level(r.level)}</td>
                      <td className="py-1.5 pr-4 font-semibold">{money(r.stake)}</td>
                      <td className="py-1.5 pr-4">{money(r.cumulative)}</td>
                      <td className="py-1.5 text-success">+{money(r.net_win)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
        {p ? (
          <div>
            <h3 className="mb-2 text-p3 font-semibold">Full loss at other payouts</h3>
            <table className="text-left text-p1" aria-label="Full loss cost by payout">
              <tbody>
                {p.costs.map((c) => (
                  <tr key={c.payout_pct} className="border-t border-border-subtle">
                    <td className="py-1.5 pr-6">{c.payout_pct} %</td>
                    <td className="py-1.5 pr-6 font-semibold">{c.cost === null ? "refused" : money(c.cost)}</td>
                    <td className="py-1.5 text-p2 text-muted">
                      {c.below_entry ? "under the minimum to start" : c.over_cap ? "over the ladder cost cap" : ""}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}
      </div>
    </Panel>
  );
}

function DiffTable({ diff }: { diff: MoneyCheck["diff"] }) {
  return (
    <table className="w-full text-left text-p1" aria-label="Changes">
      <thead className="text-p2 uppercase tracking-wide text-muted">
        <tr>
          <th className="py-1 pr-3 font-semibold">Setting</th>
          <th className="py-1 pr-3 font-semibold">Now</th>
          <th className="py-1 font-semibold">New</th>
        </tr>
      </thead>
      <tbody>
        {diff.map((d) => (
          <tr key={d.key} className="border-t border-border-subtle">
            <td className="py-1 pr-3">
              {d.label}
              {d.raises_risk ? (
                <span className="ml-2">
                  <Tag tone="warning">more risk</Tag>
                </span>
              ) : null}
            </td>
            <td className="py-1 pr-3 text-muted">{showValue(d.key, d.old)}</td>
            <td className="py-1 font-semibold text-fg">{showValue(d.key, d.new)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function NumberField({ k, label, form, set, error, help, step = "any" }: { k: MoneyKey; label: string; form: Form; set: (k: MoneyKey, v: string) => void; error?: string; help?: string; step?: string }) {
  return (
    <Field id={`money-${k}`} label={label} type="number" inputMode="decimal" step={step} value={form[k]} onChange={(e) => set(k, e.target.value)} error={error ?? null} help={help} />
  );
}

function MoneyForm({ settings, meta }: { settings: MoneySettings; meta: MoneyMeta }) {
  const qc = useQueryClient();
  const initial = useMemo(() => toForm(settings.values, meta.defaults), [settings.values, meta.defaults]);
  const [form, setForm] = useState<Form>(initial.form);
  const [on, setOn] = useState<CapsOn>(initial.on);
  const [payout, setPayout] = useState(85);
  const [checked, setChecked] = useState<{ key: string; data: MoneyCheck } | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const { values, bad } = toValues(form, on, meta.caps);
  const payload = JSON.stringify(values);
  const acc = settings.account;
  const isReal = acc.kind === "real";

  useEffect(() => {
    if (bad.length) return;
    const ctl = new AbortController();
    const t = setTimeout(() => {
      apiFetch<MoneyCheck>(`/api/money/${acc.id}/preview`, {
        method: "POST",
        body: { values: JSON.parse(payload) as MoneyValues, payout_pct: payout },
        signal: ctl.signal,
      })
        .then((data) => setChecked({ key: `${payout}|${payload}`, data }))
        .catch((err: unknown) => {
          if (!ctl.signal.aborted) setError(errorText(err, "Could not calculate the preview."));
        });
    }, CHECK_DELAY_MS);
    return () => {
      clearTimeout(t);
      ctl.abort();
    };
  }, [payload, payout, acc.id, bad.length]);

  function set(k: MoneyKey, v: string) {
    setDone(null);
    setError(null);
    setForm((f) => ({ ...f, [k]: v }));
  }

  function toggleCap(k: MoneyKey) {
    setDone(null);
    setOn((o) => ({ ...o, [k]: !o[k] }));
    if (!form[k]) setForm((f) => ({ ...f, [k]: String(k === "daily_profit_target" || k === "daily_loss_stop" ? 50 : 500) }));
  }

  // a preview answers one exact form state: anything older must not drive the diff or the save
  const fresh = checked?.key === `${payout}|${payload}`;
  const check = checked?.data ?? null;
  const serverErrors = fresh && check ? Object.keys(check.errors).length > 0 : false;
  const invalid = bad.length > 0 || serverErrors;
  const current = fresh && check && !invalid ? check : null;
  const canSave = current !== null && current.diff.length > 0 && !busy;
  const errs: Partial<Record<MoneyKey, string>> = { ...(check?.errors ?? {}) };
  for (const k of bad) errs[k] = "Enter a number.";

  async function saveNow(typed: string) {
    setConfirming(false);
    setBusy(true);
    setError(null);
    try {
      const saved = await apiFetch<MoneySettings>(`/api/money/${acc.id}`, {
        method: "PUT",
        body: { values, expected_version: settings.version, ...(typed ? { confirm: typed } : {}) },
      });
      setDone(`Saved as version ${saved.version}. New ladders will use it once the bot reads the dashboard.`);
      await qc.invalidateQueries({ queryKey: ["money", acc.id] });
      await qc.invalidateQueries({ queryKey: ["money-history", acc.id] });
    } catch (err) {
      setError(errorText(err, "Could not save the settings."));
    } finally {
      setBusy(false);
    }
  }

  const levels = Array.from({ length: meta.max_levels + 1 }, (_, i) => i);
  return (
    <div className="flex flex-col gap-4">
      <Panel title="Stake and Martingale">
        <div className="grid gap-4 sm:grid-cols-3">
          <NumberField k="base_stake" label="Base stake ($)" step="0.01" form={form} set={set} error={errs.base_stake} help="Level 0 stake" />
          <div className="flex flex-col gap-1.5">
            <label htmlFor="money-expiry_mode" className="text-p3 text-fg">
              Expiry source
            </label>
            <select
              id="money-expiry_mode"
              value={form.expiry_mode || "signal"}
              onChange={(e) => set("expiry_mode", e.target.value)}
              className="h-11 rounded-md border border-border bg-sunken px-3 text-p1 text-fg"
            >
              <option value="signal">{showValue("expiry_mode", "signal")}</option>
              <option value="fixed">{showValue("expiry_mode", "fixed")} (override)</option>
            </select>
            <p className="text-p2 text-subtle">
              {form.expiry_mode === "fixed"
                ? "Every ladder uses the expiry below and enters on its marks."
                : "Signal first, then the channel's default expiry (Channels page), then the expiry below. Entries go on the next mark of that expiry (1 min: next minute, 5 min: :00/:05, 1 h: next hour)."}
            </p>
          </div>
          <div className="flex flex-col gap-1.5">
            <label htmlFor="money-expiry_s" className="text-p3 text-fg">
              {form.expiry_mode === "fixed" ? "Expiry" : "Expiry when a signal has none"}
            </label>
            <select
              id="money-expiry_s"
              value={form.expiry_s}
              onChange={(e) => set("expiry_s", e.target.value)}
              className="h-11 rounded-md border border-border bg-sunken px-3 text-p1 text-fg"
            >
              {meta.expiries.map((e) => (
                <option key={e} value={String(e)}>
                  {showValue("expiry_s", e)}
                </option>
              ))}
            </select>
            {errs.expiry_s ? <p className="text-p2 text-danger">{errs.expiry_s}</p> : null}
          </div>
          <div className="flex flex-col gap-1.5">
            <label htmlFor="money-max_level" className="text-p3 text-fg">
              Martingale levels
            </label>
            <select
              id="money-max_level"
              value={form.max_level}
              onChange={(e) => set("max_level", e.target.value)}
              className="h-11 rounded-md border border-border bg-sunken px-3 text-p1 text-fg"
            >
              {levels.map((l) => (
                <option key={l} value={String(l)}>
                  {showValue("max_level", l)}
                </option>
              ))}
            </select>
          </div>
        </div>
        <p className="mt-3 text-p2 text-subtle">
          After a loss the next stake is (losses so far + base x payout) / payout, so any win recovers every loss and nets about base x payout.
        </p>
      </Panel>
      <Panel title="Payout rules">
        <div className="grid gap-4 sm:grid-cols-2">
          <NumberField k="min_entry_payout_pct" label="Minimum payout to start (%)" form={form} set={set} error={errs.min_entry_payout_pct} help="A new ladder only starts at or above this" />
          <NumberField k="hold_below_pct" label="Hold below payout (%)" form={form} set={set} error={errs.hold_below_pct} help="A running ladder waits below this and resumes at the same level on a later 5-minute mark" />
          <NumberField k="hold_max_h" label="Hold time limit (hours)" form={form} set={set} error={errs.hold_max_h} help="After this the ladder stops and keeps its losses" />
          <NumberField k="min_payout_pct" label="Hard payout floor (%)" form={form} set={set} error={errs.min_payout_pct} help="The bot never opens a first order under this" />
        </div>
      </Panel>
      <Panel title="Caps">
        <div className="grid gap-4 sm:grid-cols-2">
          {meta.caps.map((k) => (
            <div key={k} className="flex flex-col gap-2">
              <div className="flex items-center gap-2 text-p3">
                <Switch on={Boolean(on[k])} label={`${meta.labels[k]} ${on[k] ? "on" : "off"}`} onChange={() => toggleCap(k)} />
                {meta.labels[k]}
                {on[k] ? null : <span className="text-p2 text-muted">off</span>}
              </div>
              {on[k] ? (
                <NumberField
                  k={k}
                  label={`${meta.labels[k]} ($)`}
                  step="0.01"
                  form={form}
                  set={set}
                  error={errs[k]}
                  help={
                    k === "daily_loss_stop"
                      ? "No new ladders for the rest of the UTC day once the day's P&L is at or below minus this"
                      : k === "daily_profit_target"
                        ? "No new ladders for the rest of the UTC day once the day's P&L reaches this"
                        : k === "max_ladder_cost"
                          ? "A ladder only starts if a full loss at its payout costs no more"
                          : "Total stake open across all ladders"
                  }
                />
              ) : null}
            </div>
          ))}
        </div>
      </Panel>
      <PreviewView check={check} invalid={invalid} payout={payout} setPayout={setPayout} meta={meta} />
      {error ? <Alert>{error}</Alert> : null}
      {done ? <Alert tone="success">{done}</Alert> : null}
      <div className="flex flex-wrap items-center gap-3">
        <Button disabled={!canSave} onClick={() => setConfirming(true)}>
          {busy ? "Saving" : "Review and save"}
        </Button>
        {current && current.diff.length === 0 ? <span className="text-p2 text-muted">No changes.</span> : null}
        <span className="text-p2 text-muted">
          {isReal ? "REAL account: saving asks for a 2FA code." : "Applies to new ladders only."}
        </span>
      </div>
      {confirming && current ? (
        <ConfirmDialog
          title={isReal ? `Change money settings of REAL account "${acc.label}"?` : `Save money settings of "${acc.label}"?`}
          confirmLabel="Save"
          danger={isReal && current.needs_confirm}
          typeToConfirm={current.needs_confirm ? acc.label : undefined}
          onCancel={() => setConfirming(false)}
          onConfirm={(typed) => void saveNow(typed)}
        >
          <DiffTable diff={current.diff} />
          <p className="mt-3">
            The new version applies to ladders that start after it. Running ladders finish on the settings they started with.
          </p>
          {current.needs_confirm ? <p className="mt-2 text-warning">This change raises the risk on real money.</p> : null}
        </ConfirmDialog>
      ) : null}
    </div>
  );
}

// the server's default page size of the history endpoints
const HISTORY_PAGE = 100;

function History({ accountId, meta }: { accountId: number; meta: MoneyMeta }) {
  const hist = useInfiniteQuery({
    queryKey: ["money-history", accountId],
    initialPageParam: null as number | null,
    queryFn: ({ pageParam, signal }) => getJson<MoneyVersion[]>(pagedUrl(`/api/money/${accountId}/history`, pageParam), signal),
    getNextPageParam: (last) => nextBefore(last, HISTORY_PAGE, (h) => h.version),
  });
  if (hist.isError) return <Alert>Could not load the history.</Alert>;
  if (!hist.data) return <p className="text-p1 text-muted">Loading the history</p>;
  const versions = hist.data.pages.flat();
  if (versions.length === 0) return <p className="text-p1 text-muted">Nothing saved yet: the defaults (today&apos;s demo bot settings) apply.</p>;
  return (
    <div>
    <ol className="flex flex-col gap-2" aria-label="Versions">
      {versions.map((h) => (
        <li key={h.version} className="rounded-md border border-border-subtle bg-surface-raised p-3 text-p1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-semibold">Version {h.version}</span>
            <span className="text-muted">
              {when(h.created_at)}, {h.source === "import" ? "imported from config.json" : (h.created_by ?? "deleted user")}
            </span>
          </div>
          <div className="mt-1 text-p2 text-muted">
            {h.changed.length
              ? h.changed.map((k) => `${meta.labels[k]} ${showValue(k, h.values[k])}`).join(", ")
              : "Same values as before"}
          </div>
        </li>
      ))}
    </ol>
      {hist.hasNextPage ? (
        <div className="mt-2">
          <Button variant="secondary" onClick={() => void hist.fetchNextPage()} disabled={hist.isFetchingNextPage}>
            Load older versions
          </Button>
        </div>
      ) : null}
    </div>
  );
}

function ExportView() {
  const exp = useQuery({ queryKey: ["money-export"], queryFn: ({ signal }) => getJson<MoneyExport>("/api/money/export", signal) });
  if (exp.isError) return <Alert>Could not build the export.</Alert>;
  if (!exp.data) return <p className="text-p1 text-muted">Building the export</p>;
  return (
    <div className="flex flex-col gap-4" aria-label="Money export">
      <p className="text-p1 text-muted">
        The po-demo config.json each account WOULD give (channels plus money keys), to compare with the live file. Nothing is written.
        Caps that are off are written as 100000, as in the live file.
      </p>
      {exp.data.accounts.map((a) => (
        <section key={a.account_id}>
          <h3 className="mb-1 text-p3 font-semibold">
            {a.account_label} ({a.user_email}), version {a.version}
          </h3>
          <p className="mb-2 text-p2 text-subtle">
            The bot reads today: {a.bot_reads_today.join(", ")}. Ignored until Epic 8: {a.bot_ignores_today.join(", ")}. Dashboard only:{" "}
            {Object.entries(a.dashboard_only)
              .map(([k, v]) => `${k} ${v === null ? "off" : v}`)
              .join(", ")}
            .
          </p>
          <pre className="overflow-x-auto rounded-md border border-border-subtle bg-sunken p-3 font-mono text-p2">{a.config_json}</pre>
        </section>
      ))}
    </div>
  );
}

function AccountMoney({ accountId, meta }: { accountId: number; meta: MoneyMeta }) {
  const settings = useQuery({
    queryKey: ["money", accountId],
    queryFn: ({ signal }) => getJson<MoneySettings>(`/api/money/${accountId}`, signal),
  });
  if (settings.isError) return <Alert>Could not load the settings of this account.</Alert>;
  if (!settings.data) return <p className="rounded-md border border-border-subtle bg-surface p-4 text-p1 text-muted">Loading the settings</p>;
  const s = settings.data;
  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-2 text-p1 text-muted">
        <Tag tone={s.account.kind === "real" ? "danger" : "primary"}>{s.account.kind.toUpperCase()}</Tag>
        {s.is_default
          ? "Defaults (today's demo bot settings), not saved yet"
          : `Version ${s.version}, saved ${s.saved_at ? when(s.saved_at) : ""} by ${s.source === "import" ? "the import" : (s.saved_by ?? "a deleted user")}`}
      </div>
      <MoneyForm key={`${accountId}-${s.version}`} settings={s} meta={meta} />
      <Panel title="History">
        <History accountId={accountId} meta={meta} />
      </Panel>
    </div>
  );
}

/** Money page: per PO account (the caller's; the owner: all), the money and Martingale settings with a live stake
 *  preview from the bot's own math, a diff and confirmation before saving, the version history and the export. */
export function MoneyClient({ initialAccount }: { initialAccount?: number }) {
  const accounts = useQuery({ queryKey: ["po-accounts"], queryFn: ({ signal }) => getJson<PoAccount[]>("/api/po-accounts", signal) });
  const meta = useQuery({ queryKey: ["money-meta"], queryFn: ({ signal }) => getJson<MoneyMeta>("/api/money/meta", signal), staleTime: 300_000 });
  const [picked, setPicked] = useState<number | null>(initialAccount ?? null);
  const [showExport, setShowExport] = useState(false);

  if (accounts.isError || meta.isError) return <Alert>Could not load the accounts. Try again in a minute.</Alert>;
  if (!accounts.data || !meta.data) return <p className="rounded-md border border-border-subtle bg-surface p-4 text-p1 text-muted">Loading accounts</p>;
  if (accounts.data.length === 0) return <p className="text-p1 text-muted">Add a Pocket Option account first.</p>;
  const id = accounts.data.some((a) => a.id === picked) ? (picked as number) : accounts.data[0].id;
  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-end gap-3">
        <div className="flex flex-col gap-1.5">
          <label htmlFor="money-account" className="text-p3 text-fg">
            Account
          </label>
          <select
            id="money-account"
            value={id}
            onChange={(e) => setPicked(Number(e.target.value))}
            className="h-11 min-w-64 rounded-md border border-border bg-sunken px-3 text-p1 text-fg"
          >
            {accounts.data.map((a) => (
              <option key={a.id} value={a.id}>
                {a.label} ({a.kind.toUpperCase()}, {a.user_email})
              </option>
            ))}
          </select>
        </div>
        <Button variant="secondary" onClick={() => setShowExport(!showExport)}>
          {showExport ? "Hide export" : "Export"}
        </Button>
      </div>
      {showExport ? (
        <Panel title="Export for comparison">
          <ExportView />
        </Panel>
      ) : null}
      <AccountMoney key={id} accountId={id} meta={meta.data} />
    </div>
  );
}
