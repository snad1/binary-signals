/** Money in dollars, or in tournament units with `unit` "T" (shown as T12.50). */
export function money(x: number | null | undefined, unit = "$"): string {
  if (x === null || x === undefined) return "-";
  const abs = Math.abs(x).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  return `${x < 0 ? "-" : ""}${unit}${abs}`;
}

export function signedMoney(x: number | null | undefined, unit = "$"): string {
  if (x === null || x === undefined) return "-";
  return x > 0 ? `+${money(x, unit)}` : money(x, unit);
}

export function pct(x: number | null | undefined, digits = 0): string {
  if (x === null || x === undefined) return "-";
  return `${(x * 100).toFixed(digits)}%`;
}

export function level(lv: number | null | undefined): string {
  if (lv === null || lv === undefined) return "-";
  return lv === 0 ? "direct" : `MG${lv}`;
}

/** Epoch seconds as "2 Dec 2026, 07:00" in the given zone. */
export function dateTime(epochS: number | null | undefined, tz: string): string {
  if (epochS === null || epochS === undefined) return "-";
  return new Date(epochS * 1000).toLocaleString("en-GB", {
    timeZone: tz,
    day: "numeric",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function tone(x: number | null | undefined): "success" | "danger" | "neutral" {
  if (!x) return "neutral";
  return x > 0 ? "success" : "danger";
}

/** An API ISO timestamp as "2 Dec 2026, 07:00" in the browser's zone. */
export function when(iso: string): string {
  return dateTime(Date.parse(iso) / 1000, Intl.DateTimeFormat().resolvedOptions().timeZone);
}

/** Rough age of an API ISO timestamp: "just now", "5 min ago", "3 h ago", "12 days ago". */
export function ago(iso: string, nowMs: number = Date.now()): string {
  const s = Math.max(0, (nowMs - Date.parse(iso)) / 1000);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  const d = Math.floor(s / 86400);
  return `${d} day${d === 1 ? "" : "s"} ago`;
}

/** "Chrome on Windows" style label from a user agent. */
export function device(ua: string | null): string {
  if (!ua) return "Unknown device";
  const browser = /Edg\//.test(ua)
    ? "Edge"
    : /Firefox\//.test(ua)
      ? "Firefox"
      : /Chrome\//.test(ua)
        ? "Chrome"
        : /Safari\//.test(ua)
          ? "Safari"
          : null;
  const os = /iPhone|iPad/.test(ua)
    ? "iOS"
    : /Android/.test(ua)
      ? "Android"
      : /Windows/.test(ua)
        ? "Windows"
        : /Mac OS X/.test(ua)
          ? "macOS"
          : /Linux/.test(ua)
            ? "Linux"
            : null;
  if (browser && os) return `${browser} on ${os}`;
  return browser ?? os ?? ua.slice(0, 40);
}
