import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { MoneyCheck, MoneyMeta, MoneySettings, MoneyValues, PoAccount, PoKind } from "@/lib/api";

import { MoneyClient, showValue } from "./MoneyClient";
import { StepUpProvider } from "./StepUpDialog";

const DEFAULTS: MoneyValues = {
  base_stake: 1,
  expiry_s: 300,
  expiry_mode: "signal",
  max_level: 7,
  min_payout_pct: 60,
  min_entry_payout_pct: 70,
  hold_below_pct: 70,
  hold_max_h: 24,
  max_ladder_cost: null,
  exposure_cap: null,
  daily_loss_stop: null,
  daily_profit_target: null,
};
const LABELS = {
  base_stake: "Base stake",
  expiry_s: "Expiry",
  expiry_mode: "Expiry source",
  max_level: "Martingale levels",
  min_payout_pct: "Hard payout floor",
  min_entry_payout_pct: "Minimum payout to start",
  hold_below_pct: "Hold below payout",
  hold_max_h: "Hold time limit",
  max_ladder_cost: "Ladder cost cap",
  exposure_cap: "Open exposure cap",
  daily_loss_stop: "Daily loss stop",
  daily_profit_target: "Daily profit target",
};
const META: MoneyMeta = {
  defaults: DEFAULTS,
  labels: LABELS,
  expiries: [60, 120, 180, 300, 600, 900, 1800, 3600],
  max_levels: 10,
  min_stake: 1,
  max_hold_h: 168,
  caps: ["max_ladder_cost", "exposure_cap", "daily_loss_stop", "daily_profit_target"],
  cost_table_payouts: [70, 80, 85, 90, 92],
  slider: [50, 95],
  off_value: 100000,
};

function poAccount(id: number, label: string, kind: PoKind): PoAccount {
  return {
    id,
    user_id: 2,
    user_email: "alice@x.io",
    label,
    kind,
    enabled: false,
    has_session: true,
    session_fingerprint: "ab12cd34",
    session_updated_at: null,
    endpoints: [],
    created_at: "2026-12-01T10:00:00Z",
    last_test: null,
  };
}

function settings(id: number, label: string, kind: PoKind): MoneySettings {
  return {
    account: { id, label, kind, enabled: false, user_id: 2, user_email: "alice@x.io", balance: 900, balance_at: null },
    version: 0,
    values: DEFAULTS,
    is_default: true,
    saved_at: null,
    saved_by: null,
    source: null,
  };
}

const RISKY = new Set(["base_stake", "max_level"]);

/** Stand-in for the backend preview: stake k is base x (k+1), so a test can tell which values were sent. */
function fakeCheck(values: MoneyValues, payout: number, kind: PoKind): MoneyCheck {
  if (values.hold_below_pct < values.min_payout_pct) {
    return { errors: { hold_below_pct: "Cannot be under the hard payout floor (60 %)." }, preview: null, diff: [], risk_raising: [], needs_step_up: false, needs_confirm: false };
  }
  const rows = Array.from({ length: values.max_level + 1 }, (_, k) => ({ level: k, stake: values.base_stake * (k + 1), cumulative: 0, net_win: 0.85 }));
  const diff = (Object.keys(DEFAULTS) as (keyof MoneyValues)[])
    .filter((k) => DEFAULTS[k] !== values[k])
    .map((k) => ({ key: k, label: LABELS[k], old: DEFAULTS[k], new: values[k], raises_risk: RISKY.has(k) }));
  const risky = diff.filter((d) => d.raises_risk).map((d) => d.key);
  return {
    errors: {},
    preview: {
      payout_pct: payout,
      refused: null,
      rows,
      full_loss_cost: rows.reduce((s, r) => s + r.stake, 0),
      break_even_order: 0.5405,
      break_even_ladder: 0.5405,
      blocks: [],
      balance: 900,
      balance_runs_out_at: null,
      costs: [70, 80, 85, 90, 92].map((p) => ({ payout_pct: p, cost: 100, over_cap: false, below_entry: p < 70 })),
    },
    diff,
    risk_raising: risky,
    needs_step_up: kind === "real" && diff.length > 0,
    needs_confirm: kind === "real" && risky.length > 0,
  };
}

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

function setup(kind: PoKind = "demo") {
  const label = kind === "real" ? "Live money" : "Demo 1";
  const calls: { method: string; url: string; body: unknown }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit) => {
      const method = init?.method ?? "GET";
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      calls.push({ method, url, body });
      if (url === "/api/po-accounts") return json(200, [poAccount(1, label, kind)]);
      if (url === "/api/money/meta") return json(200, META);
      if (url === "/api/money/1" && method === "GET") return json(200, settings(1, label, kind));
      if (url === "/api/money/1/history") return json(200, []);
      if (url === "/api/money/1/preview") return json(200, fakeCheck(body.values, body.payout_pct, kind));
      if (url === "/api/money/1" && method === "PUT") return json(200, { ...settings(1, label, kind), version: 1, values: body.values, is_default: false });
      return json(404, { detail: "no", code: "not_found" });
    }),
  );
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <StepUpProvider>
        <MoneyClient />
      </StepUpProvider>
    </QueryClientProvider>,
  );
  return {
    calls,
    previews: () => calls.filter((c) => c.url === "/api/money/1/preview"),
    puts: () => calls.filter((c) => c.method === "PUT"),
  };
}

function stakes(): string[] {
  const table = screen.getByRole("table", { name: "Stakes per level" });
  return within(table)
    .getAllByRole("row")
    .slice(1)
    .map((r) => within(r).getAllByRole("cell")[1].textContent ?? "");
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("MoneyClient", () => {
  it("shows the saved values, the defaults note and a preview from the server", async () => {
    const { previews } = setup();
    expect(((await screen.findByLabelText("Base stake ($)")) as HTMLInputElement).value).toBe("1");
    expect((screen.getByLabelText("Expiry when a signal has none") as HTMLSelectElement).value).toBe("300");
    expect((screen.getByLabelText("Expiry source") as HTMLSelectElement).value).toBe("signal");
    expect((screen.getByLabelText("Minimum payout to start (%)") as HTMLInputElement).value).toBe("70");
    expect(screen.getByText(/Defaults \(today's demo bot settings\)/)).toBeTruthy();
    await waitFor(() => expect(stakes()).toHaveLength(8));
    expect(stakes()[0]).toBe("$1.00");
    expect(previews()[0].body).toEqual({ values: DEFAULTS, payout_pct: 85 });
    expect(screen.getByRole("img", { name: "Stake per level" })).toBeTruthy();
    expect(screen.getByText("No changes.")).toBeTruthy();
    expect((screen.getByText("Review and save") as HTMLButtonElement).disabled).toBe(true);
  });

  it("updates the preview when the form or the payout slider changes", async () => {
    const { previews } = setup();
    await waitFor(() => expect(stakes()).toHaveLength(8));
    fireEvent.change(screen.getByLabelText("Base stake ($)"), { target: { value: "2" } });
    fireEvent.change(screen.getByLabelText("Martingale levels"), { target: { value: "3" } });
    await waitFor(() => expect(stakes()).toEqual(["$2.00", "$4.00", "$6.00", "$8.00"]));
    expect(previews().at(-1)?.body).toMatchObject({ values: { base_stake: 2, max_level: 3 }, payout_pct: 85 });
    fireEvent.change(screen.getByLabelText(/^Payout:/), { target: { value: "92" } });
    await waitFor(() => expect(previews().at(-1)?.body).toMatchObject({ payout_pct: 92 }));
  });

  it("shows field errors from the form and the server, and blocks saving", async () => {
    const { previews } = setup();
    await waitFor(() => expect(stakes()).toHaveLength(8));
    const n = previews().length;
    fireEvent.change(screen.getByLabelText("Base stake ($)"), { target: { value: "" } });
    expect(await screen.findByText("Enter a number.")).toBeTruthy();
    expect(screen.getByText("Fix the form to see the stakes.")).toBeTruthy();
    await new Promise((r) => setTimeout(r, 400));
    expect(previews()).toHaveLength(n);
    fireEvent.change(screen.getByLabelText("Base stake ($)"), { target: { value: "1" } });
    fireEvent.change(screen.getByLabelText("Hold below payout (%)"), { target: { value: "50" } });
    expect(await screen.findByText("Cannot be under the hard payout floor (60 %).")).toBeTruthy();
    expect((screen.getByText("Review and save") as HTMLButtonElement).disabled).toBe(true);
  });

  it("switches a cap on with a starting value", async () => {
    const { previews } = setup();
    await waitFor(() => expect(stakes()).toHaveLength(8));
    fireEvent.click(screen.getByRole("switch", { name: "Ladder cost cap off" }));
    expect(((await screen.findByLabelText("Ladder cost cap ($)")) as HTMLInputElement).value).toBe("500");
    await waitFor(() => expect(previews().at(-1)?.body).toMatchObject({ values: { max_ladder_cost: 500 } }));
  });

  it("DEMO: shows the diff before saving and saves without a typed confirmation", async () => {
    const { puts } = setup();
    await waitFor(() => expect(stakes()).toHaveLength(8));
    fireEvent.change(screen.getByLabelText("Expiry when a signal has none"), { target: { value: "600" } });
    await waitFor(() => expect((screen.getByText("Review and save") as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByText("Review and save"));
    const dialog = screen.getByRole("dialog");
    const row = within(within(dialog).getByRole("table", { name: "Changes" })).getByText("Expiry").closest("tr") as HTMLElement;
    expect(within(row).getByText("5 min")).toBeTruthy();
    expect(within(row).getByText("10 min")).toBeTruthy();
    expect(within(dialog).queryByLabelText(/Type/)).toBeNull();
    fireEvent.click(within(dialog).getByText("Save"));
    await screen.findByText(/Saved as version 1/);
    expect(puts()).toEqual([{ method: "PUT", url: "/api/money/1", body: { values: { ...DEFAULTS, expiry_s: 600 }, expected_version: 0 } }]);
  });

  it("the override fixes one expiry for every ladder and is sent as expiry_mode fixed", async () => {
    const { puts } = setup();
    await waitFor(() => expect(stakes()).toHaveLength(8));
    fireEvent.change(screen.getByLabelText("Expiry source"), { target: { value: "fixed" } });
    expect(screen.getByLabelText("Expiry")).toBeTruthy();
    expect(screen.getByText("Every ladder uses the expiry below and enters on its marks.")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Expiry"), { target: { value: "60" } });
    await waitFor(() => expect((screen.getByText("Review and save") as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByText("Review and save"));
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText("Always the expiry below")).toBeTruthy();
    fireEvent.click(within(dialog).getByText("Save"));
    await screen.findByText(/Saved as version 1/);
    expect(puts()[0].body).toEqual({ values: { ...DEFAULTS, expiry_mode: "fixed", expiry_s: 60 }, expected_version: 0 });
  });

  it("REAL: a risk-raising change needs the account name typed before it is sent", async () => {
    const { puts } = setup("real");
    await waitFor(() => expect(stakes()).toHaveLength(8));
    expect(screen.getByText("REAL account: saving asks for a 2FA code.")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Martingale levels"), { target: { value: "8" } });
    await waitFor(() => expect((screen.getByText("Review and save") as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByText("Review and save"));
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText("more risk")).toBeTruthy();
    expect(within(dialog).getByText("This change raises the risk on real money.")).toBeTruthy();
    const save = within(dialog).getByText("Save") as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    fireEvent.change(within(dialog).getByLabelText('Type "Live money" to confirm'), { target: { value: "Live money" } });
    expect(save.disabled).toBe(false);
    fireEvent.click(save);
    await screen.findByText(/Saved as version 1/);
    expect(puts()[0].body).toEqual({ values: { ...DEFAULTS, max_level: 8 }, expected_version: 0, confirm: "Live money" });
  });

  it("formats values for the diff", () => {
    expect(showValue("max_ladder_cost", null)).toBe("Off");
    expect(showValue("min_entry_payout_pct", 70)).toBe("70 %");
    expect(showValue("expiry_s", 900)).toBe("15 min");
    expect(showValue("hold_max_h", 24)).toBe("24 h");
    expect(showValue("base_stake", 2.5)).toBe("$2.50");
    expect(showValue("max_level", 0)).toBe("0 (no Martingale)");
  });
});
