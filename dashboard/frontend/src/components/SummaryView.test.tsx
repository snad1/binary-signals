import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import type { Summary } from "@/lib/api";

import { SummaryView } from "./SummaryView";

const fe = { wins: 1, n: 4, rate: 0.25, ci_low: 0.05, ci_high: 0.7, break_even: 0.54, verdict: "not_significant" as const };

const sample: Summary = {
  range: { start: null, end: null },
  generated_at: 1800259200,
  data_as_of: 1800259200,
  halted: false,
  balance: { start: 900, end: 473.54, pnl: -426.46, pnl_pct: -0.4738 },
  per_day: [
    { date: "2027-01-15", ladders: 2, pnl: 1.7 },
    { date: "2027-01-16", ladders: 2, pnl: -428.16 },
  ],
  ladders: {
    total: 5,
    finished: 3,
    won: 2,
    full_loss: 1,
    stopped_early: 1,
    stopped_early_pnl: -1,
    pnl: -426.46,
    by_status: { won: 2, full_loss: 1, capped: 1, aborted: 1 },
  },
  wins_per_level: [
    { level: 0, label: "direct", count: 1 },
    { level: 2, label: "MG2", count: 1 },
  ],
  per_level: [],
  deepest: { level: 7, count: 1 },
  biggest_stake: 231.35,
  most_in_one_ladder: 427.16,
  biggest_drop: 428.16,
  peak_at_risk: 427.16,
  first_entry: fe,
  signals: 7,
  channels: [
    {
      name: "PocketSignals",
      signals: 4,
      ladders: 3,
      finished: 2,
      won: 2,
      full_loss: 0,
      pnl: 0.7,
      deepest_level: 2,
      first_entry: fe,
      skipped_late: 1,
      skipped_no_equivalent: 0,
    },
  ],
};

afterEach(cleanup);

describe("SummaryView", () => {
  it("shows the report numbers as cards", () => {
    render(<SummaryView data={sample} tz="UTC" />);
    expect(screen.getByText("$473.54")).toBeTruthy();
    expect(screen.getByText("from $900.00 at start")).toBeTruthy();
    expect(screen.getByText("-$426.46")).toBeTruthy();
    expect(screen.getByText("MG7")).toBeTruthy();
    expect(screen.getByText("$231.35")).toBeTruthy();
    expect(screen.getByText("-$428.16", { selector: "div" })).toBeTruthy();
    expect(screen.getByText("2 won, 1 lost all the way, 1 stopped early (-$1.00)")).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("lists sources with skipped counts", () => {
    render(<SummaryView data={sample} tz="UTC" />);
    const row = screen.getByText("PocketSignals").closest("tr");
    expect(row).not.toBeNull();
    const cells = within(row as HTMLElement).getAllByRole("cell").map((c) => c.textContent);
    expect(cells).toEqual(["PocketSignals", "4", "2", "2", "0", "+$0.70", "MG2", "25% of 4", "1", "0"]);
  });

  it("warns when the bot is halted", () => {
    render(<SummaryView data={{ ...sample, halted: true }} tz="UTC" />);
    expect(screen.getByRole("alert").textContent).toContain("HALTED");
  });
});
