"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import {
  apiFetch,
  getJson,
  type Channel,
  type ChannelFormat,
  type ChannelSamples,
  type ChannelsExport,
  type ChannelsMeta,
  type ChannelStatus,
  type ParsedSample,
  type TradingAccount,
  type UnmarkedOtc,
} from "@/lib/api";
import { errorText } from "@/lib/auth";

import { useMe } from "./AuthGate";
import { ConfirmDialog, Switch } from "./controls";
import { Alert, Button, Field, Panel, Tag, type Tone } from "./ui";

const CHANNELS_KEY = ["channels"];
const TRADING_KEY = ["channels-trading"];

const STATUS: Record<ChannelStatus, { tone: Tone; text: string }> = {
  recording: { tone: "success", text: "Recording" },
  onboarding: { tone: "warning", text: "Onboarding" },
  archived: { tone: "neutral", text: "Archived" },
};

const FORMATS: { value: ChannelFormat; text: string }[] = [
  { value: "generic", text: "Generic card" },
  { value: "po_signal_bot", text: "PO signal bot" },
  { value: "custom", text: "Custom template" },
];

const formatText = (f: ChannelFormat) => FORMATS.find((x) => x.value === f)?.text ?? f;

/** Pasted samples are separated by a line holding only `---`. */
export function splitSamples(text: string): string[] {
  return text
    .split(/^\s*-{3,}\s*$/m)
    .map((s) => s.trim())
    .filter(Boolean);
}

/** "2026-11-28T01:30:00-03:00" -> "01:30 (-03:00)"; "...+00:00" -> "04:30 UTC". */
export function clockText(iso: string): string {
  const hm = iso.slice(11, 16);
  const off = iso.slice(19);
  return off === "+00:00" || off === "Z" ? `${hm} UTC` : `${hm} (${off})`;
}

function lines(text: string): string[] {
  return text
    .split("\n")
    .map((l) => l.trim())
    .filter(Boolean);
}

const SELECT = "h-11 rounded-md border border-border bg-sunken px-3 text-p1 text-fg";
const TEXTAREA = "rounded-md border border-border bg-sunken px-3 py-2 font-mono text-p2 text-fg focus:border-primary";

interface Settings {
  tz: string;
  format: ChannelFormat;
  templates: string;
  expiry_s: number;
  max_mg: number;
  unmarked_otc: UnmarkedOtc;
}

/** Timezone, format, templates and the parser numbers: shared by the add form and the onboarding drawer. */
function SettingsFields({ id, value, onChange }: { id: string; value: Settings; onChange: (v: Settings) => void }) {
  const set = (patch: Partial<Settings>) => onChange({ ...value, ...patch });
  return (
    <div className="flex flex-col gap-4">
      <div className="grid gap-4 sm:grid-cols-2">
        <Field
          id={`${id}-tz`}
          label="Timezone"
          hint="UTC-4 or America/New_York"
          value={value.tz}
          onChange={(e) => set({ tz: e.target.value })}
          help="The time zone the channel writes its times in, when a post does not say."
        />
        <div className="flex flex-col gap-1.5">
          <span className="text-p3 text-fg">Format</span>
          <div className="flex flex-wrap gap-2" role="radiogroup" aria-label="Format">
            {FORMATS.map((f) => (
              <Button
                key={f.value}
                role="radio"
                aria-checked={value.format === f.value}
                variant={value.format === f.value ? "primary" : "secondary"}
                onClick={() => set({ format: f.value })}
              >
                {f.text}
              </Button>
            ))}
          </div>
        </div>
      </div>
      {value.format === "custom" ? (
        <div className="flex flex-col gap-1.5">
          <label htmlFor={`${id}-templates`} className="text-p3 text-fg">
            Templates (one regex per line)
          </label>
          <textarea
            id={`${id}-templates`}
            rows={3}
            spellCheck={false}
            value={value.templates}
            onChange={(e) => set({ templates: e.target.value })}
            className={TEXTAREA}
          />
          <p className="text-p2 text-subtle">
            Each line needs the groups (?P&lt;asset&gt;...), (?P&lt;direction&gt;...) and (?P&lt;time&gt;...); optional expiry and tz. Posts are
            matched in upper case.
          </p>
        </div>
      ) : null}
      <div className="grid gap-4 sm:grid-cols-3">
        <Field
          id={`${id}-expiry`}
          label="Default expiry (s)"
          type="number"
          min={5}
          value={value.expiry_s}
          onChange={(e) => set({ expiry_s: Number(e.target.value) })}
          help="Used when a post states no expiry. A post's own expiry (M1, M5, H1) always wins, unless the Money page fixes one length."
        />
        <Field
          id={`${id}-mg`}
          label="Martingale levels"
          type="number"
          min={0}
          max={10}
          value={value.max_mg}
          onChange={(e) => set({ max_mg: Number(e.target.value) })}
        />
        <div className="flex flex-col gap-1.5">
          <label htmlFor={`${id}-otc`} className="text-p3 text-fg">
            Pairs without OTC
          </label>
          <select
            id={`${id}-otc`}
            value={value.unmarked_otc}
            onChange={(e) => set({ unmarked_otc: e.target.value as UnmarkedOtc })}
            className={SELECT}
          >
            <option value="never">Real market</option>
            <option value="weekend">OTC at weekends</option>
            <option value="always">Always OTC</option>
          </select>
        </div>
      </div>
    </div>
  );
}

function settingsBody(s: Settings) {
  return { tz: s.tz, format: s.format, templates: s.format === "custom" ? lines(s.templates) : [], expiry_s: s.expiry_s, max_mg: s.max_mg, unmarked_otc: s.unmarked_otc };
}

function settingsOf(c: Channel): Settings {
  return { tz: c.tz, format: c.format, templates: c.templates.join("\n"), expiry_s: c.expiry_s, max_mg: c.max_mg, unmarked_otc: c.unmarked_otc };
}

function AddChannel() {
  const qc = useQueryClient();
  const [link, setLink] = useState("");
  const [label, setLabel] = useState("");
  const [settings, setSettings] = useState<Settings>({ tz: "UTC+0", format: "generic", templates: "", expiry_s: 300, max_mg: 3, unmarked_otc: "never" });
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    setDone(null);
    try {
      const ch = await apiFetch<Channel>("/api/channels", { method: "POST", body: { link, label, ...settingsBody(settings) } });
      setDone(`Added "${ch.label}" as onboarding. Paste sample posts to check the parser, then mark it ready.`);
      setLink("");
      setLabel("");
      await qc.invalidateQueries({ queryKey: CHANNELS_KEY });
    } catch (err) {
      setError(errorText(err, "Could not add the channel."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Panel title="Add a channel">
      <form onSubmit={submit} className="flex flex-col gap-4" aria-label="Add channel">
        <div className="grid gap-4 sm:grid-cols-2">
          <Field
            id="ch-link"
            label="Telegram link or id"
            placeholder="t.me/c/1940077808, @name or -1001940077808"
            value={link}
            onChange={(e) => setLink(e.target.value)}
            help="Private channels: the -100 id or a t.me/c/ link. Bot chats: the bot's numeric id."
          />
          <Field id="ch-label" label="Name" maxLength={120} value={label} onChange={(e) => setLabel(e.target.value)} />
        </div>
        <SettingsFields id="ch-new" value={settings} onChange={setSettings} />
        {error ? <Alert>{error}</Alert> : null}
        {done ? <Alert tone="success">{done}</Alert> : null}
        <div>
          <Button type="submit" disabled={busy || !link.trim() || !label.trim() || !settings.tz.trim()}>
            {busy ? "Adding" : "Add channel"}
          </Button>
        </div>
      </form>
    </Panel>
  );
}

function ParsedView({ p }: { p: ParsedSample }) {
  if (!p.ok) {
    return (
      <div className="text-p2">
        <span className={p.kind === "result" ? "text-muted" : "text-warning"}>Not a signal: {p.why}</span>
        {p.result ? (
          <span className="ml-2 text-muted">
            Result line: {p.result.claim}
            {p.result.step !== null ? (p.result.step === 0 ? " (direct)" : ` (MG${p.result.step})`) : ""}
          </span>
        ) : null}
      </div>
    );
  }
  return (
    <ul className="flex flex-col gap-1 text-p2">
      {p.signals.map((s, i) => (
        <li key={i} className="text-success">
          <span className="font-semibold">
            {s.asset}
            {s.otc ? " OTC" : ""} {s.direction}
          </span>
          , expiry {Math.round(s.expiry_s / 60)} min, entry {clockText(s.entry.utc)} = {clockText(s.entry.channel)} channel time
          {s.martingale.length ? `, ${s.martingale.length} MG level${s.martingale.length === 1 ? "" : "s"} (${s.martingale.map((m) => clockText(m.utc)).join(", ")})` : ", no MG levels"}
          {s.flags.length ? <span className="text-muted"> [{s.flags.join(", ")}]</span> : null}
        </li>
      ))}
      {p.result ? <li className="text-muted">Result line: {p.result.claim}</li> : null}
    </ul>
  );
}

/** Onboarding and settings for one channel: parser settings, pasted samples with the parse preview, mark ready. */
function OnboardingDrawer({ channel, meta, onClose }: { channel: Channel; meta: ChannelsMeta; onClose: () => void }) {
  const qc = useQueryClient();
  const samplesKey = ["channel-samples", channel.id];
  const stored = useQuery({ queryKey: samplesKey, queryFn: ({ signal }) => getJson<ChannelSamples>(`/api/channels/${channel.id}/samples`, signal) });
  const [label, setLabel] = useState(channel.label);
  const [chatId, setChatId] = useState("");
  const [settings, setSettings] = useState<Settings>(settingsOf(channel));
  const [paste, setPaste] = useState("");
  const [postedAt, setPostedAt] = useState("");
  const [preview, setPreview] = useState<ChannelSamples | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [confirmReady, setConfirmReady] = useState(false);

  const samples = splitSamples(paste);
  const sampleBody = () => samples.map((text) => (postedAt ? { text, posted_at: `${postedAt}:00Z` } : { text }));

  async function run<T>(name: string, fn: () => Promise<T>): Promise<T | null> {
    setBusy(name);
    setError(null);
    setNote(null);
    try {
      return await fn();
    } catch (err) {
      setError(errorText(err));
      return null;
    } finally {
      setBusy(null);
    }
  }

  async function refresh() {
    await Promise.all([qc.invalidateQueries({ queryKey: CHANNELS_KEY }), qc.invalidateQueries({ queryKey: samplesKey })]);
  }

  const doPreview = () =>
    run("preview", async () => {
      setPreview(await apiFetch<ChannelSamples>(`/api/channels/${channel.id}/preview`, { method: "POST", body: { samples: sampleBody(), ...settingsBody(settings) } }));
    });

  const saveSamples = () =>
    run("save", async () => {
      await apiFetch<ChannelSamples>(`/api/channels/${channel.id}/samples`, { method: "POST", body: { samples: sampleBody() } });
      setPaste("");
      setPreview(null);
      await refresh();
    });

  const saveSettings = () =>
    run("settings", async () => {
      await apiFetch<Channel>(`/api/channels/${channel.id}`, {
        method: "PATCH",
        body: { label, ...settingsBody(settings), ...(chatId.trim() ? { chat_id: chatId.trim() } : {}) },
      });
      setNote("Settings saved. Stored samples are parsed again with them.");
      await refresh();
    });

  const removeSample = (id: number) =>
    run("remove", async () => {
      await apiFetch(`/api/channels/${channel.id}/samples/${id}`, { method: "DELETE" });
      await refresh();
    });

  const markReady = () =>
    run("ready", async () => {
      await apiFetch<Channel>(`/api/channels/${channel.id}/ready`, { method: "POST" });
      setNote("Marked ready. Accounts can now switch trading on for this channel.");
      await Promise.all([refresh(), qc.invalidateQueries({ queryKey: TRADING_KEY })]);
    });

  const s = stored.data;
  return (
    <div className="fixed inset-0 z-30 flex justify-end bg-black/60">
      <aside
        role="dialog"
        aria-modal="true"
        aria-label={`Onboarding ${channel.label}`}
        onKeyDown={(e) => e.key === "Escape" && onClose()}
        className="flex h-full w-full max-w-3xl flex-col gap-5 overflow-y-auto border-l border-border-subtle bg-page p-6 shadow-soft-lg"
      >
        <div className="flex flex-wrap items-center gap-3">
          <h2 className="text-h3 font-bold">{channel.label}</h2>
          <Tag tone={STATUS[channel.status].tone}>{STATUS[channel.status].text}</Tag>
          <code className="font-mono text-p2 text-muted">{channel.peer}</code>
          <Button variant="secondary" className="ml-auto" onClick={onClose}>
            Close
          </Button>
        </div>
        {error ? <Alert>{error}</Alert> : null}
        {note ? <Alert tone="success">{note}</Alert> : null}

        <Panel title="Parser settings">
          <div className="flex flex-col gap-4">
            <Field id="ob-label" label="Name" maxLength={120} value={label} onChange={(e) => setLabel(e.target.value)} />
            {channel.status === "onboarding" && channel.chat_id === null ? (
              <Field
                id="ob-chat-id"
                label="Numeric chat id"
                placeholder="-100..."
                value={chatId}
                onChange={(e) => setChatId(e.target.value)}
                help="Needed before the channel can be traded: the bot matches signals by id."
              />
            ) : null}
            <SettingsFields id="ob" value={settings} onChange={setSettings} />
            {channel.status === "recording" ? (
              <p className="text-p2 text-warning">This channel is traded: changing how it is parsed asks for a 2FA code.</p>
            ) : null}
            <div>
              <Button variant="secondary" disabled={busy !== null} onClick={() => void saveSettings()}>
                Save settings
              </Button>
            </div>
          </div>
        </Panel>

        <Panel title="Paste sample posts">
          <div className="flex flex-col gap-3">
            <label htmlFor="ob-paste" className="text-p3 text-fg">
              Samples (separate posts with a line holding only ---)
            </label>
            <textarea id="ob-paste" rows={8} value={paste} onChange={(e) => setPaste(e.target.value)} className={TEXTAREA} />
            <div className="grid gap-3 sm:grid-cols-2">
              <Field
                id="ob-posted"
                label="Posted at (UTC, optional)"
                type="datetime-local"
                value={postedAt}
                onChange={(e) => setPostedAt(e.target.value)}
                help="Times without a date are read as the day nearest to this; empty means now."
              />
            </div>
            <p className="text-p2 text-subtle">
              {samples.length} sample{samples.length === 1 ? "" : "s"} (at most {meta.max_samples_per_request} at a time, {meta.max_sample_len} characters each)
            </p>
            <div className="flex flex-wrap gap-2">
              <Button variant="secondary" disabled={busy !== null || samples.length === 0} onClick={() => void doPreview()}>
                {busy === "preview" ? "Parsing" : "Preview parse"}
              </Button>
              <Button disabled={busy !== null || samples.length === 0 || channel.status === "archived"} onClick={() => void saveSamples()}>
                Save samples
              </Button>
            </div>
            {preview ? (
              <section aria-label="Preview" className="flex flex-col gap-2">
                <h3 className="text-p3 font-semibold">
                  Preview: {preview.parsed_ok} of {preview.samples.length} parse as signals (not saved)
                </h3>
                <ol className="flex flex-col gap-2">
                  {preview.samples.map((x, i) => (
                    <li key={i} className="rounded-md border border-border-subtle bg-surface p-3">
                      <pre className="mb-2 whitespace-pre-wrap break-words font-mono text-p2 text-muted">{x.text}</pre>
                      <ParsedView p={x.parsed} />
                    </li>
                  ))}
                </ol>
              </section>
            ) : null}
          </div>
        </Panel>

        <Panel title="Stored samples">
          {!s ? (
            <p className="text-p1 text-muted">{stored.isError ? "Could not load the samples." : "Loading samples"}</p>
          ) : (
            <div className="flex flex-col gap-3">
              <p className="text-p1" data-testid="ready-count">
                {s.parsed_ok} of {s.needed} needed samples parse as signals.
              </p>
              {s.samples.length === 0 ? <p className="text-p1 text-muted">No samples yet.</p> : null}
              <ol className="flex flex-col gap-2">
                {s.samples.map((x) => (
                  <li key={x.id} className="rounded-md border border-border-subtle bg-surface p-3" aria-label={`Sample ${x.id}`}>
                    <pre className="mb-2 whitespace-pre-wrap break-words font-mono text-p2 text-muted">{x.text}</pre>
                    <ParsedView p={x.parsed} />
                    <Button variant="ghost" disabled={busy !== null} onClick={() => x.id !== null && void removeSample(x.id)}>
                      Remove
                    </Button>
                  </li>
                ))}
              </ol>
              {channel.status === "onboarding" ? (
                <div className="flex flex-col gap-2">
                  {s.blockers.length ? (
                    <ul className="list-disc pl-5 text-p2 text-muted">
                      {s.blockers.map((b) => (
                        <li key={b}>{b}</li>
                      ))}
                    </ul>
                  ) : null}
                  <div>
                    <Button disabled={busy !== null || !s.can_mark_ready} onClick={() => setConfirmReady(true)}>
                      Mark ready
                    </Button>
                  </div>
                </div>
              ) : null}
            </div>
          )}
        </Panel>
        {confirmReady ? (
          <ConfirmDialog
            title={`Mark "${channel.label}" ready?`}
            confirmLabel="Mark ready"
            onCancel={() => setConfirmReady(false)}
            onConfirm={() => {
              setConfirmReady(false);
              void markReady();
            }}
          >
            Accounts can then trade its signals. You will be asked for a 2FA code.
          </ConfirmDialog>
        ) : null}
      </aside>
    </div>
  );
}

function NudgeDialog({ channel, onClose }: { channel: Channel; onClose: () => void }) {
  const qc = useQueryClient();
  const n = channel.nudge ?? { enabled: false, command: "/start", quiet_min: 60, min_gap_min: 60 };
  const [enabled, setEnabled] = useState(n.enabled);
  const [command, setCommand] = useState(n.command);
  const [quiet, setQuiet] = useState(n.quiet_min);
  const [gap, setGap] = useState(n.min_gap_min);
  const [error, setError] = useState<string | null>(null);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      await apiFetch<Channel>(`/api/channels/${channel.id}/nudge`, { method: "PUT", body: { enabled, command, quiet_min: quiet, min_gap_min: gap } });
      await qc.invalidateQueries({ queryKey: CHANNELS_KEY });
      onClose();
    } catch (err) {
      setError(errorText(err, "Could not save the nudge settings."));
    }
  }

  return (
    <div className="fixed inset-0 z-40 flex items-center justify-center bg-black/70 p-4">
      <form
        role="dialog"
        aria-modal="true"
        aria-label={`Nudge ${channel.label}`}
        onSubmit={submit}
        onKeyDown={(e) => e.key === "Escape" && onClose()}
        className="flex w-full max-w-md flex-col gap-4 rounded-lg border border-border-subtle bg-surface p-6 shadow-soft-lg"
      >
        <h2 className="text-h4 font-semibold">Nudge {channel.label}</h2>
        <p className="text-p1 text-muted">
          The recorder resends this command when the bot has sent no signal for the quiet time, at most once per gap. It is the
          only message the recorder ever sends.
        </p>
        <div className="flex items-center gap-2 text-p1">
          <Switch on={enabled} label="Nudge on" onChange={() => setEnabled(!enabled)} />
          {enabled ? "On" : "Off"}
        </div>
        <Field id="nudge-command" label="Command" value={command} onChange={(e) => setCommand(e.target.value)} />
        <div className="grid gap-4 sm:grid-cols-2">
          <Field id="nudge-quiet" label="Quiet minutes" type="number" min={5} max={1440} value={quiet} onChange={(e) => setQuiet(Number(e.target.value))} />
          <Field id="nudge-gap" label="Gap minutes" type="number" min={5} max={1440} value={gap} onChange={(e) => setGap(Number(e.target.value))} />
        </div>
        {error ? <Alert>{error}</Alert> : null}
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit">Save</Button>
        </div>
      </form>
    </div>
  );
}

function ExportView() {
  const exp = useQuery({ queryKey: ["channels-export"], queryFn: ({ signal }) => getJson<ChannelsExport>("/api/channels/export", signal) });
  if (exp.isError) return <Alert>Could not build the export.</Alert>;
  if (!exp.data) return <p className="text-p1 text-muted">Building the export</p>;
  return (
    <div className="flex flex-col gap-4" aria-label="Export">
      <p className="text-p1 text-muted">
        What the recorder and the demo bot WOULD read if they took their channels from here. Compare with the live files; nothing is
        written anywhere.
      </p>
      {exp.data.warnings.map((w) => (
        <Alert key={w} tone="warning">
          {w}
        </Alert>
      ))}
      <section>
        <h3 className="mb-2 text-p3 font-semibold">recorder/config.yaml: channels</h3>
        <pre data-testid="export-yaml" className="overflow-x-auto rounded-md border border-border-subtle bg-sunken p-3 font-mono text-p2">
          {exp.data.recorder_yaml}
        </pre>
      </section>
      {exp.data.po_demo.map((a) => (
        <section key={a.account_id}>
          <h3 className="mb-2 text-p3 font-semibold">
            po-demo config.json channels: {a.account_label} ({a.user_email})
          </h3>
          <pre className="overflow-x-auto rounded-md border border-border-subtle bg-sunken p-3 font-mono text-p2">{a.config_json}</pre>
        </section>
      ))}
    </div>
  );
}

type RowDialog = { kind: "archive" | "delete"; channel: Channel } | null;

/** Channels page: the global list with status, timezone and format, per-account trading switches for the caller's
 *  accounts, and (owner) add, onboarding, nudge, archive/restore/delete and the export view. */
export function ChannelsClient() {
  const qc = useQueryClient();
  const me = useMe();
  const isOwner = me.data?.role === "owner";
  const [archived, setArchived] = useState(false);
  const [openId, setOpenId] = useState<number | null>(null);
  const [nudgeId, setNudgeId] = useState<number | null>(null);
  const [dialog, setDialog] = useState<RowDialog>(null);
  const [showExport, setShowExport] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const channels = useQuery({
    queryKey: [...CHANNELS_KEY, archived],
    queryFn: ({ signal }) => getJson<Channel[]>(`/api/channels${archived ? "?archived=true" : ""}`, signal),
  });
  const trading = useQuery({ queryKey: TRADING_KEY, queryFn: ({ signal }) => getJson<{ accounts: TradingAccount[] }>("/api/channels/trading", signal) });
  const meta = useQuery({ queryKey: ["channels-meta"], queryFn: ({ signal }) => getJson<ChannelsMeta>("/api/channels/meta", signal), staleTime: 300_000 });

  async function act(path: string, init: Parameters<typeof apiFetch>[1], keys: unknown[][] = [CHANNELS_KEY]) {
    setBusy(true);
    setError(null);
    try {
      await apiFetch(path, init);
      await Promise.all(keys.map((k) => qc.invalidateQueries({ queryKey: k })));
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  }

  if (channels.isError || trading.isError || meta.isError) return <Alert>Could not load the channels. Try again in a minute.</Alert>;
  if (!channels.data || !trading.data || !meta.data || !me.data) {
    return <p className="rounded-md border border-border-subtle bg-surface p-4 text-p1 text-muted">Loading channels</p>;
  }
  const accounts = trading.data.accounts;
  const open = channels.data.find((c) => c.id === openId) ?? null;
  const nudge = channels.data.find((c) => c.id === nudgeId) ?? null;

  return (
    <div className="flex flex-col gap-4">
      <Panel
        title="Channels"
        actions={
          <div className="flex items-center gap-3 text-p2 text-muted">
            <Switch on={archived} label="Show archived" onChange={() => setArchived(!archived)} />
            Show archived
            {isOwner ? (
              <Button variant="secondary" onClick={() => setShowExport(!showExport)}>
                {showExport ? "Hide export" : "Export"}
              </Button>
            ) : null}
          </div>
        }
      >
        {error ? (
          <div className="mb-3">
            <Alert>{error}</Alert>
          </div>
        ) : null}
        {channels.data.length === 0 ? (
          <p className="text-p1 text-muted">No channels yet.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-p1">
              <thead className="text-p2 uppercase tracking-wide text-muted">
                <tr>
                  <th className="py-2 pr-4 font-semibold">Channel</th>
                  <th className="py-2 pr-4 font-semibold">Status</th>
                  <th className="py-2 pr-4 font-semibold">Timezone</th>
                  <th className="py-2 pr-4 font-semibold">Format</th>
                  {accounts.map((a) => (
                    <th key={a.id} className="py-2 pr-4 font-semibold normal-case">
                      Trade on {a.label}
                      {a.user_id !== me.data.id ? <span className="block text-p4 text-subtle">{a.user_email}</span> : null}
                    </th>
                  ))}
                  {isOwner ? <th className="py-2 font-semibold">Actions</th> : null}
                </tr>
              </thead>
              <tbody>
                {channels.data.map((c) => (
                  <tr key={c.id} className="border-t border-border-subtle align-top" aria-label={c.label}>
                    <td className="py-3 pr-4">
                      <div className="font-semibold">{c.label}</div>
                      <code className="font-mono text-p2 text-muted">{c.chat_id ?? c.peer}</code>
                      {c.nudge?.enabled ? (
                        <div className="text-p2 text-subtle">
                          Nudge {c.nudge.command} after {c.nudge.quiet_min} min quiet
                        </div>
                      ) : null}
                    </td>
                    <td className="py-3 pr-4">
                      <Tag tone={STATUS[c.status].tone}>{STATUS[c.status].text}</Tag>
                      {c.status === "onboarding" ? <div className="mt-1 text-p2 text-subtle">{c.samples} samples</div> : null}
                    </td>
                    <td className="py-3 pr-4">{c.tz}</td>
                    <td className="py-3 pr-4">{formatText(c.format)}</td>
                    {accounts.map((a) => {
                      const on = a.channel_ids.includes(c.id);
                      const reversed = (a.reversed_channel_ids ?? []).includes(c.id);
                      const instant = (a.instant_channel_ids ?? []).includes(c.id);
                      return (
                        <td key={a.id} className="py-3 pr-4">
                          <Switch
                            on={on}
                            label={`Trade ${c.label} on ${a.label}`}
                            disabled={busy || (!on && !c.tradeable)}
                            title={!c.tradeable && !on ? "Only ready channels can be traded" : undefined}
                            onChange={() =>
                              void act(`/api/channels/${c.id}/accounts/${a.id}`, { method: "PUT", body: { enabled: !on } }, [TRADING_KEY])
                            }
                          />
                          {on && isOwner && a.kind !== "tournament" ? (
                            <>
                              <div className="mt-2 flex items-center gap-2 text-p2 text-muted">
                                <Switch
                                  on={reversed}
                                  label={`Reverse ${c.label} on ${a.label}`}
                                  disabled={busy}
                                  title="Trade this channel's signals the opposite way (PUT becomes CALL). Applies to new ladders only; asks for a 2FA code."
                                  onChange={() =>
                                    void act(`/api/channels/${c.id}/accounts/${a.id}/reverse`, { method: "PUT", body: { enabled: !reversed } }, [TRADING_KEY])
                                  }
                                />
                                Reverse
                              </div>
                              <div className="mt-2 flex items-center gap-2 text-p2 text-muted">
                                <Switch
                                  on={instant}
                                  label={`Instant entry ${c.label} on ${a.label}`}
                                  disabled={busy}
                                  title="Place the first order as soon as the signal arrives instead of at its entry time. Martingale levels are unchanged. Applies to new ladders only; asks for a 2FA code."
                                  onChange={() =>
                                    void act(`/api/channels/${c.id}/accounts/${a.id}/instant`, { method: "PUT", body: { enabled: !instant } }, [TRADING_KEY])
                                  }
                                />
                                Instant entry
                              </div>
                            </>
                          ) : on && (reversed || instant) ? (
                            <div className="mt-2 flex flex-wrap gap-1">
                              {reversed ? <Tag tone="warning">Reversed</Tag> : null}
                              {instant ? <Tag tone="primary">Instant entry</Tag> : null}
                            </div>
                          ) : null}
                        </td>
                      );
                    })}
                    {isOwner ? (
                      <td className="py-3">
                        <div className="flex flex-wrap gap-2">
                          {c.status !== "archived" ? (
                            <Button variant="secondary" disabled={busy} onClick={() => setOpenId(c.id)}>
                              {c.status === "onboarding" ? "Onboard" : "Settings"}
                            </Button>
                          ) : null}
                          {c.is_bot_chat && c.status !== "archived" ? (
                            <Button variant="secondary" disabled={busy} onClick={() => setNudgeId(c.id)}>
                              Nudge
                            </Button>
                          ) : null}
                          {c.status === "archived" ? (
                            <Button variant="secondary" disabled={busy} onClick={() => void act(`/api/channels/${c.id}/restore`, { method: "POST" })}>
                              Restore
                            </Button>
                          ) : (
                            <Button variant="secondary" disabled={busy} onClick={() => setDialog({ kind: "archive", channel: c })}>
                              Archive
                            </Button>
                          )}
                          {c.status === "onboarding" && c.samples === 0 ? (
                            <Button variant="danger" disabled={busy} onClick={() => setDialog({ kind: "delete", channel: c })}>
                              Delete
                            </Button>
                          ) : null}
                        </div>
                      </td>
                    ) : null}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {accounts.length === 0 ? (
          <p className="mt-3 text-p2 text-subtle">Add a Pocket Option account to choose which channels it trades.</p>
        ) : null}
      </Panel>
      {isOwner && showExport ? (
        <Panel title="Export for comparison">
          <ExportView />
        </Panel>
      ) : null}
      {isOwner ? <AddChannel /> : null}
      {open ? <OnboardingDrawer key={open.id} channel={open} meta={meta.data} onClose={() => setOpenId(null)} /> : null}
      {nudge ? <NudgeDialog key={nudge.id} channel={nudge} onClose={() => setNudgeId(null)} /> : null}
      {dialog?.kind === "archive" ? (
        <ConfirmDialog
          title={`Archive "${dialog.channel.label}"?`}
          confirmLabel="Archive"
          onCancel={() => setDialog(null)}
          onConfirm={() => {
            const id = dialog.channel.id;
            setDialog(null);
            void act(`/api/channels/${id}/archive`, { method: "POST" }, [CHANNELS_KEY, TRADING_KEY]);
          }}
        >
          It is hidden from the list and never traded; every account&apos;s switch for it is turned off. Its samples and data are kept,
          and you can restore it.
        </ConfirmDialog>
      ) : null}
      {dialog?.kind === "delete" ? (
        <ConfirmDialog
          title={`Delete "${dialog.channel.label}"?`}
          confirmLabel="Delete"
          danger
          onCancel={() => setDialog(null)}
          onConfirm={() => {
            const id = dialog.channel.id;
            setDialog(null);
            void act(`/api/channels/${id}`, { method: "DELETE" });
          }}
        >
          The channel has no samples yet, so nothing is lost. You will be asked for a 2FA code.
        </ConfirmDialog>
      ) : null}
    </div>
  );
}
