import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { AccountControl, Live, Me } from "@/lib/api";

import { EPIC8_NOTE, LiveClient, POLL_MS, clockTime, countdown } from "./LiveClient";
import { StepUpProvider } from "./StepUpDialog";

const me = (role: "owner" | "user"): Me => ({ id: 1, email: "owner@x.io", role, stage: "full", last_2fa_at: null, recovery_codes_left: 10 });

function live(nowS: number, over: Partial<Live["status"]> = {}): Live {
  return {
    generated_at: nowS,
    data_as_of: nowS - 3,
    signals_as_of: nowS - 20,
    max_age_s: 10,
    status: {
      last_activity_utc: nowS - 100,
      last_activity: "order opened",
      heartbeat_utc: null,
      halted: false,
      balance: { value: 880, at: nowS - 100 },
      running: 1,
      scheduled: 1,
      today: { date: "2027-01-15", ladders: 2, pnl: -0.15 },
      newest_signal_utc: nowS - 400,
      signals_readable: true,
      stale: false,
      stale_after_min: 15,
      ...over,
    },
    running: [
      {
        id: 1,
        status: "running",
        asset: "EURUSD_otc",
        direction: "CALL",
        channel: "Chan A",
        created_utc: nowS - 1100,
        entry_utc: nowS - 1000,
        started_utc: nowS - 1000,
        payout_at_entry: 85,
        level: 3,
        attempt: 0,
        max_level: 7,
        base_stake: 1,
        order: { level: 3, attempt: 0, stake: 10.31, payout_pct: 85, status: "open", open_utc: nowS - 235, expected_close_utc: nowS + 65 },
        holding: null,
        note: null,
        staked: 18.23,
        lost: 7.92,
        next: { level: 4, stake: 22.44, payout_pct: 85, staked_after: 40.67 },
      },
      {
        id: 2,
        status: "running",
        asset: "GBPJPY_otc",
        direction: "PUT",
        channel: "Chan B",
        created_utc: nowS - 2100,
        entry_utc: nowS - 2000,
        started_utc: nowS - 2000,
        payout_at_entry: 85,
        level: 2,
        attempt: 0,
        max_level: 7,
        base_stake: 1,
        order: null,
        holding: { level: 2, payout_pct: 55, below_pct: 70 },
        note: "holding at level 2: payout 55.0% < 70%",
        staked: 3.18,
        lost: 3.18,
        next: { level: 2, stake: 4.74, payout_pct: 85, staked_after: 7.92 },
      },
      {
        id: 3,
        status: "scheduled",
        asset: "AUDCAD_otc",
        direction: "CALL",
        channel: "Chan A",
        created_utc: nowS - 60,
        entry_utc: nowS + 240,
        started_utc: null,
        payout_at_entry: null,
        level: 0,
        attempt: 0,
        max_level: 7,
        base_stake: 1,
        order: null,
        holding: null,
        note: null,
        staked: 0,
        lost: 0,
        next: { level: 0, stake: 1, payout_pct: null, staked_after: 1 },
      },
    ],
    recent: [
      { id: 4, status: "won", asset: "EURUSD_otc", direction: "PUT", channel: "Chan A", entry_utc: nowS - 3000, ended_utc: nowS - 2400, final_level: 1, pnl: 0.85, payout_at_entry: 85, note: null, orders: 2, staked: 3.18, biggest_stake: 2.18 },
    ],
  };
}

function control(over: Partial<AccountControl> = {}): AccountControl {
  return {
    account_id: 7,
    label: "Snad demo",
    kind: "demo",
    enabled: true,
    user_email: "owner@x.io",
    balance: 1234.5,
    balance_at: "2027-01-15T08:00:00Z",
    version: 0,
    state: { new_ladders: "allowed", stop_after_current: false, halt_clear_requested_at: null },
    updated_at: null,
    updated_by: null,
    applied_at: null,
    ...over,
  };
}

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

type Opts = { role?: "owner" | "user"; status?: Partial<Live["status"]>; stepUp?: boolean };

function setup({ role = "owner", status = {}, stepUp = false }: Opts = {}) {
  const calls: { method: string; url: string; body: unknown }[] = [];
  let state = control();
  let steppedUp = false;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit) => {
      const method = init?.method ?? "GET";
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      calls.push({ method, url, body });
      if (url === "/api/auth/me") return json(200, me(role));
      if (url === "/api/live") return json(200, live(Date.now() / 1000, status));
      if (url === "/api/live/accounts") return json(200, [state]);
      if (url === "/api/live/accounts/7/history") return json(200, []);
      if (url === "/api/auth/step-up") {
        steppedUp = true;
        return json(200, { ok: true });
      }
      if (url === "/api/live/accounts/7/control") {
        if (stepUp && !steppedUp) return json(403, { detail: "Confirm with a code from your authenticator app.", code: "step_up_required" });
        const paused = body.action === "pause" || body.action === "stop_after_current";
        state = control({ version: state.version + 1, state: { ...state.state, new_ladders: paused ? "paused" : "allowed" } });
        return json(200, state);
      }
      return json(404, { detail: "no", code: "not_found" });
    }),
  );
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <StepUpProvider>
        <LiveClient />
      </StepUpProvider>
    </QueryClientProvider>,
  );
  return { calls, liveCalls: () => calls.filter((c) => c.url === "/api/live").length, posts: () => calls.filter((c) => c.method === "POST") };
}

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("countdown", () => {
  it("formats the time left and says due once it passed", () => {
    expect(countdown(1000, 1000 * 1000 - 65_000)).toBe("1:05");
    expect(countdown(1000, 1000 * 1000 - 3_725_000)).toBe("1:02:05");
    expect(countdown(1000, 1000 * 1000 - 400)).toBe("0:01");
    expect(countdown(1000, 1000 * 1000)).toBe("due");
    expect(clockTime(null)).toBe("-");
  });
});

describe("LiveClient", () => {
  it("shows status, ladders with countdown, next level cost, recent ladders and the data time", async () => {
    setup();
    const table = await screen.findByRole("table", { name: "Running ladders" });
    const row = within(table).getByTestId("ladder-1");
    expect(within(row).getByText("MG3")).toBeTruthy();
    expect(within(row).getByText("$10.31")).toBeTruthy();
    expect(within(row).getByText(/MG4 \$22\.44/)).toBeTruthy();
    expect(within(row).getByText(/at 85%, \$40\.67 in total/)).toBeTruthy();
    expect(within(row).getByLabelText("countdown").textContent).toMatch(/^1:0[4-6]$/);
    const held = within(table).getByTestId("ladder-2");
    expect(within(held).getByText("holding at MG2")).toBeTruthy();
    expect(within(held).getByText("payout 55% under 70%")).toBeTruthy();
    expect(within(within(table).getByTestId("ladder-3")).getByText(/starts in 4:0\d/)).toBeTruthy();
    expect(screen.getByText("$880.00")).toBeTruthy();
    expect(screen.getByText(/Snad demo test: \$1,234\.50/)).toBeTruthy();
    expect(screen.getByText("-$0.15")).toBeTruthy();
    expect(screen.getByTestId("as-of").textContent).toMatch(/^\d\d:\d\d:\d\d$/);
    expect(within(screen.getByRole("table", { name: "Recent ladders" })).getByText("+$0.85")).toBeTruthy();
    expect(screen.getAllByText(EPIC8_NOTE).length).toBeGreaterThan(0);
  });

  it("counts down every second and polls every 10 s", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { liveCalls } = setup();
    const row = await screen.findByTestId("ladder-1");
    const cell = within(row).getByLabelText("countdown");
    const first = cell.textContent;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });
    expect(cell.textContent).not.toBe(first);
    const n = liveCalls();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS);
    });
    await waitFor(() => expect(liveCalls()).toBe(n + 1));
  });

  it("warns about HALT and a stale bot", async () => {
    setup({ status: { halted: true, stale: true } });
    expect(await screen.findByText(/HALTED: the bot found data\/HALT/)).toBeTruthy();
    expect(screen.getByText(/Stale: no bot activity for 15 minutes/)).toBeTruthy();
  });

  it("non-owners see a note and never load the bot data", async () => {
    const { liveCalls } = setup({ role: "user" });
    expect(await screen.findByText(/for the owner only until each Pocket Option account runs its own bot/)).toBeTruthy();
    expect(liveCalls()).toBe(0);
  });

  it("pause is sent straight away and recorded with the Epic 8 note", async () => {
    const { posts } = setup();
    const pause = await screen.findByText("Pause new ladders");
    fireEvent.click(pause);
    await screen.findByText(`Pause new ladders: recorded. ${EPIC8_NOTE}`);
    expect(posts()).toEqual([{ method: "POST", url: "/api/live/accounts/7/control", body: { action: "pause" } }]);
    await waitFor(() => expect(screen.getByText("new ladders paused")).toBeTruthy());
  });

  it("clear HALT asks to confirm, then for a 2FA code, then retries", async () => {
    const { posts } = setup({ stepUp: true });
    fireEvent.click(await screen.findByText("Clear HALT"));
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText(/Only do this after checking why it halted/)).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: "Clear HALT" }));
    const code = await screen.findByLabelText("6-digit code");
    fireEvent.change(code, { target: { value: "123456" } });
    fireEvent.click(screen.getByText("Confirm"));
    await screen.findByText(`Clear HALT: recorded. ${EPIC8_NOTE}`);
    expect(posts().map((p) => p.url)).toEqual(["/api/live/accounts/7/control", "/api/auth/step-up", "/api/live/accounts/7/control"]);
  });
});
