import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { Analytics, Claims, Me, PoAccount, RateRow, Summary } from "@/lib/api";

import { AnalyticsClient, analyticsUrl, AnalyticsView, ClaimsView, FeatureTables } from "./AnalyticsClient";
import { BalanceChart, Bars, HBars, RateBars } from "./charts";

// a loaded shared test machine can take over a second for the first render
const WAIT = { timeout: 5000 };
const fe = { wins: 0, n: 0, rate: null, ci_low: null, ci_high: null, break_even: null, verdict: null };

function summary(pnl: number): Summary {
  return {
    range: { start: null, end: null },
    generated_at: 1800259200,
    data_as_of: 1800259200,
    halted: false,
    balance: { start: 1000, end: 1000 + pnl, pnl, pnl_pct: pnl / 1000 },
    per_day: [
      { date: "2027-01-15", ladders: 3, pnl: 2.5 },
      { date: "2027-01-16", ladders: 2, pnl: -1.0 },
    ],
    ladders: { total: 5, finished: 5, won: 5, full_loss: 0, stopped_early: 0, stopped_early_pnl: 0, pnl, by_status: {} },
    wins_per_level: [
      { level: 0, label: "direct", count: 3 },
      { level: 1, label: "MG1", count: 2 },
    ],
    per_level: [],
    deepest: { level: 1, count: 2 },
    biggest_stake: 2.18,
    most_in_one_ladder: 3.18,
    biggest_drop: 1.0,
    peak_at_risk: 3.18,
    first_entry: { wins: 3, n: 5, rate: 0.6, ci_low: 0.23, ci_high: 0.88, break_even: 0.54, verdict: "not_significant" },
    signals: 6,
    channels: [{ name: "PocketSignals", signals: 6, ladders: 5, finished: 5, won: 5, full_loss: 0, pnl, deepest_level: 1, first_entry: fe, skipped_late: 0, skipped_no_equivalent: 1 }],
  } as Summary;
}

function row(key: string, wins: number, n: number, small = n < 30): RateRow {
  return { key, label: key, wins, n, rate: n ? wins / n : null, ci_low: 0.3, ci_high: 0.7, break_even: 0.54, small };
}

function analytics(scope: "account" | "all", pnl: number): Analytics {
  return {
    scope,
    account_id: scope === "all" ? null : 7,
    accounts:
      scope === "all"
        ? [
            { account_id: 7, label: "Alice one", balance: { start: 1000, end: 1001, pnl: 1, pnl_pct: 0.001 }, ladders: 1, finished: 1, won: 1, full_loss: 0, pnl: 1, first_entry: fe },
            { account_id: 8, label: "Alice two", balance: { start: 500, end: 500.5, pnl: 0.5, pnl_pct: 0.001 }, ladders: 1, finished: 1, won: 1, full_loss: 0, pnl: 0.5, first_entry: fe },
          ]
        : null,
    unavailable: [],
    tz: "UTC",
    summary: summary(pnl),
    balance_curve: [
      { t: 1, balance: 1000, peak: 1000, drawdown: 0 },
      { t: 2, balance: 1001, peak: 1001, drawdown: 0 },
      { t: 3, balance: 1000, peak: 1001, drawdown: 1 },
    ],
    skips: [{ reason: "no_equivalent", label: "asset not on Pocket Option", stage: "signal", count: 1 }],
    stopped: { count: 0, pnl: 0, by_reason: [], ladders: [] },
    assets: [{ asset: "EURUSD_otc", asset_class: "forex_otc", ladders: 5, finished: 5, won: 5, full_loss: 0, pnl, deepest_level: 1, first_entry: fe, skipped: 0 }],
    features: [
      { key: "payout", title: "Payout at entry", rows: [row("85-89%", 20, 40), row("90% and up", 3, 5)] },
      { key: "hour", title: "Hour of day", rows: [row("08", 3, 5)] },
    ],
    first_entries: 45,
    min_n: 30,
  };
}

const claims: Claims = {
  range: { start: null, end: null },
  generated_at: 1,
  data_as_of: 1,
  payout: 0.85,
  channels: [
    {
      chat_id: "1", label: "Magic Trader", tz: "UTC-3", max_mg: 2, signals: 286, decided: 286, per_day: 20.4, span_days: 14,
      otc: 0.13, deriv: 0.48, late: 0, first_entry: { wins: 148, n: 286, rate: 0.517, ci_low: 0.46, ci_high: 0.57, break_even: 0.54 },
      sequences_won: { wins: 261, n: 286, rate: 0.913, ci_low: 0.87, ci_high: 0.94, break_even: 0.903 }, break_even_l7: 0.998,
      full_loss_l7_units: 427, levels: [{ level: "0", count: 148 }, { level: "G", count: 113 }, { level: "X", count: 3 }],
      no_result: 3, losses_posted: 22, cancelled: 0, pending: 0, after_first_full_loss: { won: 10, taken: 10 }, posts_results: true,
      days: [{ day: "2026-12-03", sequence: "0 0 G L" }], yesterday: { day: "2026-12-03", sequence: "0 0 G L" }, report_lines: [],
    },
    {
      chat_id: "2", label: "PocketSignals", tz: "UTC+0", max_mg: 0, signals: 401, decided: 401, per_day: 102.4, span_days: 4,
      otc: 0.95, deriv: 0.04, late: 0, first_entry: { wins: 0, n: 401, rate: 0, ci_low: 0, ci_high: 0.01, break_even: 0.54 },
      sequences_won: { wins: 0, n: 401, rate: 0, ci_low: 0, ci_high: 0.01, break_even: 0.54 }, break_even_l7: 0.998,
      full_loss_l7_units: 427, levels: [{ level: "0", count: 0 }, { level: "X", count: 401 }], no_result: 401, losses_posted: 0,
      cancelled: 0, pending: 0, after_first_full_loss: { won: 0, taken: 5 }, posts_results: false, days: [],
      yesterday: { day: "2026-12-03", sequence: null }, report_lines: [],
    },
  ],
};

function account(id: number, label: string): PoAccount {
  return { id, user_id: 2, user_email: "alice@x.io", label, kind: "demo", enabled: true, has_session: true, session_fingerprint: "ab", session_updated_at: null, endpoints: [], created_at: "2027-01-15T08:00:00Z", last_test: null } as PoAccount;
}

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

function volumePage(q: URLSearchParams) {
  const offset = Number(q.get("offset") ?? 0);
  const row = (i: number) => ({ period: `2027-01-${String(40 - i).padStart(2, "0")}`, group: "total", key: "", label: "All channels", volume: 10 + i, orders: 3, ladders: 2, won: 2, full_loss: 0, stopped: 0, pnl: 1.7, return_pct: 0.17, avg_ladder_volume: 5, max_ladder_volume: 7.92, biggest_stake: 4.74, deepest_level: 2 });
  const rows = Array.from({ length: 40 }, (_, i) => row(i)).slice(offset, offset + Number(q.get("limit") ?? 50));
  return { scope: "account", account_id: 7, unavailable: [], tz: "UTC", period: q.get("period"), group: q.get("group"), totals: { ...row(0), period: "all", label: "Total", volume: 1180, pnl: 68 }, periods: 40, rows, total_rows: 40, limit: Number(q.get("limit")), offset, data_as_of: null, unit: "$" };
}

const STATS_PERIODS = {
  scope: "account",
  account_id: 7,
  epochs: [{ id: 4, account_id: 7, started_at: 1_797_984_000, label: "fresh", created_by: "owner@x.io" }],
  current: { id: 4, account_id: 7, started_at: 1_797_984_000, label: "fresh", created_by: "owner@x.io" },
  undo: null,
  periods: [
    { key: "current", kind: "current", label: "Current (since 24 Dec 2026) fresh", start: 1_797_984_000, end: null, epoch_id: 4, epoch_label: "fresh" },
    { key: "before", kind: "archive", label: "Archive: until 24 Dec 2026", start: null, end: 1_797_984_000, epoch_id: null, epoch_label: null },
    { key: "all", kind: "all", label: "All time", start: null, end: null, epoch_id: null, epoch_label: null },
  ],
};

function setup(role: "owner" | "user", accounts: PoAccount[]) {
  const urls: string[] = [];
  const me: Me = { id: 2, email: "alice@x.io", role, stage: "full", last_2fa_at: null, recovery_codes_left: 10 };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      urls.push(url);
      if (url === "/api/auth/me") return json(200, me);
      if (url === "/api/po-accounts") return json(200, accounts);
      if (url.startsWith("/api/stats/periods")) return json(200, STATS_PERIODS);
      if (url.startsWith("/api/analytics/claims")) return json(200, claims);
      if (url.startsWith("/api/analytics/volume")) return json(200, volumePage(new URL(url, "http://x").searchParams));
      if (url.startsWith("/api/analytics")) {
        const acc = new URL(url, "http://x").searchParams.get("account_id");
        return json(200, analytics(acc === "all" ? "all" : "account", acc === "all" ? 1.5 : 4.25));
      }
      return json(404, { detail: "no", code: "not_found" });
    }),
  );
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <AnalyticsClient />
    </QueryClientProvider>,
  );
  return urls;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("analyticsUrl", () => {
  it("adds range, account and a non-UTC zone", () => {
    expect(analyticsUrl("/api/analytics", {}, null)).toBe("/api/analytics");
    expect(analyticsUrl("/api/analytics", { from: 10, to: 20 }, 7, "UTC")).toBe("/api/analytics?from=10&to=20&account_id=7");
    expect(analyticsUrl("/api/analytics", { from: 10 }, "all", "Africa/Accra")).toBe(
      "/api/analytics?from=10&account_id=all&tz=Africa%2FAccra",
    );
    expect(analyticsUrl("/api/analytics", { to: 20 }, 7, undefined, "none")).toBe("/api/analytics?to=20&account_id=7&epoch=none");
  });
});

describe("AnalyticsClient", () => {
  it("an archive period reads its own bounds with epoch=none for the page, volume and CSV", async () => {
    const urls = setup("user", [account(7, "Alice one")]);
    const picker = (await screen.findByLabelText("Stats period", {}, WAIT)) as HTMLSelectElement;
    await waitFor(() => expect(picker.options.length).toBe(3), WAIT);
    expect(screen.getByLabelText("Stats period")).toBeTruthy();
    fireEvent.change(picker, { target: { value: "before" } });
    await waitFor(() => expect(urls.some((u) => u === "/api/analytics?to=1797984000&account_id=7&epoch=none")).toBe(true), WAIT);
    await waitFor(() => expect(urls.some((u) => u.startsWith("/api/analytics/volume?to=1797984000&account_id=7&epoch=none"))).toBe(true), WAIT);
    expect((screen.getByText("Export ladders (CSV)") as HTMLAnchorElement).getAttribute("href")).toBe(
      "/api/analytics/export/ladders.csv?to=1797984000&account_id=7&epoch=none",
    );
    expect(screen.getByTestId("period-note").textContent).toContain("Archive: until 24 Dec 2026");
  });

  it("shows the report numbers, charts, export links and claims for the user's account", async () => {
    const urls = setup("user", [account(7, "Alice one"), account(8, "Alice two")]);
    expect(await screen.findByText("Balance and drawdown", {}, WAIT)).toBeTruthy();
    expect(screen.getByText("+$4.25", { selector: "div" })).toBeTruthy();
    expect(screen.getByTestId("drawdown")).toBeTruthy();
    expect(screen.getAllByTestId("bar").length).toBe(4); // 2 days + 2 won-at levels
    const exp = screen.getByText("Export ladders (CSV)") as HTMLAnchorElement;
    expect(exp.getAttribute("href")).toMatch(/^\/api\/analytics\/export\/ladders\.csv\?from=\d+(\.\d+)?&account_id=7$/);
    expect(await screen.findByText("Channels' own claims (paper, unverified)", {}, WAIT)).toBeTruthy();
    expect(urls.some((u) => u.startsWith("/api/analytics?") && u.includes("account_id=7"))).toBe(true);
  });

  it("offers the all-accounts total and shows one row per account", async () => {
    const urls = setup("user", [account(7, "Alice one"), account(8, "Alice two")]);
    const picker = (await screen.findByLabelText("Account", {}, WAIT)) as HTMLSelectElement;
    expect([...picker.options].map((o) => o.textContent)).toEqual(["Alice one (DEMO)", "Alice two (DEMO)", "All accounts (total)"]);
    fireEvent.change(picker, { target: { value: "all" } });
    expect(await screen.findByText("Per account", {}, WAIT)).toBeTruthy();
    expect(screen.getByText("Alice two")).toBeTruthy();
    expect(urls.some((u) => u.includes("account_id=all"))).toBe(true);
  });

  it("shows the traded volume with totals, pages through it and links the CSV", async () => {
    const urls = setup("user", [account(7, "Alice one")]);
    const table = await screen.findByRole("table", { name: "Traded volume" }, WAIT);
    expect(within(table).getAllByRole("row").length).toBe(1 + 31 + 1); // head, one page, totals
    expect(within(screen.getByTestId("volume-totals")).getByText("$1,180.00")).toBeTruthy();
    expect(screen.getByText("Rows 1-31 of 40")).toBeTruthy();
    expect(urls.some((u) => u.startsWith("/api/analytics/volume?") && u.includes("period=day") && u.includes("limit=31") && u.includes("offset=0"))).toBe(true);
    fireEvent.click(screen.getByText("Older"));
    expect(await screen.findByText("Rows 32-40 of 40", {}, WAIT)).toBeTruthy();
    expect((screen.getByText("Older") as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("Volume period"), { target: { value: "month" } });
    expect(await screen.findByText("Rows 1-31 of 40", {}, WAIT)).toBeTruthy();
    expect(urls.some((u) => u.includes("period=month") && u.includes("offset=0"))).toBe(true);
    const csv = screen.getByText("Export volume (CSV)") as HTMLAnchorElement;
    expect(csv.getAttribute("href")).toMatch(/^\/api\/analytics\/export\/volume\.csv\?.*account_id=7.*period=month&group=total$/);
    expect([...(screen.getByLabelText("Volume split") as HTMLSelectElement).options].map((o) => o.value)).toEqual(["total", "channel"]);
  });

  it("a user with one account gets no total option", async () => {
    setup("user", [account(7, "Alice one")]);
    const picker = (await screen.findByLabelText("Account", {}, WAIT)) as HTMLSelectElement;
    expect([...picker.options].map((o) => o.value)).toEqual(["7"]);
  });

  it("the range picker sends the custom from/to and the zone", async () => {
    const urls = setup("user", [account(7, "Alice one")]);
    await screen.findByText("Balance and drawdown", {}, WAIT);
    fireEvent.click(screen.getByRole("button", { name: "Custom" }));
    fireEvent.change(screen.getByLabelText("From"), { target: { value: "2027-01-15T07:30" } });
    fireEvent.change(screen.getByLabelText("To"), { target: { value: "2027-01-16T07:30" } });
    const from = Date.parse("2027-01-15T07:30:00Z") / 1000;
    await waitFor(() => expect(urls.some((u) => u.includes(`from=${from}&to=${from + 86400}`))).toBe(true), WAIT);
  });

  it("a link from the Live page's traded cards opens that period, range and account at the volume panel", async () => {
    const scroll = vi.fn();
    Element.prototype.scrollIntoView = scroll;
    window.history.pushState({}, "", "/analytics?volume=week&from=1800000000&account=8#traded-volume");
    try {
      const urls = setup("user", [account(7, "Alice one"), account(8, "Alice two")]);
      await screen.findByRole("table", { name: "Traded volume" }, WAIT);
      expect((screen.getByLabelText("Volume period") as HTMLSelectElement).value).toBe("week");
      expect((screen.getByLabelText("Account") as HTMLSelectElement).value).toBe("8");
      expect((screen.getByLabelText("From") as HTMLInputElement).value).toBe("2027-01-15T08:00");
      const vol = urls.filter((u) => u.startsWith("/api/analytics/volume?"));
      expect(vol.every((u) => u.includes("from=1800000000&account_id=8") && u.includes("period=week"))).toBe(true);
      expect(scroll).toHaveBeenCalled();
      fireEvent.change(screen.getByLabelText("Account"), { target: { value: "7" } });
      await waitFor(() => expect(urls.some((u) => u.startsWith("/api/analytics/volume?") && u.includes("account_id=7"))).toBe(true), WAIT);
    } finally {
      window.history.pushState({}, "", "/");
    }
  });
});

describe("FeatureTables", () => {
  it("lists every split with n, interval and break-even, and tags the small ones", () => {
    render(<FeatureTables tables={analytics("account", 1).features} minN={30} total={45} />);
    const table = screen.getByRole("table", { name: "Payout at entry" });
    const rows = within(table).getAllByRole("row");
    expect(rows.length).toBe(3);
    expect(within(rows[1]).getByText("50%")).toBeTruthy();
    expect(within(rows[1]).getByText("30%-70%")).toBeTruthy();
    expect(within(rows[1]).queryByText("too small")).toBeNull();
    expect(within(rows[2]).getByText("too small")).toBeTruthy();
    expect(screen.getByText(/fewer than 30 entries are greyed/)).toBeTruthy();
  });
});

describe("ClaimsView", () => {
  it("shows the claimed rates, levels and per-day sequences, and flags a source that never posts results", () => {
    render(<ClaimsView data={claims} />);
    expect(screen.getByText(/First entry right \(claimed\): 51\.7% of 286/)).toBeTruthy();
    expect(screen.getByText("G: 113")).toBeTruthy();
    expect(screen.getByText("2026-12-03: 0 0 G L")).toBeTruthy();
    expect(screen.getByText(/never posts results/)).toBeTruthy();
  });
});

describe("charts", () => {
  it("render with data and say so when empty", () => {
    render(
      <>
        <BalanceChart points={[{ t: 1, balance: 10, peak: 10 }, { t: 2, balance: 8, peak: 10 }]} label="curve" />
        <Bars bars={[{ label: "a", value: 2 }, { label: "b", value: -1 }]} label="bars" />
        <HBars bars={[{ label: "EURUSD_otc", value: -3 }]} label="assets" />
        <RateBars rows={[row("08", 1, 2)]} label="rates" />
      </>,
    );
    expect(screen.getByRole("img", { name: "curve" })).toBeTruthy();
    expect(screen.getAllByTestId("bar").length).toBe(2);
    expect(screen.getByText("-$3.00")).toBeTruthy();
    expect(screen.getByTestId("rate").className).toContain("opacity-50");
    cleanup();
    render(<BalanceChart points={[]} label="none" />);
    expect(screen.getByText(/Not enough settled orders/)).toBeTruthy();
  });
});

describe("tournament dry run", () => {
  it("shows a tournament account's numbers in T units with the dry-run note", () => {
    render(<AnalyticsView data={{ ...analytics("account", -2.5), kind: "tournament", unit: "T" }} tz="UTC" />);
    expect(screen.getByRole("note").textContent).toMatch(/Tournament dry run, in tournament units/);
    expect(screen.getAllByText("-T2.50").length).toBeGreaterThan(0);
    expect(document.body.textContent).not.toContain("-$2.50");
  });

  it("a demo account keeps dollars and no note", () => {
    render(<AnalyticsView data={analytics("account", -2.5)} tz="UTC" />);
    expect(screen.queryByRole("note")).toBeNull();
    expect(screen.getAllByText("-$2.50").length).toBeGreaterThan(0);
  });
});

describe("Reverse panel", () => {
  const reverse = {
    groups: [
      { key: "normal" as const, label: "As posted", ladders: 40, finished: 40, won: 39, full_loss: 1, pnl: 12.5, first_entry: { ...fe, wins: 20, n: 40, rate: 0.5, ci_low: 0.35, ci_high: 0.65, break_even: 0.54 } },
      { key: "reversed" as const, label: "Reversed", ladders: 3, finished: 3, won: 3, full_loss: 0, pnl: -1.25, first_entry: { ...fe, wins: 2, n: 3, rate: 0.667, ci_low: 0.2, ci_high: 0.94, break_even: 0.54 } },
    ],
    shadow: [
      { channel: "All channels", all: true, n: 43, reversed_n: 3, as_posted: row("as_posted", 21, 43), opposite: row("opposite", 22, 43) },
      { channel: "Magic Trader", all: false, n: 5, reversed_n: 0, as_posted: row("as_posted", 2, 5), opposite: row("opposite", 3, 5) },
    ],
  };

  it("shows reversed vs as posted and the shadow rows, and only when the API sends them", () => {
    render(<AnalyticsView data={{ ...analytics("account", 1), reverse }} tz="UTC" />);
    const groups = screen.getByRole("table", { name: "Reversed vs as posted" });
    const rev = within(groups).getByText("Reversed").closest("tr") as HTMLElement;
    expect(rev.textContent).toContain("-$1.25");
    expect(rev.textContent).toContain("67% of 3 (20%-94%)");
    expect(rev.className).toContain("text-subtle");
    const shadow = screen.getByRole("table", { name: "Shadow comparison" });
    const magic = within(shadow).getByText("Magic Trader").closest("tr") as HTMLElement;
    expect(magic.textContent).toContain("40% (30%-70%)");
    expect(magic.textContent).toContain("60% (30%-70%)");
    expect(within(magic).getByText("too small")).toBeTruthy();
    cleanup();
    render(<AnalyticsView data={analytics("account", 1)} tz="UTC" />);
    expect(screen.queryByRole("table", { name: "Shadow comparison" })).toBeNull();
  });
});

describe("Instant entry panel", () => {
  const instant = {
    groups: [
      { key: "scheduled" as const, label: "At the entry time", ladders: 40, finished: 40, won: 39, full_loss: 1, pnl: 12.5, first_entry: { ...fe, wins: 20, n: 40, rate: 0.5, ci_low: 0.35, ci_high: 0.65, break_even: 0.54 }, avg_schedule_to_place_s: 0.4 },
      { key: "instant" as const, label: "Instant entry", ladders: 3, finished: 3, won: 3, full_loss: 0, pnl: 2.55, first_entry: { ...fe, wins: 2, n: 3, rate: 0.667, ci_low: 0.2, ci_high: 0.94, break_even: 0.54 }, avg_schedule_to_place_s: -184.2 },
    ],
  };

  it("shows instant vs scheduled with the delay from the schedule, and only when the API sends it", () => {
    render(<AnalyticsView data={{ ...analytics("account", 1), instant }} tz="UTC" />);
    const table = screen.getByRole("table", { name: "Instant vs scheduled" });
    const inst = within(table).getByText("Instant entry").closest("tr") as HTMLElement;
    expect(inst.textContent).toContain("+$2.55");
    expect(inst.textContent).toContain("67% of 3 (20%-94%)");
    expect(inst.textContent).toContain("-184 s");
    expect(inst.className).toContain("text-subtle");
    expect((within(table).getByText("At the entry time").closest("tr") as HTMLElement).textContent).toContain("0 s");
    cleanup();
    render(<AnalyticsView data={analytics("account", 1)} tz="UTC" />);
    expect(screen.queryByRole("table", { name: "Instant vs scheduled" })).toBeNull();
  });
});
