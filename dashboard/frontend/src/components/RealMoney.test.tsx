import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { PoAccount, RealInfo } from "@/lib/api";

import { RealMoneyPanel, RealOptInPanel } from "./RealMoney";

function account(enabled = false): PoAccount {
  return {
    id: 5,
    user_id: 1,
    user_email: "owner@x.io",
    label: "Live money",
    kind: "real",
    enabled: true,
    has_session: true,
    session_fingerprint: "ab12cd34",
    session_updated_at: null,
    endpoints: [],
    created_at: "2026-12-01T10:00:00Z",
    last_test: null,
    real: { enabled, opt_in_id: enabled ? 1 : 0, off_reason: null },
  };
}

function wrap(node: React.ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}>{node}</QueryClientProvider>);
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("RealOptInPanel", () => {
  it("sends the opt-in with the typed name, behind a confirmation that adds no limit", async () => {
    const calls: { url: string; body: unknown }[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init: RequestInit) => {
        calls.push({ url, body: init?.body ? JSON.parse(String(init.body)) : undefined });
        return new Response(JSON.stringify(account(true)), { status: 200, headers: { "content-type": "application/json" } });
      }),
    );
    wrap(<RealOptInPanel acc={account()} isOwner />);
    expect(screen.getByText(/No limit is added/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Switch real trading on" }));
    const confirm = screen.getAllByRole("button", { name: "Switch real trading on" }).at(-1)!;
    expect((confirm as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Live money" } });
    fireEvent.click(confirm);
    await waitFor(() => expect(calls.length).toBe(1));
    expect(calls[0]).toEqual({ url: "/api/po-accounts/5/real/on", body: { confirm: "Live money" } });
  });

  it("offers no switch to a user who is not the owner", () => {
    wrap(<RealOptInPanel acc={account(true)} isOwner={false} />);
    expect(screen.queryByRole("button", { name: "Switch real trading off" })).toBeNull();
    expect(screen.getByText("Only the owner can switch real trading on or off.")).toBeTruthy();
  });
});

describe("RealMoneyPanel", () => {
  it("shows the REAL badge, the opt-in, today's real P&L and why the bot is not trading", () => {
    const real: RealInfo = { opted_in: true, opt_in_id: 2, verified: false, today_pnl: -3.18, refusal: "real account not verified" };
    wrap(<RealMoneyPanel real={real} label="Live money" />);
    expect(screen.getByText("REAL")).toBeTruthy();
    expect(screen.getByText("real trading ON (opt-in #2)")).toBeTruthy();
    expect(screen.getByText("real account not verified")).toBeTruthy();
    expect(screen.getByText("Bot: real account not verified")).toBeTruthy();
    expect(screen.getByText(/3\.18/)).toBeTruthy();
  });
});
