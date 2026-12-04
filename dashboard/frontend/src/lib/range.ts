/**
 * Date-range presets to UTC epoch seconds for /api/summary.
 * Days start at midnight in the chosen IANA time zone (the browser's, or UTC); `to` is exclusive and
 * left open for ranges that run up to now, so the backend uses its own clock.
 */

export type Preset = "today" | "yesterday" | "7d" | "30d" | "all" | "custom";

export const PRESETS: { id: Preset; label: string }[] = [
  { id: "today", label: "Today" },
  { id: "yesterday", label: "Yesterday" },
  { id: "7d", label: "7 days" },
  { id: "30d", label: "30 days" },
  { id: "all", label: "All time" },
  { id: "custom", label: "Custom" },
];

export interface UtcRange {
  from?: number;
  to?: number;
}

interface Wall {
  y: number;
  m: number;
  d: number;
  h: number;
  mi: number;
  s: number;
}

function wallClock(utcMs: number, tz: string): Wall {
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone: tz,
    hourCycle: "h23",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  }).formatToParts(new Date(utcMs));
  const get = (t: string) => Number(parts.find((p) => p.type === t)?.value);
  return { y: get("year"), m: get("month"), d: get("day"), h: get("hour"), mi: get("minute"), s: get("second") };
}

/** Offset of `tz` from UTC at the instant `utcMs`, in ms (Europe/Berlin in winter: +3600000). */
export function zoneOffsetMs(tz: string, utcMs: number): number {
  const w = wallClock(utcMs, tz);
  const asUtc = Date.UTC(w.y, w.m - 1, w.d, w.h, w.mi, w.s);
  return asUtc - Math.floor(utcMs / 1000) * 1000;
}

/** UTC ms of a wall-clock time in `tz`; checked twice so a DST change between guess and answer is handled. */
export function wallToUtcMs(y: number, m: number, d: number, h: number, mi: number, tz: string): number {
  const guess = Date.UTC(y, m - 1, d, h, mi);
  const first = guess - zoneOffsetMs(tz, guess);
  const second = guess - zoneOffsetMs(tz, first);
  return second;
}

/** UTC ms of midnight `daysBack` calendar days before the day containing `nowMs` in `tz`. */
export function startOfDayMs(nowMs: number, tz: string, daysBack = 0): number {
  const w = wallClock(nowMs, tz);
  const day = new Date(Date.UTC(w.y, w.m - 1, w.d - daysBack));
  return wallToUtcMs(day.getUTCFullYear(), day.getUTCMonth() + 1, day.getUTCDate(), 0, 0, tz);
}

/** "2026-12-02T07:30" from an <input type="datetime-local">, read in `tz`, to epoch seconds. */
export function localInputToUtc(value: string, tz: string): number | undefined {
  const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(value);
  if (!m) return undefined;
  const [y, mo, d, h, mi] = m.slice(1).map(Number);
  return wallToUtcMs(y, mo, d, h, mi, tz) / 1000;
}

export function presetRange(
  preset: Preset,
  nowMs: number,
  tz: string,
  custom?: { from?: string; to?: string },
): UtcRange {
  const sec = (ms: number) => ms / 1000;
  switch (preset) {
    case "today":
      return { from: sec(startOfDayMs(nowMs, tz)) };
    case "yesterday":
      return { from: sec(startOfDayMs(nowMs, tz, 1)), to: sec(startOfDayMs(nowMs, tz)) };
    case "7d":
      return { from: sec(startOfDayMs(nowMs, tz, 6)) };
    case "30d":
      return { from: sec(startOfDayMs(nowMs, tz, 29)) };
    case "all":
      return {};
    case "custom":
      return {
        from: custom?.from ? localInputToUtc(custom.from, tz) : undefined,
        to: custom?.to ? localInputToUtc(custom.to, tz) : undefined,
      };
  }
}

/** Query string for /api/summary; empty for all time. */
export function rangeQuery(r: UtcRange): string {
  const q = new URLSearchParams();
  if (r.from !== undefined) q.set("from", String(r.from));
  if (r.to !== undefined) q.set("to", String(r.to));
  const s = q.toString();
  return s ? `?${s}` : "";
}

export function browserTimeZone(): string {
  return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
}

/** "UTC+00:00", "UTC+05:30", "UTC-04:00": the zone's offset at `atMs`, for labels next to the zone name. */
export function offsetLabel(tz: string, atMs: number): string {
  const min = Math.round(zoneOffsetMs(tz, atMs) / 60_000);
  const abs = Math.abs(min);
  const hh = String(Math.floor(abs / 60)).padStart(2, "0");
  const mm = String(abs % 60).padStart(2, "0");
  return `UTC${min < 0 ? "-" : "+"}${hh}:${mm}`;
}
