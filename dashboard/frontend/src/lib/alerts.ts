/** Response shapes of /api/alerts (mirror of backend app/alerts/schemas.py) and small helpers for the Alerts page. */

export interface AlertRuleMeta {
  key: string;
  label: string;
  help: string;
  default_on: boolean;
  threshold_label: string | null;
  unit: string | null;
  default: number | null;
  min: number | null;
  max: number | null;
  integer: boolean;
}

export interface AlertsMeta {
  rules: AlertRuleMeta[];
  telegram: { configured: boolean; bot_username: string | null };
  link_code_ttl_s: number;
  test_min_interval_s: number;
  max_per_hour: [number, number];
  list_limit: number;
}

export interface AlertRuleSetting {
  rule: string;
  enabled: boolean;
  threshold: number | null;
  is_default: boolean;
}

export interface AlertRules {
  account: { id: number; label: string; kind: string; enabled: boolean; user_email: string; is_mine: boolean };
  rules: AlertRuleSetting[];
}

export interface AlertPrefs {
  telegram: {
    configured: boolean;
    bot_username: string | null;
    linked: boolean;
    chat: string | null;
    linked_at: string | null;
    via: "code" | "owner" | null;
  };
  quiet_start: string | null;
  quiet_end: string | null;
  tz: string;
  max_per_hour: number;
}

export interface LinkCode {
  code: string;
  expires_at: string;
  link: string | null;
}

export type TelegramStatus = "pending" | "sent" | "failed" | "not_linked" | "quiet" | "rate_limited" | "off";

export interface AlertItem {
  id: number;
  account_id: number | null;
  rule: string | null;
  kind: "fire" | "resolve" | "test";
  title: string;
  body: string;
  link: string | null;
  telegram: TelegramStatus;
  created_at: string;
  read_at: string | null;
}

export interface AlertList {
  unread: number;
  items: AlertItem[];
}

/** What happened to an alert's Telegram copy, in plain words. */
export const TELEGRAM_STATUS: Record<TelegramStatus, string> = {
  pending: "sending to Telegram",
  sent: "sent to Telegram",
  failed: "Telegram failed",
  not_linked: "dashboard only (no chat linked)",
  quiet: "dashboard only (quiet hours)",
  rate_limited: "dashboard only (hourly limit reached)",
  off: "dashboard only",
};

/** A threshold as people read it: "15 min", "MG5", "$100.00". */
export function thresholdText(meta: AlertRuleMeta, v: number | null): string {
  if (v === null || meta.threshold_label === null) return "";
  if (meta.unit === "MG") return `MG${v}`;
  if (meta.unit === "$") return `$${v.toFixed(2)}`;
  return `${v} ${meta.unit ?? ""}`.trim();
}

/** Validates a threshold typed in the form; returns the number or a plain error. */
export function parseThreshold(meta: AlertRuleMeta, raw: string): { value: number | null; error: string | null } {
  if (meta.threshold_label === null) return { value: null, error: null };
  const n = Number(raw);
  if (raw.trim() === "" || !Number.isFinite(n)) return { value: null, error: "Enter a number." };
  if (meta.integer && !Number.isInteger(n)) return { value: null, error: "Use a whole number." };
  if ((meta.min !== null && n < meta.min) || (meta.max !== null && n > meta.max)) {
    return { value: null, error: `Between ${meta.min} and ${meta.max}.` };
  }
  return { value: n, error: null };
}
