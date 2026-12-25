import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { StatsPeriod, StatsPeriods } from "@/lib/api";

import { FreshStats, periodRange, periodsUrl } from "./FreshStats";
import { StepUpProvider } from "./StepUpDialog";

const E1 = { id: 4, account_id: 7, started_at: 1_797_984_000, label: "after reverse test", created_by: "owner@x.io" };
const PERIODS: StatsPeriods = {
  scope: "account",
  account_id: 7,
  epochs: [E1],
  current: E1,
  undo: E1,
  periods: [
    { key: "current", kind: "current", label: "Current (since 24 Dec 2026) after reverse test", start: E1.started_at, end: null, epoch_id: 4, epoch_label: E1.label },
    { key: "before", kind: "archive", label: "Archive: until 24 Dec 2026", start: null, end: E1.started_at, epoch_id: null, epoch_label: null },
    { key: "all", kind: "all", label: "All time", start: null, end: null, epoch_id: null, epoch_label: null },
  ],
};

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

function setup({ isOwner = true, account = 7 as number | "all", periods = PERIODS, stepUpFirst = false } = {}) {
  const calls: { method: string; url: string; body: unknown }[] = [];
  let posted = 0;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit) => {
      const method = init?.method ?? "GET";
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      calls.push({ method, url, body });
      if (url.startsWith("/api/stats/periods")) return json(200, periods);
      if (url === "/api/auth/step-up") return json(200, { last_2fa_at: "2026-12-25T10:00:00Z" });
      if (url === "/api/stats/epochs" && method === "POST") {
        posted += 1;
        return stepUpFirst && posted === 1 ? json(403, { detail: "Confirm", code: "step_up_required" }) : json(201, { ...E1, id: 5 });
      }
      if (method === "DELETE") return json(200, E1);
      return json(404, {});
    }),
  );
  const picks: (StatsPeriod | null)[] = [];
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <StepUpProvider>
        <FreshStats account={account} isOwner={isOwner} value="current" onChange={(p) => picks.push(p)} />
      </StepUpProvider>
    </QueryClientProvider>,
  );
  return { calls, picks, writes: () => calls.filter((c) => c.method !== "GET") };
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("period helpers", () => {
  it("keeps the page range for Current and uses the period's bounds with epoch=none otherwise", () => {
    expect(periodRange(null, { from: 10 })).toEqual({ range: { from: 10 }, epoch: "current" });
    expect(periodRange(PERIODS.periods[0], { from: 10 })).toEqual({ range: { from: 10 }, epoch: "current" });
    expect(periodRange(PERIODS.periods[1], { from: 10 })).toEqual({ range: { from: undefined, to: E1.started_at }, epoch: "none" });
    expect(periodRange(PERIODS.periods[2], { from: 10 })).toEqual({ range: { from: undefined, to: undefined }, epoch: "none" });
    expect([periodsUrl(7), periodsUrl("all"), periodsUrl(null)]).toEqual(["/api/stats/periods?account_id=7", "/api/stats/periods?account_id=all", "/api/stats/periods"]);
  });
});

describe("FreshStats", () => {
  it("lists the periods and hands the picked one back", async () => {
    const { picks } = setup({ isOwner: false });
    const select = (await screen.findByLabelText("Stats period")) as HTMLSelectElement;
    await waitFor(() => expect(select.options.length).toBe(3));
    expect([...select.options].map((o) => o.textContent)).toEqual(PERIODS.periods.map((p) => p.label));
    expect(screen.getByTestId("fresh-since").textContent).toContain("(after reverse test)");
    fireEvent.change(select, { target: { value: "all" } });
    expect(picks.at(-1)?.key).toBe("all");
    // a user sees the periods but no buttons
    expect(screen.queryByText("Start fresh stats")).toBeNull();
    expect(screen.queryByText("Undo fresh start")).toBeNull();
  });

  it("owner starts fresh stats with a label after a 2FA code", async () => {
    const { writes } = setup({ stepUpFirst: true });
    fireEvent.click(await screen.findByText("Start fresh stats"));
    fireEvent.change(screen.getByLabelText("Label (optional)"), { target: { value: " after reverse test " } });
    fireEvent.click(screen.getAllByText("Start fresh stats").at(-1) as HTMLElement);
    fireEvent.change(await screen.findByLabelText("6-digit code"), { target: { value: "123456" } });
    fireEvent.click(screen.getByText("Confirm"));
    await waitFor(() => expect(writes().length).toBe(3));
    expect(writes()).toEqual([
      { method: "POST", url: "/api/stats/epochs", body: { account_id: 7, label: "after reverse test" } },
      { method: "POST", url: "/api/auth/step-up", body: { code: "123456" } },
      { method: "POST", url: "/api/stats/epochs", body: { account_id: 7, label: "after reverse test" } },
    ]);
  });

  it("owner starts fresh stats for every account and undoes the newest one", async () => {
    const { writes } = setup({ account: "all" });
    fireEvent.click(await screen.findByText("Start fresh stats"));
    fireEvent.click(screen.getAllByText("Start fresh stats").at(-1) as HTMLElement);
    await waitFor(() => expect(writes().length).toBe(1));
    expect(writes()[0]).toEqual({ method: "POST", url: "/api/stats/epochs", body: { account_id: null, label: null } });
    fireEvent.click(await screen.findByText("Undo fresh start"));
    fireEvent.click(screen.getByText("Undo"));
    await waitFor(() => expect(writes().length).toBe(2));
    expect(writes()[1]).toMatchObject({ method: "DELETE", url: "/api/stats/epochs/4" });
  });

  it("without a fresh start there is only Current and nothing to undo", async () => {
    setup({ periods: { ...PERIODS, epochs: [], current: null, undo: null, periods: [{ key: "current", kind: "current", label: "Current (all time, no fresh start yet)", start: null, end: null, epoch_id: null, epoch_label: null }] } });
    const select = (await screen.findByLabelText("Stats period")) as HTMLSelectElement;
    await waitFor(() => expect(select.options.length).toBe(1));
    expect(screen.queryByText("Undo fresh start")).toBeNull();
    expect(screen.queryByTestId("fresh-since")).toBeNull();
  });
});
