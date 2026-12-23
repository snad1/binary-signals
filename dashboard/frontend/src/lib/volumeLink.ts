import type { VolumePeriod } from "./api";

/** Element id of the Traded volume panel on Analytics, the target of the Live page's traded cards. */
export const TRADED_ANCHOR = "traded-volume";

const PERIODS: readonly VolumePeriod[] = ["day", "week", "month"];

/** The Analytics page opened on the Traded volume panel for the same account, period and range (from the period's
 *  start), so its first row is the card's figure. */
export function volumeLink(period: VolumePeriod, start: number | null, accountId: number | null): string {
  const q = new URLSearchParams({ volume: period });
  if (start !== null) q.set("from", String(start));
  if (accountId !== null) q.set("account", String(accountId));
  return `/analytics?${q}#${TRADED_ANCHOR}`;
}

export interface VolumeLink {
  period: VolumePeriod;
  /** the range start as an <input type="datetime-local"> value in UTC, "" when the link has none */
  from: string;
  account: number | null;
}

/** Reads a volumeLink() query string; null when it is not one (a plain visit to Analytics). */
export function parseVolumeLink(search: string): VolumeLink | null {
  const q = new URLSearchParams(search);
  const period = q.get("volume") as VolumePeriod | null;
  if (!period || !PERIODS.includes(period)) return null;
  const from = Number(q.get("from"));
  const account = Number(q.get("account"));
  return {
    period,
    from: q.get("from") && Number.isFinite(from) ? new Date(from * 1000).toISOString().slice(0, 16) : "",
    account: q.get("account") && Number.isInteger(account) ? account : null,
  };
}
