import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { Me, PoAccount, Summary } from "@/lib/api";

import { NO_ACCOUNTS, OverviewClient, summaryUrl } from "./OverviewClient";

const fe = { wins: 0, n: 0, rate: null, ci_low: null, ci_high: null, break_even: null, verdict: null };

function summary(accountId: number, end: number): Summary {
  return {
    range: { start: null, end: null },
    generated_at: 1800259200,
    data_as_of: 1800259200,
    halted: false,
    balance: { start: 100, end, pnl: end - 100, pnl_pct: (end - 100) / 100 },
    per_day: [],
    ladders: { total: 0, finished: 0, won: 0, full_loss: 0, stopped_early: 0, stopped_early_pnl: 0, pnl: 0, by_status: {} },
    wins_per_level: [],
    per_level: [],
    deepest: { level: null, count: 0 },
    biggest_stake: null,
    most_in_one_ladder: null,
    biggest_drop: 0,
    peak_at_risk: 0,
    first_entry: fe,
    signals: 0,
    channels: [],
    account_id: accountId,
  } as Summary;
}

function account(id: number, label: string, email: string): PoAccount {
  return {
    id,
    user_id: id,
    user_email: email,
    label,
    kind: "demo",
    enabled: true,
    has_session: true,
    session_fingerprint: "abcd1234",
    session_updated_at: null,
    endpoints: [],
    created_at: "2027-01-15T08:00:00Z",
    last_test: null,
  } as PoAccount;
}

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

function setup(role: "owner" | "user", accounts: PoAccount[]) {
  const urls: string[] = [];
  const me: Me = { id: 1, email: "alice@x.io", role, stage: "full", last_2fa_at: null, recovery_codes_left: 10 };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      urls.push(url);
      if (url === "/api/auth/me") return json(200, me);
      if (url === "/api/po-accounts") return json(200, accounts);
      if (url.startsWith("/api/summary")) {
        const id = Number(new URL(url, "http://x").searchParams.get("account_id") ?? 1);
        return json(200, summary(id, id === 8 ? 180 : 120));
      }
      return json(404, { detail: "no", code: "not_found" });
    }),
  );
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <OverviewClient />
    </QueryClientProvider>,
  );
  return urls;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("OverviewClient", () => {
  it("adds the account to the summary URL", () => {
    expect(summaryUrl("", null)).toBe("/api/summary");
    expect(summaryUrl("", 8)).toBe("/api/summary?account_id=8");
    expect(summaryUrl("?from=1&to=2", 8)).toBe("/api/summary?from=1&to=2&account_id=8");
  });

  it("a user sees their own account's figures and can switch between their accounts", async () => {
    const urls = setup("user", [account(7, "Alice one", "alice@x.io"), account(8, "Alice two", "alice@x.io")]);
    expect(await screen.findByText("$120.00")).toBeTruthy();
    expect(urls.some((u) => u.startsWith("/api/summary") && u.endsWith("account_id=7"))).toBe(true);
    const picker = screen.getByLabelText("Account") as HTMLSelectElement;
    expect([...picker.options].map((o) => o.textContent)).toEqual(["Alice one (DEMO)", "Alice two (DEMO)"]);
    fireEvent.change(picker, { target: { value: "8" } });
    expect(await screen.findByText("$180.00")).toBeTruthy();
    expect(urls.filter((u) => u.startsWith("/api/summary")).every((u) => /account_id=(7|8)$/.test(u))).toBe(true);
  });

  it("a user without accounts sees a note and no figures are asked for", async () => {
    const urls = setup("user", []);
    expect(await screen.findByText(NO_ACCOUNTS)).toBeTruthy();
    await waitFor(() => expect(urls).toContain("/api/po-accounts"));
    expect(urls.some((u) => u.startsWith("/api/summary"))).toBe(false);
  });

  it("the owner sees every account with its user, and the legacy figures when there is none", async () => {
    setup("owner", [account(7, "Snad demo", "owner@x.io"), account(8, "Alice two", "alice@x.io")]);
    const picker = (await screen.findByLabelText("Account")) as HTMLSelectElement;
    expect([...picker.options].map((o) => o.textContent)).toEqual(["Snad demo (DEMO, owner@x.io)", "Alice two (DEMO, alice@x.io)"]);
    cleanup();
    const urls = setup("owner", []);
    expect(await screen.findByText("$120.00")).toBeTruthy();
    expect(urls.filter((u) => u.startsWith("/api/summary")).every((u) => !u.includes("account_id"))).toBe(true);
  });
});
