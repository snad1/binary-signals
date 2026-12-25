import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { AccountControl, BotLink, Live, Me } from "@/lib/api";

import { EPIC8_NOTE, LiveClient, OPEN_ORDER_NOTE, POLL_MS, RESTART_NOTE, clockTime, countdown, expiryText, heldFor, ladderActions, liveUrl, shortVersion } from "./LiveClient";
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
        holding: { level: 2, payout_pct: 55, below_pct: 70, since_utc: nowS - 7_530 },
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
        expiry_s: 60,
        expiry_source: "signal",
        instant: true,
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
    bot: null,
    ...over,
  };
}

function botLink(over: Partial<BotLink> = {}): BotLink {
  return {
    received_at: new Date(Date.now() - 5_000).toISOString(),
    heartbeat_age_s: 5,
    heartbeat_stale: false,
    connected: true,
    demo_verified: true,
    balance: 9876.5,
    state: "running",
    source: "dashboard",
    halted: false,
    halt_reason: null,
    applied_version: "0123456789abcdef",
    latest_version: "0123456789abcdef",
    in_sync: true,
    mismatch_since: null,
    version_warning: false,
    applied_money_version: 3,
    latest_money_version: 3,
    applied_control_version: 2,
    running: 1,
    scheduled: 0,
    note: null,
    bot_version: "0.1.0",
    ...over,
  };
}

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

type Opts = { role?: "owner" | "user"; status?: Partial<Live["status"]>; stepUp?: boolean; bot?: BotLink | null; extra?: AccountControl[]; accounts?: AccountControl[] | null };

function setup({ role = "owner", status = {}, stepUp = false, bot = null, extra = [], accounts = null }: Opts = {}) {
  const calls: { method: string; url: string; body: unknown }[] = [];
  let state = control({ bot });
  let steppedUp = false;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit) => {
      const method = init?.method ?? "GET";
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      calls.push({ method, url, body });
      if (url === "/api/auth/me") return json(200, me(role));
      if (url === "/api/live" || url.startsWith("/api/live?")) return json(200, live(Date.now() / 1000, status));
      if (url === "/api/live/accounts") return json(200, accounts ?? [state, ...extra]);
      if (url.startsWith("/api/analytics/volume/current")) {
        const acc = new URL(url, "http://x").searchParams.get("account_id");
        const p = (period: string, volume: number) => ({ period, key: period, start: 1_797_984_000, volume, orders: 5, ladders: 3, pnl: 1.7, return_pct: 0.1 });
        return json(200, { scope: "account", account_id: Number(acc), unavailable: [], tz: "UTC", generated_at: 0, data_as_of: 0, unit: "$", day: p("day", acc === "8" ? 2 : 12.34), week: p("week", 56.78), month: p("month", 901.23) });
      }
      if (url === "/api/live/accounts/7/history" || url === "/api/live/accounts/8/history") return json(200, []);
      if (url === "/api/auth/step-up") {
        steppedUp = true;
        return json(200, { ok: true });
      }
      const lad = url.match(/^\/api\/live\/accounts\/7\/ladders\/(\d+)\/control$/);
      if (lad) return json(200, { ladder_id: Number(lad[1]), action: body.action, version: 1, created_at: "2027-01-15T08:00:00Z", created_by: "owner@x.io", applied: false });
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
  return { calls, liveCalls: () => calls.filter((c) => c.url === "/api/live" || c.url.startsWith("/api/live?")).length, posts: () => calls.filter((c) => c.method === "POST") };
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

  it("says how long a ladder has been holding", () => {
    expect(heldFor(1000, 1000 * 1000 + 59_000)).toBe("0 min");
    expect(heldFor(1000, 1000 * 1000 + 12 * 60_000)).toBe("12 min");
    expect(heldFor(1000, 1000 * 1000 + 3 * 3_600_000 + 5 * 60_000)).toBe("3 h 05 min");
    expect(heldFor(1000, 900 * 1000)).toBe("0 min");
  });
});

describe("LiveClient", () => {
  it("shows P&L since the fresh start next to the real balance, only when there is one", async () => {
    setup({ status: { since_epoch: { started_at: 1_797_984_000, label: "after reverse test", ladders: 3, pnl: -1.25 } } });
    const card = (await screen.findByText("P&L since fresh start", undefined, { timeout: 4000 })).parentElement as HTMLElement;
    expect(card.textContent).toContain("-$1.25");
    expect(card.textContent).toContain("3 ladders since");
    expect(card.textContent).toContain("after reverse test");
    expect(screen.getByText("Balance")).toBeTruthy();
    cleanup();
    vi.unstubAllGlobals();
    setup();
    await screen.findByText("Balance", undefined, { timeout: 4000 });
    expect(screen.queryByText("P&L since fresh start")).toBeNull();
  });

  it("shows status, ladders with countdown, next level cost, recent ladders and the data time", async () => {
    setup();
    // the ladders load after the account list (two round trips), so allow for a busy machine
    const table = await screen.findByRole("table", { name: "Running ladders" }, { timeout: 4000 });
    const row = within(table).getByTestId("ladder-1");
    expect(within(row).getByText("MG3")).toBeTruthy();
    expect(within(row).getByText("$10.31")).toBeTruthy();
    expect(within(row).getByText(/MG4 \$22\.44/)).toBeTruthy();
    expect(within(row).getByText(/at 85%, \$40\.67 in total/)).toBeTruthy();
    expect(within(row).getByLabelText("countdown").textContent).toMatch(/^1:0[4-6]$/);
    const held = within(table).getByTestId("ladder-2");
    expect(within(held).getByText("holding at MG2")).toBeTruthy();
    expect(within(held).getByText("payout 55% under 70%")).toBeTruthy();
    expect(within(held).getByTestId("held-for").textContent).toBe(`holding for 2 h 05 min. ${RESTART_NOTE}`);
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

  it("a user with no PO account sees a note and never loads bot data", async () => {
    const { calls, liveCalls } = setup({ role: "user", accounts: [] });
    expect(await screen.findByText(/Add a Pocket Option account to see its bot here/)).toBeTruthy();
    expect(liveCalls()).toBe(0);
    expect(calls.some((c) => c.url.startsWith("/api/analytics/volume/current"))).toBe(false);
    expect(screen.queryByTestId("traded-day")).toBeNull();
  });

  it("puts the amounts traded today, this week and this month at the top, for the account shown", async () => {
    const other = control({ account_id: 8, label: "Second demo", user_email: "bob@x.io" });
    const { calls } = setup({ extra: [other] });
    const day = await screen.findByTestId("traded-day");
    expect(await within(day).findByText("$12.34")).toBeTruthy();
    expect(within(day).getByText("+$1.70 P&L")).toBeTruthy();
    expect(within(screen.getByTestId("traded-week")).getByText("$56.78")).toBeTruthy();
    expect(within(screen.getByTestId("traded-month")).getByText("5 orders, 3 ladders")).toBeTruthy();
    expect(day.getAttribute("href")).toBe("/analytics?volume=day&from=1797984000&account=7#traded-volume");
    const bots = screen.getByRole("table", { name: "Bots" });
    expect(day.compareDocumentPosition(bots) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(calls.some((c) => c.url === "/api/analytics/volume/current?account_id=7")).toBe(true);
    fireEvent.click(within(within(bots).getByTestId("bot-row-8")).getByRole("button", { name: "Show" }));
    expect(await within(screen.getByTestId("traded-day")).findByText("$2.00")).toBeTruthy();
    expect(screen.getByTestId("traded-day").getAttribute("href")).toContain("account=8");
  });

  it("a user with their own account sees its row and its figures, without the owner's user column", async () => {
    const { calls } = setup({ role: "user", accounts: [control({ account_id: 8, label: "Alice demo", user_email: "alice@x.io", bot: botLink({ daily_pnl: 2.5 }) })] });
    const row = await screen.findByTestId("bot-row-8");
    expect(within(row).getByText("Alice demo")).toBeTruthy();
    expect(within(row).queryByText("alice@x.io")).toBeNull();
    expect(within(row).getByText("+$2.50")).toBeTruthy();
    await screen.findByRole("table", { name: "Running ladders" });
    expect(calls.some((c) => c.url === "/api/live?account_id=8")).toBe(true);
    expect(calls.some((c) => c.url === "/api/live")).toBe(false);
  });

  it("shows one bot row per account and switches the ladders to the account picked", async () => {
    const other = control({
      account_id: 8,
      label: "Second demo",
      user_email: "bob@x.io",
      bot: botLink({ state: "paused", daily_stop: "loss_stop", daily_pnl: -3.18, daily_loss_stop: 3, running: 0 }),
    });
    const dup = control({ account_id: 9, label: "Copy", duplicate_of: 7 });
    const off = control({ account_id: 10, label: "Off one", enabled: false });
    const { calls } = setup({ bot: botLink(), extra: [other, dup, off] });
    const bots = await screen.findByRole("table", { name: "Bots" });
    expect(within(bots).getAllByRole("row")).toHaveLength(5);
    const first = within(bots).getByTestId("bot-row-7");
    expect(within(first).getByText("running")).toBeTruthy();
    expect(within(first).getByText("owner@x.io")).toBeTruthy();
    const second = within(bots).getByTestId("bot-row-8");
    expect(within(second).getByText("paused")).toBeTruthy();
    expect(within(second).getByText("daily loss stop hit")).toBeTruthy();
    expect(within(second).getByText("-$3.18")).toBeTruthy();
    expect(within(within(bots).getByTestId("bot-row-9")).getByText("same session as account 7: not run")).toBeTruthy();
    expect(within(within(bots).getByTestId("bot-row-10")).getByText("switched off")).toBeTruthy();
    await waitFor(() => expect(calls.some((c) => c.url === "/api/live?account_id=7")).toBe(true));
    fireEvent.click(within(second).getByRole("button", { name: "Show" }));
    await waitFor(() => expect(calls.some((c) => c.url === "/api/live?account_id=8")).toBe(true));
    expect(screen.getByTestId("shown-account").textContent).toBe("Second demo");
    const panel = await screen.findByTestId("bot-link");
    expect(within(panel).getByTestId("daily").textContent).toBe("-$3.18 today (loss stop $3.00, target off)");
    expect(within(panel).getByText(/Daily loss stop hit: no new ladders until the next UTC day/)).toBeTruthy();
  });

  it("builds the per-account live URL", () => {
    expect(liveUrl(null)).toBe("/api/live");
    expect(liveUrl(8)).toBe("/api/live?account_id=8");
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

  it("says when no bot has reported for the account yet", async () => {
    setup();
    expect(await screen.findByText(/No report from a bot for this account yet/)).toBeTruthy();
    expect(screen.queryByTestId("bot-link")).toBeNull();
  });

  it("shows the bot link: connected, demo verified, heartbeat, applied vs newest settings", async () => {
    setup({ bot: botLink() });
    const panel = await screen.findByTestId("bot-link");
    for (const text of ["connected", "demo verified", "running", "settings from the dashboard", "same"]) {
      expect(within(panel).getByText(text)).toBeTruthy();
    }
    expect(within(panel).getByTestId("heartbeat").textContent).toBe("just now");
    expect(within(panel).getByTestId("applied-version").textContent).toBe("01234567 (money v3)");
    expect(within(panel).getByText("$9,876.50")).toBeTruthy();
    expect(within(panel).queryByText(/for more than 2 minutes/)).toBeNull();
    expect(within(panel).queryByText(/No report from the bot since/)).toBeNull();
  });

  it("warns when the bot runs older settings for more than 2 minutes, is silent, on its cache or halted", async () => {
    setup({
      bot: botLink({
        connected: false,
        demo_verified: false,
        state: "halted",
        source: "cache",
        halted: true,
        halt_reason: "balance event without isDemo 1",
        applied_version: "aaaaaaaa11111111",
        in_sync: false,
        version_warning: true,
        mismatch_since: new Date(Date.now() - 180_000).toISOString(),
        latest_money_version: 4,
        heartbeat_stale: true,
        received_at: new Date(Date.now() - 300_000).toISOString(),
        note: "HALT kept: clear request was not confirmed with 2FA",
      }),
    });
    const panel = await screen.findByTestId("bot-link");
    expect(within(panel).getByText("not connected")).toBeTruthy();
    expect(within(panel).getByText("demo not verified")).toBeTruthy();
    expect(within(panel).getByText("differs")).toBeTruthy();
    expect(within(panel).getByText(/dashboard unreachable: last good settings from its cache/)).toBeTruthy();
    expect(within(panel).getByText(/has run settings aaaaaaaa instead of the newest saved 01234567 for more than 2 minutes/)).toBeTruthy();
    expect(within(panel).getByText(/No report from the bot since/)).toBeTruthy();
    expect(within(panel).getByText("HALTED: balance event without isDemo 1")).toBeTruthy();
    expect(within(panel).getByText(/Bot says: HALT kept/)).toBeTruthy();
    expect(within(panel).getByTestId("heartbeat").textContent).toBe("5 min ago");
  });

  it("shortens versions", () => {
    expect(shortVersion("0123456789abcdef")).toBe("01234567");
    expect(shortVersion(null)).toBe("none");
  });
});

describe("ladder controls and expiry", () => {
  it("offers only what the bot can honour for each ladder", () => {
    const l = live(1000).running;
    expect(ladderActions(l[0])).toEqual(["stop_after_level"]);   // order in flight: no early close on Pocket Option
    expect(ladderActions(l[1])).toEqual(["cancel"]);             // holding
    expect(ladderActions(l[2])).toEqual(["cancel"]);             // scheduled
    const asked = { ladder_id: 1, version: 1, created_at: "", created_by: null, applied: false };
    expect(ladderActions({ ...l[0], control: { ...asked, action: "stop_after_level" } })).toEqual(["continue"]);
    expect(ladderActions({ ...l[2], control: { ...asked, action: "cancel" } })).toEqual([]);
    expect([expiryText(30), expiryText(60), expiryText(180), expiryText(3600)]).toEqual(["30 s", "1 min", "3 min", "1 h"]);
  });

  it("shows each ladder's expiry and sends a confirmed cancel for that ladder", async () => {
    const { posts } = setup();
    const row = await screen.findByTestId("ladder-3");
    expect(within(row).getByTestId("ladder-expiry-3").textContent).toBe("1 min expiry, from the signal");
    expect(within(row).getByTestId("ladder-instant-3").textContent).toBe("Instant");
    expect(screen.queryByTestId("ladder-instant-1")).toBeNull();
    const open = screen.getByTestId("ladder-1");
    expect(within(open).getByText(OPEN_ORDER_NOTE)).toBeTruthy();
    expect(within(open).queryByRole("button", { name: "Cancel ladder" })).toBeNull();
    fireEvent.click(within(row).getByRole("button", { name: "Cancel ladder" }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel ladder" }));
    await waitFor(() => expect(posts().length).toBe(1));
    expect(posts()[0]).toMatchObject({ url: "/api/live/accounts/7/ladders/3/control", body: { action: "cancel" } });
  });

  it("finish this level then stop on a ladder with an open order", async () => {
    const { posts } = setup();
    const row = await screen.findByTestId("ladder-1");
    fireEvent.click(within(row).getByRole("button", { name: "Finish this level, then stop" }));
    const dialog = await screen.findByRole("dialog");
    expect(dialog.textContent).toContain(OPEN_ORDER_NOTE);
    fireEvent.click(within(dialog).getByRole("button", { name: "Finish this level, then stop" }));
    await waitFor(() => expect(posts().length).toBe(1));
    expect(posts()[0]).toMatchObject({ url: "/api/live/accounts/7/ladders/1/control", body: { action: "stop_after_level" } });
  });
});
