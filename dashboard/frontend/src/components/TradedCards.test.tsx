import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { VolumeCurrent, VolumeSoFar } from "@/lib/api";
import { parseVolumeLink, TRADED_ANCHOR, volumeLink } from "@/lib/volumeLink";

import { TradedCards, tradedUrl } from "./TradedCards";

const WAIT = { timeout: 4000 };

function so(period: VolumeSoFar["period"], key: string, start: number, volume: number, orders: number, ladders: number, pnl: number): VolumeSoFar {
  return { period, key, start, volume, orders, ladders, pnl, return_pct: volume ? pnl / volume : null };
}

/** The live figures of 2026-12-23 ~14:00 UTC, as the cards should show them. */
const CURRENT: VolumeCurrent = {
  scope: "account",
  account_id: 7,
  unavailable: [],
  tz: "UTC",
  generated_at: 1_798_034_400,
  data_as_of: 1_798_034_390,
  unit: "$",
  day: so("day", "2026-12-23", 1_797_984_000, 138.45, 60, 38, 34.89),
  week: so("week", "2026-W52", 1_797_811_200, 869.19, 303, 170, 55.38),
  month: so("month", "2026-12", 1_796_083_200, 23_411.41, 4_230, 2_194, -820.83),
};

const ZERO: VolumeCurrent = {
  ...CURRENT,
  day: so("day", "2026-12-23", 1, 0, 0, 0, 0),
  week: so("week", "2026-W52", 2, 0, 0, 0, 0),
  month: so("month", "2026-12", 3, 0, 0, 0, 0),
};

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

function setup(reply: () => Promise<Response>, { accountId = 7 as number | null, label = "Snad demo" as string | null, enabled = true } = {}) {
  const urls: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      urls.push(url);
      return reply();
    }),
  );
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <TradedCards accountId={accountId} label={label} enabled={enabled} />
    </QueryClientProvider>,
  );
  return urls;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("TradedCards", () => {
  it("shows the amount staked with P&L, orders and ladders for today, this week and this month", async () => {
    const urls = setup(async () => json(200, CURRENT));
    const day = await screen.findByTestId("traded-day", {}, WAIT);
    await within(day).findByText("$138.45", {}, WAIT);
    expect(within(day).getByText("Traded today")).toBeTruthy();
    expect(within(day).getByText("+$34.89 P&L").className).toContain("text-success");
    expect(within(day).getByText("60 orders, 38 ladders")).toBeTruthy();
    const week = screen.getByTestId("traded-week");
    expect(within(week).getByText("$869.19")).toBeTruthy();
    expect(within(week).getByText("303 orders, 170 ladders")).toBeTruthy();
    const month = screen.getByTestId("traded-month");
    expect(within(month).getByText("$23,411.41")).toBeTruthy();
    expect(within(month).getByText("-$820.83 P&L").className).toContain("text-danger");
    expect(within(month).getByText("4,230 orders, 2,194 ladders")).toBeTruthy();
    expect(screen.getByText(/^Snad demo: amount staked, every first entry plus every Martingale level, won or lost/)).toBeTruthy();
    expect(urls).toEqual(["/api/analytics/volume/current?account_id=7"]);
  });

  it("links each card to the Traded volume panel for its period, start and account", async () => {
    setup(async () => json(200, CURRENT));
    const week = await screen.findByTestId("traded-week", {}, WAIT);
    await within(week).findByText("$869.19", {}, WAIT);
    expect(week.tagName).toBe("A");
    expect(week.getAttribute("href")).toBe(`/analytics?volume=week&from=${CURRENT.week.start}&account=7#${TRADED_ANCHOR}`);
    expect(screen.getByTestId("traded-day").getAttribute("href")).toContain("volume=day&");
    expect(screen.getByTestId("traded-month").getAttribute("href")).toContain(`from=${CURRENT.month.start}`);
  });

  it("says Loading until the numbers arrive", async () => {
    let release: (r: Response) => void = () => {};
    setup(() => new Promise<Response>((ok) => (release = ok)));
    const day = await screen.findByTestId("traded-day", {}, WAIT);
    expect(within(day).getByText("Loading")).toBeTruthy();
    expect(within(day).getByText("-")).toBeTruthy();
    expect(screen.getByTestId("traded-month").getAttribute("href")).toBe(`/analytics?volume=month&account=7#${TRADED_ANCHOR}`);
    release(json(200, CURRENT));
    expect(await within(day).findByText("$138.45", {}, WAIT)).toBeTruthy();
  });

  it("shows zeros and says nothing was traded yet", async () => {
    setup(async () => json(200, ZERO), { accountId: null, label: null });
    const day = await screen.findByTestId("traded-day", {}, WAIT);
    expect(await within(day).findByText("$0.00", {}, WAIT)).toBeTruthy();
    expect(within(day).getByText("$0.00 P&L").className).toContain("text-muted");
    expect(within(day).getByText("nothing traded yet today")).toBeTruthy();
    expect(within(screen.getByTestId("traded-week")).getByText("nothing traded yet this week")).toBeTruthy();
    expect(within(screen.getByTestId("traded-month")).getByText("nothing traded yet this month")).toBeTruthy();
    expect(screen.getByText(/^Amount staked/)).toBeTruthy();
    expect(screen.getByTestId("traded-day").getAttribute("href")).toBe(`/analytics?volume=day&from=1#${TRADED_ANCHOR}`);
  });

  it("says so when the numbers cannot be loaded, and asks nothing while disabled", async () => {
    setup(async () => json(503, { detail: "down", code: "unavailable" }));
    expect(await screen.findByText("Could not load the amounts traded. See Health.", {}, WAIT)).toBeTruthy();
    expect(within(screen.getByTestId("traded-day")).getByText("not available")).toBeTruthy();
    cleanup();
    const urls = setup(async () => json(200, CURRENT), { enabled: false });
    expect(within(await screen.findByTestId("traded-day", {}, WAIT)).getByText("Loading")).toBeTruthy();
    expect(urls).toEqual([]);
  });
});

describe("traded links", () => {
  it("builds the URLs and reads a link back", () => {
    expect(tradedUrl(null)).toBe("/api/analytics/volume/current");
    expect(tradedUrl(8)).toBe("/api/analytics/volume/current?account_id=8");
    expect(volumeLink("month", 1_800_000_000, 8)).toBe("/analytics?volume=month&from=1800000000&account=8#traded-volume");
    expect(parseVolumeLink("?volume=month&from=1800000000&account=8")).toEqual({ period: "month", from: "2027-01-15T08:00", account: 8 });
    expect(parseVolumeLink("?volume=day")).toEqual({ period: "day", from: "", account: null });
    expect(parseVolumeLink("")).toBeNull();
    expect(parseVolumeLink("?volume=year&from=1")).toBeNull();
    expect(parseVolumeLink("?volume=week&from=x&account=y")).toEqual({ period: "week", from: "", account: null });
  });
});
