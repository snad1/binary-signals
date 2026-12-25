/** Response shapes of the dashboard API (mirror of backend app/schemas.py). */

export interface SourceHealth {
  source: string;
  exists: boolean;
  readable: boolean;
  method: string | null;
  snapshot_at: number | null;
  age_s: number | null;
  stale: boolean;
  error: string | null;
}

export interface Health {
  status: "ok" | "degraded";
  version: string;
  env: string;
  po_demo: SourceHealth;
  signals: SourceHealth;
  postgres: { configured: boolean; reachable: boolean | null; migration: string | null };
  halted: boolean;
}

export interface FirstEntry {
  wins: number;
  n: number;
  rate: number | null;
  ci_low: number | null;
  ci_high: number | null;
  break_even: number | null;
  verdict: "above" | "below" | "not_significant" | null;
}

export interface ChannelRow {
  name: string;
  signals: number;
  ladders: number;
  finished: number;
  won: number;
  full_loss: number;
  pnl: number;
  deepest_level: number | null;
  first_entry: FirstEntry;
  skipped_late: number;
  skipped_no_equivalent: number;
}

export interface Summary {
  range: { start: number | null; end: number | null };
  generated_at: number;
  data_as_of: number | null;
  halted: boolean;
  balance: { start: number | null; end: number | null; pnl: number; pnl_pct: number | null };
  per_day: { date: string; ladders: number; pnl: number }[];
  ladders: {
    total: number;
    finished: number;
    won: number;
    full_loss: number;
    stopped_early: number;
    stopped_early_pnl: number;
    pnl: number;
    by_status: Record<string, number>;
  };
  wins_per_level: { level: number; label: string; count: number }[];
  per_level: { level: number; win: number; loss: number; tie: number }[];
  deepest: { level: number | null; count: number };
  biggest_stake: number | null;
  most_in_one_ladder: number | null;
  biggest_drop: number;
  peak_at_risk: number;
  first_entry: FirstEntry;
  signals: number;
  channels: ChannelRow[];
  /** The PO account these figures are for (Epic 8 phase B). */
  account_id?: number | null;
  /** The "Start fresh stats" these figures begin at; none = every ladder. */
  epoch?: StatsEpoch | null;
}

/**
 * A failed API call. `code` is the backend's machine code (e.g. `step_up_required`); `userMessage` is only set
 * for the auth API's plain-language messages, never for raw server errors (W-NEXT-09).
 */
export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string | null = null,
    public userMessage: string | null = null,
  ) {
    super(`API ${status}${code ? ` ${code}` : ""}`);
  }
}

/** Header every state-changing call carries; the backend rejects POST/DELETE without it (CSRF guard). */
export const CSRF_HEADER = { "x-requested-with": "bsdash" } as const;

/** Asked to get a fresh 2FA code from the user; resolves true when the step-up succeeded, false if cancelled. */
export type StepUpHandler = () => Promise<boolean>;

let stepUpHandler: StepUpHandler | null = null;

/** Registers the dialog that answers `step_up_required`; returns the unregister function. */
export function setStepUpHandler(handler: StepUpHandler): () => void {
  stepUpHandler = handler;
  return () => {
    if (stepUpHandler === handler) stepUpHandler = null;
  };
}

async function toError(res: Response): Promise<ApiError> {
  try {
    const body = (await res.json()) as { detail?: unknown; code?: unknown };
    if (typeof body.code === "string") {
      return new ApiError(res.status, body.code, typeof body.detail === "string" ? body.detail : null);
    }
  } catch {
    // non-JSON error body: keep it out of the UI
  }
  return new ApiError(res.status);
}

export interface ApiInit {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  body?: unknown;
  signal?: AbortSignal;
}

/**
 * Calls the same-origin /api proxy. On 403 `step_up_required` it asks the registered step-up dialog for a 2FA
 * code and retries the request once.
 */
export async function apiFetch<T>(path: string, init: ApiInit = {}): Promise<T> {
  const method = init.method ?? "GET";
  const send = () =>
    fetch(path, {
      method,
      signal: init.signal,
      cache: "no-store",
      credentials: "same-origin",
      headers: {
        accept: "application/json",
        ...(method === "GET" ? {} : CSRF_HEADER),
        ...(init.body === undefined ? {} : { "content-type": "application/json" }),
      },
      body: init.body === undefined ? undefined : JSON.stringify(init.body),
    });
  let res = await send();
  if (res.status === 403) {
    const err = await toError(res);
    if (err.code !== "step_up_required" || !stepUpHandler || !(await stepUpHandler())) throw err;
    res = await send();
  }
  if (!res.ok) throw await toError(res);
  return (await res.json()) as T;
}

/** GET a JSON endpoint through the same-origin /api proxy. */
export function getJson<T>(path: string, signal?: AbortSignal): Promise<T> {
  return apiFetch<T>(path, { signal });
}

export interface Me {
  id: number;
  email: string;
  role: "owner" | "user";
  stage: "mfa" | "enrol" | "full";
  last_2fa_at: string | null;
  recovery_codes_left: number | null;
}

export interface SessionRow {
  id: string;
  created_at: string;
  last_seen_at: string;
  expires_at: string;
  absolute_expires_at: string;
  ip: string | null;
  user_agent: string | null;
  current: boolean;
}

export interface InviteRow {
  id: number;
  email: string;
  role: string;
  created_at: string;
  expires_at: string;
  used_at: string | null;
  revoked_at: string | null;
  status: "pending" | "used" | "revoked" | "expired";
  path?: string;
}

export interface UserRow {
  id: number;
  email: string;
  role: "owner" | "user";
  created_at: string;
  two_factor: boolean;
  disabled: boolean;
  active_sessions: number;
}

export interface AuditRow {
  id: number;
  at: string;
  action: string;
  user_id: number | null;
  email: string | null;
  ip: string | null;
  user_agent: string | null;
  detail: Record<string, unknown>;
}

export type PoKind = "demo" | "real" | "tournament";

/** A tournament account's tournament (T units). */
export interface Tournament {
  name: string;
  ref: string | null;
  start_balance: number;
  max_stake: number;
  updated_at?: string;
}

/** A REAL account's real-money opt-in as /api/po-accounts returns it (docs/REAL_TRADING.md). */
export interface RealOptIn {
  enabled: boolean;
  opt_in_id: number;
  opted_in_at?: string | null;
  off_at?: string | null;
  off_reason?: string | null;
}

/** A Pocket Option account as the API returns it: metadata only, never the session frame. */
export interface PoAccount {
  id: number;
  user_id: number;
  user_email: string;
  label: string;
  kind: PoKind;
  enabled: boolean;
  has_session: boolean;
  session_fingerprint: string | null;
  session_updated_at: string | null;
  endpoints: string[];
  created_at: string;
  last_test: {
    at: string;
    ok: boolean | null;
    balance: number | null;
    is_demo: boolean | null;
    error: string | null;
  } | null;
  tournament?: Tournament | null;
  real?: RealOptIn | null;
}

export interface PoAccountsMeta {
  default_endpoints: Record<PoKind, string[]>;
  allowed_domains: string[];
  bot_session_guard: boolean;
  test_timeout_s: number;
  test_min_interval_s: number;
  tournament_stake_hard_max?: number;
  tournament_defaults?: { start_balance?: number; max_stake?: number };
}

export type ChannelFormat = "generic" | "po_signal_bot" | "custom";
export type ChannelStatus = "onboarding" | "recording" | "archived";
export type UnmarkedOtc = "never" | "weekend" | "always";

export interface Nudge {
  enabled: boolean;
  command: string;
  quiet_min: number;
  min_gap_min: number;
}

/** A signal source from /api/channels (global list; only the owner manages it). */
export interface Channel {
  id: number;
  peer: string;
  chat_id: string | null;
  label: string;
  tz: string;
  format: ChannelFormat;
  templates: string[];
  expiry_s: number;
  max_mg: number;
  unmarked_otc: UnmarkedOtc;
  incoming_only: boolean;
  status: ChannelStatus;
  is_bot_chat: boolean;
  tradeable: boolean;
  nudge: Nudge | null;
  samples: number;
  created_at: string;
  ready_at: string | null;
  archived_at: string | null;
}

export interface ChannelsMeta {
  formats: ChannelFormat[];
  statuses: ChannelStatus[];
  min_ready_samples: number;
  max_sample_len: number;
  max_samples_per_request: number;
}

export interface ParsedWhen {
  utc: string;
  channel: string;
}

/** One sample as the recorder's parser read it. */
export interface ParsedSample {
  ok: boolean;
  kind: string;
  note: string;
  signals: {
    asset: string;
    asset_raw: string;
    otc: boolean;
    direction: string;
    expiry_s: number;
    entry: ParsedWhen;
    tz_used: string;
    martingale: ParsedWhen[];
    flags: string[];
  }[];
  result: { claim: string; step: number | null; asset: string | null } | null;
  why: string | null;
}

export interface ChannelSamples {
  channel_id: number;
  samples: { id: number | null; text: string; posted_at: string; parsed: ParsedSample }[];
  parsed_ok: number;
  needed: number;
  can_mark_ready: boolean;
  blockers: string[];
}

export interface TradingAccount {
  id: number;
  label: string;
  kind: PoKind;
  enabled: boolean;
  user_id: number;
  user_email: string;
  channel_ids: number[];
  /** Channels this account trades in the opposite direction (owner's Reverse switch, demo accounts only). */
  reversed_channel_ids?: number[];
  /** Channels whose first order goes in as soon as the signal arrives (owner's Instant entry switch). */
  instant_channel_ids?: number[];
}

export interface ChannelsExport {
  recorder_yaml: string;
  po_demo: { account_id: number; account_label: string; user_email: string; channels: Record<string, string>; config_json: string }[];
  warnings: string[];
}

/** Money and Martingale settings of one PO account; caps that are off are null. */
export interface MoneyValues {
  base_stake: number;
  expiry_s: number;
  /** "signal": each ladder uses its signal's own expiry (channel default when the post has none); "fixed": expiry_s. */
  expiry_mode: ExpiryMode;
  max_level: number;
  min_payout_pct: number;
  min_entry_payout_pct: number;
  hold_below_pct: number;
  hold_max_h: number;
  max_ladder_cost: number | null;
  exposure_cap: number | null;
  daily_loss_stop: number | null;
  daily_profit_target: number | null;
}

export type ExpiryMode = "signal" | "fixed";

export type MoneyKey = keyof MoneyValues;

export interface MoneyMeta {
  defaults: MoneyValues;
  labels: Record<MoneyKey, string>;
  expiries: number[];
  max_levels: number;
  min_stake: number;
  max_hold_h: number;
  caps: MoneyKey[];
  cost_table_payouts: number[];
  slider: [number, number];
  off_value: number;
}

export interface MoneySettings {
  account: {
    id: number;
    label: string;
    kind: PoKind;
    enabled: boolean;
    user_id: number;
    user_email: string;
    balance: number | null;
    balance_at: string | null;
  };
  version: number;
  values: MoneyValues;
  is_default: boolean;
  saved_at: string | null;
  saved_by: string | null;
  source: "dashboard" | "import" | null;
}

export interface MoneyVersion {
  version: number;
  values: MoneyValues;
  changed: MoneyKey[];
  source: "dashboard" | "import";
  created_at: string;
  created_by: string | null;
}

export interface MoneyDiffRow {
  key: MoneyKey;
  label: string;
  old: number | string | null;
  new: number | string | null;
  raises_risk: boolean;
}

export interface MoneyPreview {
  payout_pct: number;
  refused: string | null;
  rows: { level: number; stake: number; cumulative: number; net_win: number }[];
  full_loss_cost: number | null;
  break_even_order: number | null;
  break_even_ladder: number | null;
  blocks: string[];
  balance: number | null;
  balance_runs_out_at: number | null;
  costs: { payout_pct: number; cost: number | null; over_cap: boolean; below_entry: boolean }[];
}

export interface MoneyCheck {
  errors: Partial<Record<MoneyKey, string>>;
  preview: MoneyPreview | null;
  diff: MoneyDiffRow[];
  risk_raising: MoneyKey[];
  needs_step_up: boolean;
  needs_confirm: boolean;
}

export interface MoneyExport {
  accounts: {
    account_id: number;
    account_label: string;
    kind: PoKind;
    user_email: string;
    version: number;
    values: MoneyValues;
    po_config: Record<string, number>;
    bot_reads_today: string[];
    bot_ignores_today: string[];
    dashboard_only: Record<string, number | null>;
    config_json: string;
  }[];
}

export interface LiveInFlight {
  level: number;
  attempt: number;
  stake: number | null;
  payout_pct: number | null;
  status: string | null;
  open_utc: number | null;
  expected_close_utc: number | null;
}

export interface LiveLadder {
  id: number;
  status: "running" | "scheduled";
  asset: string | null;
  direction: string | null;
  channel: string | null;
  created_utc: number | null;
  entry_utc: number | null;
  started_utc: number | null;
  payout_at_entry: number | null;
  level: number;
  attempt: number;
  max_level: number;
  base_stake: number;
  order: LiveInFlight | null;
  holding: { level: number; payout_pct: number | null; below_pct: number; since_utc?: number | null } | null;
  note: string | null;
  staked: number;
  lost: number;
  next: { level: number; stake: number; payout_pct: number | null; staked_after: number } | null;
  /** Order length of this ladder and where it came from. */
  expiry_s?: number;
  expiry_source?: "signal" | "channel" | "money";
  /** First order placed as soon as the signal arrived (the channel's Instant entry switch). */
  instant?: boolean;
  /** The newest Live page request for this ladder (none after "continue"). */
  control?: LadderControlState | null;
}

export type LadderAction = "cancel" | "stop_after_level" | "continue";

export interface LadderControlState {
  ladder_id: number;
  action: LadderAction;
  version: number;
  created_at: string;
  created_by: string | null;
  applied: boolean;
}

export interface RecentLadder {
  id: number;
  status: string;
  asset: string | null;
  direction: string | null;
  channel: string | null;
  entry_utc: number | null;
  ended_utc: number | null;
  final_level: number | null;
  pnl: number | null;
  payout_at_entry: number | null;
  note: string | null;
  orders: number;
  staked: number;
  biggest_stake: number | null;
  expiry_s?: number;
  instant?: boolean;
}

export interface Live {
  generated_at: number;
  data_as_of: number | null;
  signals_as_of: number | null;
  max_age_s: number;
  status: {
    last_activity_utc: number | null;
    last_activity: string | null;
    heartbeat_utc: number | null;
    halted: boolean;
    balance: { value: number; at: number | null } | null;
    running: number;
    scheduled: number;
    today: { date: string; ladders: number; pnl: number };
    /** Ladders and P&L from the account's newest "Start fresh stats" on (none without one). */
    since_epoch?: { started_at: number; label: string | null; ladders: number; pnl: number } | null;
    newest_signal_utc: number | null;
    signals_readable: boolean;
    stale: boolean;
    stale_after_min: number;
  };
  running: LiveLadder[];
  recent: RecentLadder[];
  /** The PO account shown (Epic 8 phase B) and whether its bot has written any data yet. */
  account_id?: number | null;
  has_data?: boolean;
}

export type ControlAction = "pause" | "resume" | "stop_after_current" | "clear_halt";

export interface ControlState {
  new_ladders: "allowed" | "paused";
  stop_after_current: boolean;
  halt_clear_requested_at: string | null;
}

export interface BotLink {
  received_at: string;
  heartbeat_age_s: number;
  heartbeat_stale: boolean;
  connected: boolean;
  demo_verified: boolean;
  balance: number | null;
  state: "running" | "paused" | "stopping" | "stopped" | "disabled" | "halted";
  source: "dashboard" | "cache" | "file";
  halted: boolean;
  halt_reason: string | null;
  applied_version: string | null;
  latest_version: string;
  in_sync: boolean;
  mismatch_since: string | null;
  version_warning: boolean;
  applied_money_version: number | null;
  latest_money_version: number;
  applied_control_version: number | null;
  running: number | null;
  scheduled: number | null;
  note: string | null;
  bot_version: string | null;
  /** Today's (UTC) realised P&L as the worker reports it, and which daily limit stopped new ladders (Epic 8 phase B). */
  daily_pnl?: number | null;
  daily_stop?: "loss_stop" | "profit_target" | null;
  /** The limits saved on the Money page; null = off. */
  daily_loss_stop?: number | null;
  daily_profit_target?: number | null;
  /** Tournament workers: "dry" (replays a demo account, never trades) or "live", and the guard's reason if tripped. */
  mode?: "dry" | "live" | "real" | null;
  tournament_guard?: string | null;
}

export interface AccountControl {
  account_id: number;
  label: string;
  kind: PoKind;
  enabled: boolean;
  user_email: string;
  balance: number | null;
  balance_at: string | null;
  version: number;
  state: ControlState;
  updated_at: string | null;
  updated_by: string | null;
  applied_at: string | null;
  /** The bot's newest status report (Epic 8); null until a bot in dashboard mode has reported for this account. */
  bot: BotLink | null;
  /** A lower account id holds the same session, so the supervisor does not run this one. */
  duplicate_of?: number | null;
  /** Whether a bot has written data for this account yet. */
  has_data?: boolean | null;
  /** Tournament accounts: their tournament, and the money unit ("T" tournament units, "$" otherwise). */
  tournament?: Omit<Tournament, "updated_at"> | null;
  unit?: string;
  /** REAL accounts: the real-money opt-in and the real worker's newest report. */
  real?: RealInfo | null;
}

/** A REAL account on the Live page: the opt-in and the real worker's newest report. */
export interface RealInfo {
  opted_in: boolean;
  opt_in_id: number;
  off_reason?: string | null;
  verified?: boolean | null;
  today_pnl?: number | null;
  refusal?: string | null;
  reported_at?: string | null;
}

export interface ControlVersion {
  version: number;
  action: ControlAction;
  state: ControlState;
  created_at: string;
  created_by: string | null;
  applied_at: string | null;
}

/** One split of the first-entry win rate (Epic 7.5): no verdict, `small` when n is under the minimum. */
export interface RateRow {
  key: string;
  label: string;
  wins: number;
  n: number;
  rate: number | null;
  ci_low: number | null;
  ci_high: number | null;
  break_even: number | null;
  small: boolean;
}

export interface FeatureTable {
  key: string;
  title: string;
  rows: RateRow[];
}

export interface AssetRow {
  asset: string;
  asset_class: string;
  ladders: number;
  finished: number;
  won: number;
  full_loss: number;
  pnl: number;
  deepest_level: number | null;
  first_entry: FirstEntry;
  skipped: number;
}

export interface AnalyticsAccountRow {
  account_id: number;
  label: string | null;
  balance: Summary["balance"];
  ladders: number;
  finished: number;
  won: number;
  full_loss: number;
  pnl: number;
  first_entry: FirstEntry;
}

/** /api/analytics (Epic 7): the 07:00 report's numbers plus charts data, per asset, skips and feature splits. */
export interface Analytics {
  scope: "account" | "all";
  account_id: number | null;
  accounts: AnalyticsAccountRow[] | null;
  unavailable: number[];
  tz: string;
  summary: Summary;
  balance_curve: { t: number | null; balance: number; peak: number; drawdown: number }[];
  skips: { reason: string; label: string; stage: "signal" | "ladder"; count: number }[];
  stopped: {
    count: number;
    pnl: number;
    by_reason: { reason: string; label: string; count: number }[];
    ladders: {
      ladder_id: number;
      account_id: number | null;
      time: number | null;
      asset: string | null;
      channel: string | null;
      status: string;
      level: number | null;
      pnl: number;
      note: string | null;
    }[];
  };
  assets: AssetRow[];
  features: FeatureTable[];
  first_entries: number;
  min_n: number;
  /** Channel Reverse: ladders as posted vs reversed, and each channel's first entries judged both ways. */
  reverse?: AnalyticsReverse | null;
  /** Channel Instant entry: ladders whose first order waited for the entry time vs went in at once. */
  instant?: AnalyticsInstant | null;
  /** One account's kind and money unit: "T" for a tournament account (its dry run), "$" otherwise. */
  kind?: PoKind | null;
  unit?: string;
}

export interface ReverseGroup {
  key: "normal" | "reversed";
  label: string;
  ladders: number;
  finished: number;
  won: number;
  full_loss: number;
  pnl: number;
  first_entry: FirstEntry;
}

export interface ShadowRow {
  channel: string;
  all: boolean;
  n: number;
  reversed_n: number;
  as_posted: RateRow;
  opposite: RateRow;
}

export interface AnalyticsReverse {
  groups: ReverseGroup[];
  shadow: ShadowRow[];
}

export interface InstantGroup extends Omit<ReverseGroup, "key"> {
  key: "scheduled" | "instant";
  /** Average seconds from the scheduled entry time to the first order (negative = earlier). */
  avg_schedule_to_place_s: number | null;
}

export interface AnalyticsInstant {
  groups: InstantGroup[];
}

export interface ClaimRate {
  wins: number;
  n: number;
  rate: number | null;
  ci_low: number | null;
  ci_high: number | null;
  break_even: number;
}

export interface ClaimsChannel {
  chat_id: string;
  label: string;
  tz: string;
  max_mg: number;
  signals: number;
  decided: number;
  per_day: number;
  span_days: number;
  otc: number;
  deriv: number;
  late: number;
  first_entry: ClaimRate;
  sequences_won: ClaimRate;
  break_even_l7: number;
  full_loss_l7_units: number;
  levels: { level: string; count: number }[];
  no_result: number;
  losses_posted: number;
  cancelled: number;
  pending: number;
  after_first_full_loss: { won: number; taken: number };
  posts_results: boolean;
  days: { day: string; sequence: string | null }[];
  yesterday: { day: string; sequence: string | null };
  report_lines: string[];
}

export type VolumePeriod = "day" | "week" | "month";
export type VolumeGroup = "total" | "channel" | "account";

/** One row of /api/analytics/volume: what the bot staked in one period (all Martingale levels) and how it did. */
export interface VolumeRow {
  period: string;
  group: VolumeGroup;
  key: string;
  label: string;
  volume: number;
  orders: number;
  ladders: number;
  won: number;
  full_loss: number;
  stopped: number;
  pnl: number;
  return_pct: number | null;
  avg_ladder_volume: number | null;
  max_ladder_volume: number;
  biggest_stake: number;
  deepest_level: number | null;
}

/** /api/analytics/volume: one page of rows (newest period first) plus the range's totals. */
export interface Volume {
  scope: "account" | "all";
  account_id: number | null;
  unavailable: number[];
  tz: string;
  period: VolumePeriod;
  group: VolumeGroup;
  totals: VolumeRow;
  periods: number;
  rows: VolumeRow[];
  total_rows: number;
  limit: number;
  offset: number;
  data_as_of: number | null;
  unit: string;
}

/** What was traded since the start of the current day, ISO week or month (`start` in UTC epoch seconds). */
export interface VolumeSoFar {
  period: VolumePeriod;
  key: string;
  start: number;
  volume: number;
  orders: number;
  ladders: number;
  pnl: number;
  return_pct: number | null;
}

/** /api/analytics/volume/current: the Live page's traded today / this week / this month cards. */
export interface VolumeCurrent {
  scope: "account" | "all";
  account_id: number | null;
  unavailable: number[];
  tz: string;
  generated_at: number;
  data_as_of: number | null;
  unit: string;
  day: VolumeSoFar;
  week: VolumeSoFar;
  month: VolumeSoFar;
  /** The cards never count before this fresh start. */
  epoch?: StatsEpoch | null;
}

/** /api/analytics/claims: the channels' own claimed results (paper, unverified). */
export interface Claims {
  range: { start: number | null; end: number | null };
  generated_at: number;
  data_as_of: number | null;
  payout: number;
  channels: ClaimsChannel[];
}

/** One "Start fresh stats" (`account_id` null = every account). */
export interface StatsEpoch {
  id: number;
  account_id: number | null;
  started_at: number;
  label: string | null;
  created_by: string | null;
}

/** One choice of the stats period picker; start/end are UTC epoch seconds, end exclusive, null = open. */
export interface StatsPeriod {
  key: string;
  kind: "current" | "archive" | "all";
  label: string;
  start: number | null;
  end: number | null;
  epoch_id: number | null;
  epoch_label: string | null;
}

/** /api/stats/periods */
export interface StatsPeriods {
  scope: "account" | "all";
  account_id: number | null;
  epochs: StatsEpoch[];
  current: StatsEpoch | null;
  periods: StatsPeriod[];
  undo: StatsEpoch | null;
}
