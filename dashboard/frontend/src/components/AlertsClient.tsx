"use client";

import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { useMe } from "@/components/AuthGate";
import { apiFetch, getJson, type PoAccount, type UserRow } from "@/lib/api";
import {
  parseThreshold,
  TELEGRAM_STATUS,
  thresholdText,
  type AlertItem,
  type AlertList,
  type AlertPrefs,
  type AlertRuleMeta,
  type AlertRules,
  type AlertsMeta,
  type LinkCode,
} from "@/lib/alerts";
import { errorText } from "@/lib/auth";
import { when } from "@/lib/format";
import { nextBefore, pagedUrl } from "@/lib/paging";

import { Switch } from "./controls";
import { Alert, Button, Field, Panel, Tag } from "./ui";

const LINK_POLL_MS = 5_000;
const LIST_POLL_MS = 30_000;
// the server's default page size of /api/alerts (alerts LIST_LIMIT)
const ALERTS_PAGE = 100;

function TelegramPanel({ prefs, meta }: { prefs: AlertPrefs; meta: AlertsMeta }) {
  const qc = useQueryClient();
  const [code, setCode] = useState<LinkCode | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const tg = prefs.telegram;
  // while a code is out, re-read the link state so the page flips to "Linked" once the bot has the code
  useQuery({
    queryKey: ["alert-prefs"],
    queryFn: ({ signal }) => getJson<AlertPrefs>("/api/alerts/prefs", signal),
    enabled: code !== null && !tg.linked,
    refetchInterval: LINK_POLL_MS,
  });

  async function getCode() {
    setBusy(true);
    setError(null);
    try {
      setCode(await apiFetch<LinkCode>("/api/alerts/telegram/code", { method: "POST" }));
    } catch (e) {
      setError(errorText(e, "Could not create a code. Try again."));
    } finally {
      setBusy(false);
    }
  }

  async function unlink() {
    setBusy(true);
    setError(null);
    try {
      qc.setQueryData(["alert-prefs"], await apiFetch<AlertPrefs>("/api/alerts/telegram", { method: "DELETE" }));
      setCode(null);
    } catch (e) {
      setError(errorText(e, "Could not unlink. Try again."));
    } finally {
      setBusy(false);
    }
  }

  if (!tg.configured) {
    return (
      <Alert tone="warning">
        The Telegram alerts bot is not set up on this dashboard yet. Alerts still appear in the list below.
      </Alert>
    );
  }
  const bot = tg.bot_username ? `@${tg.bot_username}` : "the alerts bot";
  return (
    <div className="flex flex-col gap-3">
      {tg.linked ? (
        <div className="flex flex-wrap items-center gap-3 text-p1">
          <Tag tone="success">Linked</Tag>
          <span className="text-muted">
            Chat {tg.chat}
            {tg.linked_at ? `, since ${when(tg.linked_at)}` : ""}
            {tg.via === "owner" ? ", set by the owner" : ""}
          </span>
          <Button variant="secondary" disabled={busy} onClick={() => void unlink()}>
            Unlink
          </Button>
        </div>
      ) : code ? (
        <div className="flex flex-col gap-2 text-p1" aria-live="polite">
          <p>
            Send this code to {bot} in Telegram within {Math.round(meta.link_code_ttl_s / 60)} minutes:
          </p>
          <p className="font-mono text-h3 font-bold tracking-widest" data-testid="link-code">
            {code.code}
          </p>
          {code.link ? (
            <a className="text-primary-3 underline" href={code.link} target="_blank" rel="noreferrer">
              Open {bot} and press Start
            </a>
          ) : null}
          <p className="text-p2 text-muted">This page checks every few seconds and shows the link once the bot has the code.</p>
        </div>
      ) : (
        <div className="flex flex-wrap items-center gap-3">
          <Tag>Not linked</Tag>
          <Button disabled={busy} onClick={() => void getCode()}>
            Link Telegram
          </Button>
          <span className="text-p2 text-muted">You get a one-time code to send to {bot}.</span>
        </div>
      )}
      {error ? <Alert>{error}</Alert> : null}
    </div>
  );
}

function DeliveryPanel({ prefs, meta }: { prefs: AlertPrefs; meta: AlertsMeta }) {
  const qc = useQueryClient();
  const [quiet, setQuiet] = useState(prefs.quiet_start !== null);
  const [start, setStart] = useState(prefs.quiet_start ?? "22:00");
  const [end, setEnd] = useState(prefs.quiet_end ?? "07:00");
  const [tz, setTz] = useState(prefs.tz);
  const [perHour, setPerHour] = useState(String(prefs.max_per_hour));
  const [msg, setMsg] = useState<{ tone: "success" | "danger"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [lo, hi] = meta.max_per_hour;
  const n = Number(perHour);
  const badRate = !Number.isInteger(n) || n < lo || n > hi;

  async function save() {
    setBusy(true);
    setMsg(null);
    try {
      const body = { quiet_start: quiet ? start : null, quiet_end: quiet ? end : null, tz: tz.trim() || "UTC", max_per_hour: n };
      qc.setQueryData(["alert-prefs"], await apiFetch<AlertPrefs>("/api/alerts/prefs", { method: "PUT", body }));
      setMsg({ tone: "success", text: "Saved." });
    } catch (e) {
      setMsg({ tone: "danger", text: errorText(e, "Could not save. Check the form.") });
    } finally {
      setBusy(false);
    }
  }

  async function test() {
    setBusy(true);
    setMsg(null);
    try {
      const a = await apiFetch<AlertItem>("/api/alerts/test", { method: "POST" });
      void qc.invalidateQueries({ queryKey: ["alerts"] });
      setMsg({ tone: "success", text: `Test alert added to the list, ${TELEGRAM_STATUS[a.telegram]}.` });
    } catch (e) {
      setMsg({ tone: "danger", text: errorText(e, "Could not send a test alert.") });
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex flex-col gap-4">
      <div className="flex items-center gap-3">
        <Switch on={quiet} label="Quiet hours" onChange={() => setQuiet(!quiet)} />
        <span className="text-p1">Quiet hours: no Telegram messages in this window (alerts still appear in the list)</span>
      </div>
      {quiet ? (
        <div className="grid gap-3 sm:grid-cols-3">
          <Field id="quiet-start" label="From" type="time" value={start} onChange={(e) => setStart(e.target.value)} />
          <Field id="quiet-end" label="To" type="time" value={end} onChange={(e) => setEnd(e.target.value)} />
          <Field id="quiet-tz" label="Time zone" value={tz} onChange={(e) => setTz(e.target.value)} help="e.g. Europe/Berlin or UTC" />
        </div>
      ) : null}
      <div className="max-w-xs">
        <Field
          id="per-hour"
          label="Telegram messages per hour, at most"
          type="number"
          min={lo}
          max={hi}
          value={perHour}
          onChange={(e) => setPerHour(e.target.value)}
          error={badRate ? `Between ${lo} and ${hi}.` : null}
        />
      </div>
      {msg ? <Alert tone={msg.tone}>{msg.text}</Alert> : null}
      <div className="flex flex-wrap gap-3">
        <Button disabled={busy || badRate} onClick={() => void save()}>
          Save delivery settings
        </Button>
        <Button variant="secondary" disabled={busy} onClick={() => void test()}>
          Send test alert
        </Button>
        <span className="self-center text-p2 text-muted">At most one test every {meta.test_min_interval_s} s.</span>
      </div>
    </div>
  );
}

type Row = { enabled: boolean; raw: string };

function RulesForm({ data, meta }: { data: AlertRules; meta: AlertsMeta }) {
  const qc = useQueryClient();
  const init = () => Object.fromEntries(data.rules.map((r) => [r.rule, { enabled: r.enabled, raw: r.threshold === null ? "" : String(r.threshold) }]));
  const [rows, setRows] = useState<Record<string, Row>>(init);
  const [msg, setMsg] = useState<{ tone: "success" | "danger"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const byKey = Object.fromEntries(meta.rules.map((m) => [m.key, m])) as Record<string, AlertRuleMeta>;
  const errors = Object.fromEntries(meta.rules.map((m) => [m.key, rows[m.key]?.enabled ? parseThreshold(m, rows[m.key].raw).error : null]));
  const invalid = Object.values(errors).some(Boolean);
  const dirty = data.rules.some((r) => {
    const row = rows[r.rule];
    return row.enabled !== r.enabled || (byKey[r.rule].threshold_label !== null && row.raw !== (r.threshold === null ? "" : String(r.threshold)));
  });

  function set(key: string, patch: Partial<Row>) {
    setRows((old) => ({ ...old, [key]: { ...old[key], ...patch } }));
    setMsg(null);
  }

  async function save() {
    setBusy(true);
    setMsg(null);
    try {
      const rules = meta.rules.map((m) => {
        const p = parseThreshold(m, rows[m.key].raw);
        return { rule: m.key, enabled: rows[m.key].enabled, threshold: m.threshold_label === null || p.error ? null : p.value };
      });
      const out = await apiFetch<AlertRules>(`/api/alerts/rules/${data.account.id}`, { method: "PUT", body: { rules } });
      qc.setQueryData(["alert-rules", data.account.id], out);
      setMsg({ tone: "success", text: "Rules saved. They apply from the next check (within a minute)." });
    } catch (e) {
      setMsg({ tone: "danger", text: errorText(e, "Could not save the rules.") });
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex flex-col gap-3">
      {!data.account.is_mine ? (
        <Alert tone="warning">
          This is {data.account.user_email}&apos;s account. Rules you switch on here send alerts to you, not to them.
        </Alert>
      ) : null}
      {!data.account.enabled ? <p className="text-p2 text-muted">This account is switched off: no alerts until it is on.</p> : null}
      <ul className="flex flex-col divide-y divide-border-subtle" aria-label="Alert rules">
        {meta.rules.map((m) => {
          const row = rows[m.key];
          return (
            <li key={m.key} className="flex flex-wrap items-start gap-4 py-3">
              <Switch on={row.enabled} label={m.label} onChange={() => set(m.key, { enabled: !row.enabled })} />
              <div className="min-w-56 flex-1">
                <div className="text-p1 font-semibold">{m.label}</div>
                <div className="text-p2 text-muted">{m.help}</div>
              </div>
              {m.threshold_label !== null ? (
                <div className="w-44">
                  <Field
                    id={`thr-${m.key}`}
                    label={`${m.threshold_label} (${m.unit})`}
                    type="number"
                    step={m.integer ? 1 : 0.01}
                    min={m.min ?? undefined}
                    max={m.max ?? undefined}
                    value={row.raw}
                    disabled={!row.enabled}
                    onChange={(e) => set(m.key, { raw: e.target.value })}
                    error={errors[m.key]}
                    help={`default ${thresholdText(m, m.default)}`}
                  />
                </div>
              ) : null}
            </li>
          );
        })}
      </ul>
      {msg ? <Alert tone={msg.tone}>{msg.text}</Alert> : null}
      <div className="flex items-center gap-3">
        <Button disabled={busy || invalid || !dirty} onClick={() => void save()}>
          Save rules
        </Button>
        {!dirty ? <span className="text-p2 text-muted">No changes.</span> : null}
      </div>
    </div>
  );
}

function AccountRules({ accountId, meta }: { accountId: number; meta: AlertsMeta }) {
  const rules = useQuery({
    queryKey: ["alert-rules", accountId],
    queryFn: ({ signal }) => getJson<AlertRules>(`/api/alerts/rules?account_id=${accountId}`, signal),
  });
  if (rules.isError) return <Alert>Could not load the rules of this account.</Alert>;
  if (!rules.data) return <p className="text-p1 text-muted">Loading the rules</p>;
  return <RulesForm key={JSON.stringify(rules.data.rules)} data={rules.data} meta={meta} />;
}

function RulesPanel({ meta, initialAccount }: { meta: AlertsMeta; initialAccount?: number }) {
  const accounts = useQuery({ queryKey: ["po-accounts"], queryFn: ({ signal }) => getJson<PoAccount[]>("/api/po-accounts", signal) });
  const [picked, setPicked] = useState<number | null>(initialAccount ?? null);
  if (accounts.isError) return <Alert>Could not load the accounts.</Alert>;
  if (!accounts.data) return <p className="text-p1 text-muted">Loading accounts</p>;
  if (accounts.data.length === 0) return <p className="text-p1 text-muted">Add a Pocket Option account first.</p>;
  const id = accounts.data.some((a) => a.id === picked) ? (picked as number) : accounts.data[0].id;
  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-col gap-1.5">
        <label htmlFor="alerts-account" className="text-p3 text-fg">
          Account
        </label>
        <select
          id="alerts-account"
          value={id}
          onChange={(e) => setPicked(Number(e.target.value))}
          className="h-11 max-w-md rounded-md border border-border bg-sunken px-3 text-p1 text-fg"
        >
          {accounts.data.map((a) => (
            <option key={a.id} value={a.id}>
              {a.label} ({a.kind.toUpperCase()}, {a.user_email})
            </option>
          ))}
        </select>
      </div>
      <AccountRules key={id} accountId={id} meta={meta} />
    </div>
  );
}

function History() {
  const qc = useQueryClient();
  const list = useInfiniteQuery({
    queryKey: ["alerts"],
    initialPageParam: null as number | null,
    queryFn: ({ pageParam, signal }) => getJson<AlertList>(pagedUrl("/api/alerts", pageParam), signal),
    getNextPageParam: (last) => nextBefore(last.items, ALERTS_PAGE, (a) => a.id),
    refetchInterval: LIST_POLL_MS,
  });
  const [error, setError] = useState<string | null>(null);

  async function read(body: { ids?: number[]; all?: boolean }) {
    setError(null);
    try {
      await apiFetch("/api/alerts/read", { method: "POST", body });
      void qc.invalidateQueries({ queryKey: ["alerts"] });
    } catch (e) {
      setError(errorText(e, "Could not mark as read."));
    }
  }

  if (list.isError) return <Alert>Could not load the alerts.</Alert>;
  if (!list.data) return <p className="text-p1 text-muted">Loading the alerts</p>;
  const items = list.data.pages.flatMap((p) => p.items);
  const unread = list.data.pages[0]?.unread ?? 0;
  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-3">
        <span className="text-p1" data-testid="unread">
          {unread === 0 ? "No unread alerts." : `${unread} unread`}
        </span>
        {unread > 0 ? (
          <Button variant="secondary" onClick={() => void read({ all: true })}>
            Mark all read
          </Button>
        ) : null}
      </div>
      {error ? <Alert>{error}</Alert> : null}
      {items.length === 0 ? (
        <p className="text-p1 text-muted">No alerts yet. They appear here when a rule fires, also without Telegram.</p>
      ) : (
        <ol className="flex flex-col gap-2" aria-label="Alert history">
          {items.map((a) => (
            <li
              key={a.id}
              className={`rounded-md border p-3 text-p1 ${a.read_at ? "border-border-subtle bg-surface-raised" : "border-primary-8 bg-primary-9"}`}
            >
              <div className="flex flex-wrap items-center gap-2">
                {!a.read_at ? <span className="h-2 w-2 rounded-full bg-primary" aria-label="unread" /> : null}
                <Tag tone={a.kind === "fire" ? "danger" : a.kind === "resolve" ? "success" : "primary"}>
                  {a.kind === "fire" ? "Alert" : a.kind === "resolve" ? "Resolved" : "Test"}
                </Tag>
                <span className="font-semibold">{a.title}</span>
              </div>
              <p className="mt-1 text-muted">{a.body}</p>
              <div className="mt-1 flex flex-wrap items-center gap-3 text-p2 text-subtle">
                <span>{when(a.created_at)}</span>
                <span>{TELEGRAM_STATUS[a.telegram]}</span>
                {!a.read_at ? (
                  <Button variant="ghost" onClick={() => void read({ ids: [a.id] })}>
                    Mark read
                  </Button>
                ) : null}
              </div>
            </li>
          ))}
        </ol>
      )}
      {list.hasNextPage ? (
        <div>
          <Button variant="secondary" onClick={() => void list.fetchNextPage()} disabled={list.isFetchingNextPage}>
            Load older alerts
          </Button>
        </div>
      ) : null}
    </div>
  );
}

function OwnerChat() {
  const users = useQuery({ queryKey: ["admin-users"], queryFn: ({ signal }) => getJson<UserRow[]>("/api/admin/users", signal) });
  const [user, setUser] = useState<number | null>(null);
  const [chat, setChat] = useState("");
  const [msg, setMsg] = useState<{ tone: "success" | "danger"; text: string } | null>(null);
  if (!users.data) return null;
  const uid = user ?? users.data[0]?.id ?? null;
  const bad = chat.trim() !== "" && !/^-?\d{1,19}$/.test(chat.trim());

  async function save() {
    setMsg(null);
    try {
      const out = await apiFetch<AlertPrefs>(`/api/alerts/users/${uid}/telegram`, {
        method: "PUT",
        body: { chat_id: chat.trim() === "" ? null : Number(chat.trim()) },
      });
      setMsg({ tone: "success", text: out.telegram.linked ? `Saved: chat ${out.telegram.chat}.` : "Chat removed." });
    } catch (e) {
      setMsg({ tone: "danger", text: errorText(e, "Could not save the chat id.") });
    }
  }

  return (
    <div className="flex flex-col gap-3">
      <p className="text-p2 text-muted">
        For a user who cannot use the code: enter their Telegram chat id. Asks for your 2FA code; the bot writes only to this chat. Empty removes it.
      </p>
      <div className="flex flex-wrap items-end gap-3">
        <div className="flex flex-col gap-1.5">
          <label htmlFor="owner-chat-user" className="text-p3 text-fg">
            User
          </label>
          <select
            id="owner-chat-user"
            value={uid ?? ""}
            onChange={(e) => setUser(Number(e.target.value))}
            className="h-11 min-w-56 rounded-md border border-border bg-sunken px-3 text-p1 text-fg"
          >
            {users.data.map((u) => (
              <option key={u.id} value={u.id}>
                {u.email}
              </option>
            ))}
          </select>
        </div>
        <div className="w-56">
          <Field id="owner-chat-id" label="Chat id" inputMode="numeric" value={chat} onChange={(e) => setChat(e.target.value)} error={bad ? "Digits only." : null} />
        </div>
        <Button variant="secondary" disabled={uid === null || bad} onClick={() => void save()}>
          Save chat id
        </Button>
      </div>
      {msg ? <Alert tone={msg.tone}>{msg.text}</Alert> : null}
    </div>
  );
}

/** Alerts page: link Telegram with a one-time code, delivery settings (quiet hours, hourly limit, test alert), rule
 *  switches and thresholds per PO account, the last alerts with read/unread, and (owner) a chat id set by hand. */
export function AlertsClient({ initialAccount }: { initialAccount?: number }) {
  const me = useMe();
  const meta = useQuery({ queryKey: ["alert-meta"], queryFn: ({ signal }) => getJson<AlertsMeta>("/api/alerts/meta", signal), staleTime: 300_000 });
  const prefs = useQuery({ queryKey: ["alert-prefs"], queryFn: ({ signal }) => getJson<AlertPrefs>("/api/alerts/prefs", signal) });

  if (meta.isError || prefs.isError) return <Alert>Could not load the alert settings. Try again in a minute.</Alert>;
  if (!meta.data || !prefs.data) return <p className="rounded-md border border-border-subtle bg-surface p-4 text-p1 text-muted">Loading alert settings</p>;
  return (
    <div className="flex flex-col gap-4">
      <Panel title="Telegram">
        <TelegramPanel prefs={prefs.data} meta={meta.data} />
      </Panel>
      <Panel title="Delivery">
        <DeliveryPanel
          key={[prefs.data.quiet_start, prefs.data.quiet_end, prefs.data.tz, prefs.data.max_per_hour].join("|")}
          prefs={prefs.data}
          meta={meta.data}
        />
      </Panel>
      <Panel title="Rules per account">
        <RulesPanel meta={meta.data} initialAccount={initialAccount} />
      </Panel>
      <Panel title={`Last ${meta.data.list_limit} alerts`}>
        <History />
      </Panel>
      {me.data?.role === "owner" ? (
        <Panel title="Owner: set a user's chat id">
          <OwnerChat />
        </Panel>
      ) : null}
    </div>
  );
}
