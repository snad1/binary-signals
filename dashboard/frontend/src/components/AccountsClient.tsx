"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useState, type FormEvent } from "react";

import { apiFetch, getJson, type PoAccount, type PoAccountsMeta, type PoKind, type UserRow } from "@/lib/api";
import { errorText } from "@/lib/auth";
import { ago, money, when } from "@/lib/format";

import { useMe } from "./AuthGate";
import { ConfirmDialog, Switch } from "./controls";
import { RealOptInPanel } from "./RealMoney";
import { Alert, Button, Field, Panel, Tag } from "./ui";

const ACCOUNTS_KEY = ["po-accounts"];
const BOT_WARNING =
  "If this is the session the demo bot uses, testing will disconnect the bot for a moment: Pocket Option allows one connection per session.";

function lines(text: string): string[] {
  return text
    .split("\n")
    .map((l) => l.trim())
    .filter(Boolean);
}

/** Masked one-line input for a pasted session frame; the parent clears it after every submit. */
function SessionField({ id, value, onChange }: { id: string; value: string; onChange: (v: string) => void }) {
  return (
    <Field
      id={id}
      label="Session frame"
      hint="Pasted once, never shown again"
      type="password"
      autoComplete="off"
      spellCheck={false}
      placeholder='42["auth",{"session":"...","isDemo":1,...}]'
      value={value}
      onChange={(e) => onChange(e.target.value)}
      help={
        <>
          From the browser&apos;s network tab: the websocket frame that starts with <code>{'42["auth"'}</code>. It is stored
          encrypted.
        </>
      }
    />
  );
}

function EndpointsField({ id, value, onChange }: { id: string; value: string; onChange: (v: string) => void }) {
  return (
    <div className="flex flex-col gap-1.5">
      <label htmlFor={id} className="text-p3 text-fg">
        Socket URLs (one per line)
      </label>
      <textarea
        id={id}
        rows={3}
        spellCheck={false}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className="rounded-md border border-border bg-sunken px-3 py-2 font-mono text-p2 text-fg focus:border-primary"
      />
    </div>
  );
}

function AddAccount({ meta, users, meId }: { meta: PoAccountsMeta; users: UserRow[] | null; meId: number }) {
  const qc = useQueryClient();
  const [label, setLabel] = useState("");
  const [kind, setKind] = useState<PoKind>("demo");
  const [frame, setFrame] = useState("");
  const [endpoints, setEndpoints] = useState(meta.default_endpoints.demo.join("\n"));
  const [userId, setUserId] = useState(meId);
  const [tName, setTName] = useState("");
  const [tRef, setTRef] = useState("");
  const [tStart, setTStart] = useState(String(meta.tournament_defaults?.start_balance ?? 100));
  const [tMax, setTMax] = useState(String(meta.tournament_defaults?.max_stake ?? 25));
  const [confirming, setConfirming] = useState(false);
  const isTournament = kind === "tournament";
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  function pickKind(k: PoKind) {
    setKind(k);
    setEndpoints((meta.default_endpoints[k] ?? []).join("\n"));
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (isTournament) setConfirming(true);
    else await send(null);
  }

  async function send(confirm: string | null) {
    setBusy(true);
    setError(null);
    setDone(null);
    const sessionFrame = frame;
    setFrame("");
    try {
      const acc = await apiFetch<PoAccount>("/api/po-accounts", {
        method: "POST",
        body: isTournament
          ? {
              label,
              kind,
              confirm,
              tournament: {
                name: tName,
                ref: tRef.trim() || null,
                start_balance: Number(tStart),
                max_stake: Number(tMax),
              },
            }
          : {
              label,
              kind,
              session_frame: sessionFrame,
              endpoints: lines(endpoints),
              ...(userId !== meId ? { user_id: userId } : {}),
            },
      });
      setDone(`Added "${acc.label}". It is off until you switch it on.`);
      setLabel("");
      await qc.invalidateQueries({ queryKey: ACCOUNTS_KEY });
    } catch (err) {
      setError(errorText(err, "Could not add the account."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Panel title="Add a Pocket Option account">
      <form onSubmit={submit} className="flex flex-col gap-4" aria-label="Add account">
        <div className="grid gap-4 sm:grid-cols-2">
          <Field id="acc-label" label="Name" maxLength={120} value={label} onChange={(e) => setLabel(e.target.value)} />
          <div className="flex flex-col gap-1.5">
            <span className="text-p3 text-fg">Type</span>
            <div className="flex gap-2" role="radiogroup" aria-label="Account type">
              {(users ? (["demo", "real", "tournament"] as const) : (["demo", "real"] as const)).map((k) => (
                <Button
                  key={k}
                  role="radio"
                  aria-checked={kind === k}
                  variant={kind === k ? "primary" : "secondary"}
                  onClick={() => pickKind(k)}
                >
                  {k.toUpperCase()}
                </Button>
              ))}
            </div>
          </div>
        </div>
        {users && !isTournament ? (
          <div className="flex flex-col gap-1.5">
            <label htmlFor="acc-user" className="text-p3 text-fg">
              For user
            </label>
            <select
              id="acc-user"
              value={userId}
              onChange={(e) => setUserId(Number(e.target.value))}
              className="h-11 rounded-md border border-border bg-sunken px-3 text-p1 text-fg"
            >
              {users.map((u) => (
                <option key={u.id} value={u.id}>
                  {u.email}
                </option>
              ))}
            </select>
          </div>
        ) : null}
        {kind === "real" ? (
          <Alert tone="warning">
            REAL accounts trade real money. They are added switched off, and switching one on asks for a 2FA code and the
            account name typed again. Real socket URLs are not confirmed yet: add them only when you know them.
          </Alert>
        ) : null}
        {isTournament ? (
          <>
            <Alert tone="warning">
              Tournament accounts run as a DRY RUN: the bot works out what it would trade in the tournament (in T units,
              from the start balance below) on the demo account&apos;s own signals and results, and never sends an order.
              No session is stored. Adding one asks for a 2FA code and the account name typed again. Re-buys are never
              made. See docs/tournament-mode.md.
            </Alert>
            <div className="grid gap-4 sm:grid-cols-2">
              <Field id="t-name" label="Tournament" maxLength={120} value={tName} onChange={(e) => setTName(e.target.value)} />
              <Field id="t-ref" label="Tournament id (optional)" maxLength={64} value={tRef} onChange={(e) => setTRef(e.target.value)} />
              <Field id="t-start" label="Start balance (T)" inputMode="decimal" value={tStart} onChange={(e) => setTStart(e.target.value)} />
              <Field
                id="t-max"
                label={`Max stake per order (T, at most ${meta.tournament_stake_hard_max ?? 25})`}
                inputMode="decimal"
                value={tMax}
                onChange={(e) => setTMax(e.target.value)}
              />
            </div>
          </>
        ) : (
          <>
            <SessionField id="acc-session" value={frame} onChange={setFrame} />
            <EndpointsField id="acc-endpoints" value={endpoints} onChange={setEndpoints} />
            <p className="text-p2 text-subtle">Allowed hosts: {meta.allowed_domains.join(", ")} (wss:// only).</p>
          </>
        )}
        {error ? <Alert>{error}</Alert> : null}
        {done ? <Alert tone="success">{done}</Alert> : null}
        <div>
          <Button type="submit" disabled={busy || !label.trim() || (isTournament ? !tName.trim() : !frame.trim())}>
            {busy ? "Adding" : "Add account"}
          </Button>
        </div>
      </form>
      {confirming ? (
        <ConfirmDialog
          title="Add a tournament account?"
          confirmLabel="Add"
          danger
          typeToConfirm={label}
          onCancel={() => setConfirming(false)}
          onConfirm={(typed) => {
            setConfirming(false);
            void send(typed);
          }}
        >
          Tournament trading would use your REAL, verified Pocket Option account. This version only runs a dry run and
          never sends an order. You will also be asked for a 2FA code.
        </ConfirmDialog>
      ) : null}
    </Panel>
  );
}

type Dialog = "test" | "enable-real" | "delete" | null;

function AccountCard({ acc, meta, isOwner }: { acc: PoAccount; meta: PoAccountsMeta; isOwner: boolean }) {
  const qc = useQueryClient();
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [dialog, setDialog] = useState<Dialog>(null);
  const [replacing, setReplacing] = useState(false);
  const [frame, setFrame] = useState("");
  const [editing, setEditing] = useState(false);
  const [endpoints, setEndpoints] = useState(acc.endpoints.join("\n"));

  async function act(name: string, path: string, init: Parameters<typeof apiFetch>[1]): Promise<boolean> {
    setBusy(name);
    setError(null);
    try {
      await apiFetch<PoAccount>(path, init);
      await qc.invalidateQueries({ queryKey: ACCOUNTS_KEY });
      return true;
    } catch (err) {
      setError(errorText(err));
      return false;
    } finally {
      setBusy(null);
    }
  }

  const base = `/api/po-accounts/${acc.id}`;

  function toggle() {
    if (acc.enabled) void act("toggle", `${base}/disable`, { method: "POST" });
    else if (acc.kind !== "demo") setDialog("enable-real");
    else void act("toggle", `${base}/enable`, { method: "POST", body: {} });
  }

  function test() {
    if (acc.kind === "demo" && !meta.bot_session_guard) setDialog("test");
    else void act("test", `${base}/test`, { method: "POST" });
  }

  async function replace(e: FormEvent) {
    e.preventDefault();
    const sessionFrame = frame;
    setFrame("");
    if (await act("replace", `${base}/session`, { method: "PUT", body: { session_frame: sessionFrame } })) setReplacing(false);
  }

  async function saveEndpoints(e: FormEvent) {
    e.preventDefault();
    if (await act("endpoints", base, { method: "PATCH", body: { endpoints: lines(endpoints) } })) setEditing(false);
  }

  const t = acc.last_test;
  return (
    <li className="flex flex-col gap-3 rounded-md border border-border-subtle bg-surface-raised p-4" aria-label={acc.label}>
      <div className="flex flex-wrap items-center gap-3">
        <h3 className="text-p3 font-semibold">{acc.label}</h3>
        <Tag tone={acc.kind === "real" ? "danger" : acc.kind === "tournament" ? "warning" : "primary"}>
          {acc.kind.toUpperCase()}
        </Tag>
        {acc.kind === "tournament" ? <Tag tone="neutral">DRY RUN</Tag> : null}
        <div className="ml-auto flex items-center gap-2 text-p2 text-muted">
          {acc.enabled ? "On" : "Off"}
          <Switch
            on={acc.enabled}
            label={`${acc.label} ${acc.enabled ? "on" : "off"}`}
            disabled={busy !== null || (acc.kind !== "tournament" && !acc.has_session)}
            onChange={toggle}
          />
        </div>
      </div>
      {acc.kind === "tournament" && acc.tournament ? (
        <TournamentInfo acc={acc} meta={meta} />
      ) : null}
      {acc.kind === "real" && acc.real ? <RealOptInPanel acc={acc} isOwner={isOwner} /> : null}
      <dl className={`grid gap-x-6 gap-y-1 text-p2 sm:grid-cols-2 ${acc.kind === "tournament" ? "hidden" : ""}`}>
        <div>
          <dt className="inline text-muted">Session: </dt>
          <dd className="inline">
            {acc.has_session && acc.session_fingerprint ? (
              <>
                <code className="font-mono text-fg">{acc.session_fingerprint}</code>
                {acc.session_updated_at ? <span className="text-muted">, set {ago(acc.session_updated_at)}</span> : null}
              </>
            ) : (
              <span className="text-warning">none</span>
            )}
          </dd>
        </div>
        <div>
          <dt className="inline text-muted">Last test: </dt>
          <dd className="inline" data-testid={`last-test-${acc.id}`}>
            {t === null ? (
              "never"
            ) : t.ok ? (
              <span className="text-success">
                OK, balance {money(t.balance)}
                {t.is_demo ? " (demo)" : ""}, {when(t.at)}
              </span>
            ) : t.ok === false ? (
              <span className="text-danger">
                Failed: {t.error ?? "unknown error"} ({when(t.at)})
              </span>
            ) : (
              <span className="text-muted">running since {when(t.at)}</span>
            )}
          </dd>
        </div>
        <div className="sm:col-span-2">
          <dt className="inline text-muted">Socket URLs: </dt>
          <dd className="inline break-all font-mono">{acc.endpoints.length ? acc.endpoints.join(", ") : "none"}</dd>
        </div>
      </dl>
      {error ? <Alert>{error}</Alert> : null}
      {replacing ? (
        <form onSubmit={replace} className="flex flex-col gap-3" aria-label={`Replace session of ${acc.label}`}>
          <SessionField id={`replace-${acc.id}`} value={frame} onChange={setFrame} />
          <div className="flex gap-2">
            <Button type="submit" disabled={busy !== null || !frame.trim()}>
              Save new session
            </Button>
            <Button variant="secondary" onClick={() => {
                setReplacing(false);
                setFrame("");
              }}>
              Cancel
            </Button>
          </div>
        </form>
      ) : null}
      {editing ? (
        <form onSubmit={saveEndpoints} className="flex flex-col gap-3" aria-label={`Socket URLs of ${acc.label}`}>
          <EndpointsField id={`endpoints-${acc.id}`} value={endpoints} onChange={setEndpoints} />
          <div className="flex gap-2">
            <Button type="submit" disabled={busy !== null}>
              Save URLs
            </Button>
            <Button variant="secondary" onClick={() => {
                setEditing(false);
                setEndpoints(acc.endpoints.join("\n"));
              }}>
              Cancel
            </Button>
          </div>
        </form>
      ) : null}
      <div className="flex flex-wrap gap-2">
        {acc.kind === "tournament" ? null : (
          <>
        <Button
          variant="secondary"
          disabled={busy !== null || acc.kind !== "demo" || !acc.has_session}
          title={acc.kind !== "demo" ? "Connection tests run on DEMO accounts only for now" : undefined}
          onClick={test}
        >
          {busy === "test" ? `Testing (up to ${meta.test_timeout_s} s)` : "Test connection"}
        </Button>
        <Button variant="secondary" disabled={busy !== null} onClick={() => setReplacing(true)}>
          Replace session
        </Button>
        <Button variant="secondary" disabled={busy !== null} onClick={() => setEditing(true)}>
          Edit URLs
        </Button>
          </>
        )}
        <Button variant="danger" disabled={busy !== null} onClick={() => setDialog("delete")}>
          Delete
        </Button>
        <Link href={`/money?account=${acc.id}`} className="inline-flex h-10 items-center text-p1 font-semibold text-primary-3 hover:text-primary-2 hover:underline">
          Money settings
        </Link>
      </div>
      {dialog === "test" ? (
        <ConfirmDialog
          title="Test this connection?"
          confirmLabel="Test now"
          onCancel={() => setDialog(null)}
          onConfirm={() => {
            setDialog(null);
            void act("test", `${base}/test`, { method: "POST" });
          }}
        >
          <p>{BOT_WARNING}</p>
          <p className="mt-2">The test only logs in and reads the balance. It never places a trade.</p>
        </ConfirmDialog>
      ) : null}
      {dialog === "enable-real" ? (
        <ConfirmDialog
          title={acc.kind === "tournament" ? "Switch on a tournament account?" : "Switch on a REAL account?"}
          confirmLabel="Switch on"
          danger
          typeToConfirm={acc.label}
          onCancel={() => setDialog(null)}
          onConfirm={(typed) => {
            setDialog(null);
            void act("toggle", `${base}/enable`, { method: "POST", body: { confirm: typed } });
          }}
        >
          {acc.kind === "tournament"
            ? "The tournament worker starts its dry run (it never sends an order in this version). You will also be asked for a 2FA code."
            : "Switching the account on trades nothing by itself: real-money trading also needs the owner's opt-in below. You will also be asked for a 2FA code."}
        </ConfirmDialog>
      ) : null}
      {dialog === "delete" ? (
        <ConfirmDialog
          title={`Delete "${acc.label}"?`}
          confirmLabel="Delete"
          danger
          onCancel={() => setDialog(null)}
          onConfirm={() => {
            setDialog(null);
            void act("delete", base, { method: "DELETE" });
          }}
        >
          The account and its stored session are removed. The audit log keeps a record.
        </ConfirmDialog>
      ) : null}
    </li>
  );
}

function AccountList({ accounts, meta, byUser, isOwner }: { accounts: PoAccount[]; meta: PoAccountsMeta; byUser: boolean; isOwner: boolean }) {
  if (accounts.length === 0) return <p className="text-p1 text-muted">No accounts yet.</p>;
  const groups = new Map<string, PoAccount[]>();
  for (const a of accounts) {
    const key = byUser ? a.user_email : "";
    groups.set(key, [...(groups.get(key) ?? []), a]);
  }
  return (
    <div className="flex flex-col gap-5">
      {[...groups.entries()].map(([email, list]) => (
        <section key={email} className="flex flex-col gap-2" aria-label={email || "Your accounts"}>
          {byUser ? <h3 className="text-p2 font-semibold uppercase tracking-wide text-muted">{email}</h3> : null}
          <ul className="flex flex-col gap-3">
            {list.map((a) => (
              <AccountCard key={a.id} acc={a} meta={meta} isOwner={isOwner} />
            ))}
          </ul>
        </section>
      ))}
    </div>
  );
}

/** Pocket Option accounts page: the caller's accounts (the owner sees everyone's, grouped by user). */
export function AccountsClient() {
  const me = useMe();
  const isOwner = me.data?.role === "owner";
  const accounts = useQuery({ queryKey: ACCOUNTS_KEY, queryFn: ({ signal }) => getJson<PoAccount[]>("/api/po-accounts", signal) });
  const meta = useQuery({
    queryKey: ["po-accounts-meta"],
    queryFn: ({ signal }) => getJson<PoAccountsMeta>("/api/po-accounts/meta", signal),
    staleTime: 300_000,
  });
  const users = useQuery({
    queryKey: ["users"],
    queryFn: ({ signal }) => getJson<UserRow[]>("/api/admin/users", signal),
    enabled: isOwner,
  });

  if (accounts.isError || meta.isError) return <Alert>Could not load the accounts. Try again in a minute.</Alert>;
  if (!accounts.data || !meta.data || !me.data) {
    return <p className="rounded-md border border-border-subtle bg-surface p-4 text-p1 text-muted">Loading accounts</p>;
  }
  return (
    <div className="flex flex-col gap-4">
      <Panel title={isOwner ? "All accounts" : "Your accounts"}>
        <AccountList accounts={accounts.data} meta={meta.data} byUser={isOwner} isOwner={isOwner} />
      </Panel>
      <AddAccount
        meta={meta.data}
        meId={me.data.id}
        users={isOwner ? (users.data?.filter((u) => !u.disabled) ?? null) : null}
      />
    </div>
  );
}

/** A tournament account's tournament, editable by the owner (step-up; the money set must still fit). */
function TournamentInfo({ acc, meta }: { acc: PoAccount; meta: PoAccountsMeta }) {
  const qc = useQueryClient();
  const t = acc.tournament!;
  const [editing, setEditing] = useState(false);
  const [name, setName] = useState(t.name);
  const [ref, setRef] = useState(t.ref ?? "");
  const [start, setStart] = useState(String(t.start_balance));
  const [max, setMax] = useState(String(t.max_stake));
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function save(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await apiFetch<PoAccount>(`/api/po-accounts/${acc.id}/tournament`, {
        method: "PUT",
        body: { name, ref: ref.trim() || null, start_balance: Number(start), max_stake: Number(max) },
      });
      await qc.invalidateQueries({ queryKey: ACCOUNTS_KEY });
      setEditing(false);
    } catch (err) {
      setError(errorText(err, "Could not save the tournament."));
    } finally {
      setBusy(false);
    }
  }

  if (!editing) {
    return (
      <div className="flex flex-wrap items-center gap-x-6 gap-y-1 text-p2">
        <span>
          <span className="text-muted">Tournament: </span>
          {t.name}
          {t.ref ? <span className="text-muted"> (id {t.ref})</span> : null}
        </span>
        <span>
          <span className="text-muted">Start balance: </span>
          {money(t.start_balance, "T")}
        </span>
        <span>
          <span className="text-muted">Max stake: </span>
          {money(t.max_stake, "T")}
        </span>
        <Button variant="secondary" onClick={() => setEditing(true)}>
          Edit tournament
        </Button>
      </div>
    );
  }
  return (
    <form onSubmit={save} className="flex flex-col gap-3" aria-label={`Tournament of ${acc.label}`}>
      <div className="grid gap-4 sm:grid-cols-2">
        <Field id={`tn-${acc.id}`} label="Tournament" maxLength={120} value={name} onChange={(e) => setName(e.target.value)} />
        <Field id={`tr-${acc.id}`} label="Tournament id (optional)" maxLength={64} value={ref} onChange={(e) => setRef(e.target.value)} />
        <Field id={`ts-${acc.id}`} label="Start balance (T)" inputMode="decimal" value={start} onChange={(e) => setStart(e.target.value)} />
        <Field
          id={`tm-${acc.id}`}
          label={`Max stake per order (T, at most ${meta.tournament_stake_hard_max ?? 25})`}
          inputMode="decimal"
          value={max}
          onChange={(e) => setMax(e.target.value)}
        />
      </div>
      {error ? <Alert>{error}</Alert> : null}
      <div className="flex gap-2">
        <Button type="submit" disabled={busy || !name.trim()}>
          Save tournament
        </Button>
        <Button variant="secondary" onClick={() => setEditing(false)}>
          Cancel
        </Button>
      </div>
    </form>
  );
}
