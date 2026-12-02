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
}

export class ApiError extends Error {
  constructor(public status: number) {
    super(`API ${status}`);
  }
}

/** GET a JSON endpoint through the same-origin /api proxy. Error bodies are never shown to the user (W-NEXT-09). */
export async function getJson<T>(path: string, signal?: AbortSignal): Promise<T> {
  const res = await fetch(path, { signal, headers: { accept: "application/json" }, cache: "no-store" });
  if (!res.ok) throw new ApiError(res.status);
  return (await res.json()) as T;
}
