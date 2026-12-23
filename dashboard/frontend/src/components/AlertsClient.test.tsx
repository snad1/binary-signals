import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, configure, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { PoAccount } from "@/lib/api";
import { parseThreshold, thresholdText, type AlertList, type AlertPrefs, type AlertRules, type AlertsMeta } from "@/lib/alerts";

import { AlertsClient } from "./AlertsClient";
import { StepUpProvider } from "./StepUpDialog";

// the page chains four queries before the rules render; give a loaded test machine more than the 1 s default
configure({ asyncUtilTimeout: 5000 });

const META: AlertsMeta = {
  rules: [
    { key: "halt", label: "HALT", help: "The bot wrote a HALT file.", default_on: true, threshold_label: null, unit: null, default: null, min: null, max: null, integer: true },
    { key: "deep_mg", label: "Deep Martingale", help: "A ladder reached this level.", default_on: true, threshold_label: "Level", unit: "MG", default: 5, min: 1, max: 10, integer: true },
    { key: "low_balance", label: "Low balance", help: "Balance under this.", default_on: false, threshold_label: "Below", unit: "$", default: 100, min: 0, max: 1000000, integer: false },
  ],
  telegram: { configured: true, bot_username: "bsdash_alerts_bot" },
  link_code_ttl_s: 600,
  test_min_interval_s: 60,
  max_per_hour: [1, 60],
  list_limit: 100,
};

function prefs(linked = false): AlertPrefs {
  return {
    telegram: { configured: true, bot_username: "bsdash_alerts_bot", linked, chat: linked ? "...4242" : null, linked_at: linked ? "2026-12-04T10:00:00Z" : null, via: linked ? "code" : null },
    quiet_start: null,
    quiet_end: null,
    tz: "UTC",
    max_per_hour: 20,
  };
}

const RULES: AlertRules = {
  account: { id: 1, label: "Demo 1", kind: "demo", enabled: true, user_email: "alice@x.io", is_mine: true },
  rules: [
    { rule: "halt", enabled: true, threshold: null, is_default: true },
    { rule: "deep_mg", enabled: true, threshold: 5, is_default: true },
    { rule: "low_balance", enabled: false, threshold: 100, is_default: true },
  ],
};

const LIST: AlertList = {
  unread: 1,
  items: [
    { id: 2, account_id: 1, rule: "deep_mg", kind: "fire", title: "Demo 1: ladder at MG5", body: "Ladder #7 has reached MG5.", link: null, telegram: "sent", created_at: "2026-12-04T10:00:00Z", read_at: null },
    { id: 1, account_id: 1, rule: "halt", kind: "resolve", title: "Demo 1: resolved, halt", body: "The HALT is gone.", link: null, telegram: "quiet", created_at: "2026-12-04T09:00:00Z", read_at: "2026-12-04T09:30:00Z" },
  ],
};

const ACCOUNT: PoAccount = {
  id: 1, user_id: 2, user_email: "alice@x.io", label: "Demo 1", kind: "demo", enabled: true, has_session: true,
  session_fingerprint: null, session_updated_at: null, endpoints: [], created_at: "2026-12-01T10:00:00Z", last_test: null,
};

// a full first page (the server's 100) of fires, then one older alert
const FULL: AlertList = {
  unread: 0,
  items: Array.from({ length: 100 }, (_, i) => ({ ...LIST.items[1], id: 200 - i, title: `Alert ${200 - i}` })),
};
const OLDER: AlertList = { unread: 0, items: [{ ...LIST.items[1], id: 50, title: "The oldest alert" }] };

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

function isDisabled(el: HTMLElement): boolean {
  return (el as HTMLInputElement | HTMLButtonElement).disabled;
}

function setup({ role = "user", linked = false, telegram = true, firstPage = LIST }: { role?: string; linked?: boolean; telegram?: boolean; firstPage?: AlertList } = {}) {
  const calls: { method: string; url: string; body: unknown }[] = [];
  let isLinked = linked;
  const meta = telegram ? META : { ...META, telegram: { configured: false, bot_username: null } };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit) => {
      const method = init?.method ?? "GET";
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      calls.push({ method, url, body });
      if (url === "/api/auth/me") return json(200, { id: 2, email: "alice@x.io", role, stage: "full", last_2fa_at: null, recovery_codes_left: 10 });
      if (url === "/api/alerts/meta") return json(200, meta);
      if (url === "/api/alerts/prefs" && method === "GET") {
        const p = prefs(isLinked);
        return json(200, telegram ? p : { ...p, telegram: { ...p.telegram, configured: false } });
      }
      if (url === "/api/alerts/prefs" && method === "PUT") return json(200, { ...prefs(isLinked), ...body });
      if (url === "/api/po-accounts") return json(200, [ACCOUNT]);
      if (url === "/api/alerts/rules?account_id=1") return json(200, RULES);
      if (url === "/api/alerts/rules/1") return json(200, { ...RULES, rules: body.rules.map((r: { rule: string }) => ({ ...r, is_default: false })) });
      if (url === "/api/alerts" && method === "GET") return json(200, firstPage);
      if (url.startsWith("/api/alerts?before=") && method === "GET") return json(200, OLDER);
      if (url === "/api/alerts/read") return json(200, { unread: 0 });
      if (url === "/api/alerts/telegram/code") {
        return json(200, { code: "ABCD2345", expires_at: "2026-12-04T10:10:00Z", link: "https://t.me/bsdash_alerts_bot?start=ABCD2345" });
      }
      if (url === "/api/alerts/telegram" && method === "DELETE") {
        isLinked = false;
        return json(200, prefs(false));
      }
      if (url === "/api/alerts/test") return json(429, { detail: "Wait 42 s before sending another test alert.", code: "test_too_soon" });
      if (url === "/api/admin/users") return json(200, [{ id: 2, email: "alice@x.io", role: "user", created_at: "", two_factor: true, disabled: false, active_sessions: 1 }]);
      if (url === "/api/alerts/users/2/telegram") return json(200, { ...prefs(true), telegram: { ...prefs(true).telegram, chat: "...6789", via: "owner" } });
      return json(404, { detail: "no", code: "not_found" });
    }),
  );
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <StepUpProvider>
        <AlertsClient />
      </StepUpProvider>
    </QueryClientProvider>,
  );
  return calls;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("AlertsClient", { timeout: 20_000 }, () => {
  it("shows the rules of the account, edits a threshold and saves every rule", async () => {
    const calls = setup();
    const list = await screen.findByRole("list", { name: "Alert rules" });
    const level = within(list).getByLabelText("Level (MG)") as HTMLInputElement;
    expect(level.value).toBe("5");
    expect(isDisabled(within(list).getByLabelText("Below ($)"))).toBe(true);
    const save = screen.getByRole("button", { name: "Save rules" });
    expect(isDisabled(save)).toBe(true);

    fireEvent.change(level, { target: { value: "12" } });
    expect(await screen.findByText("Between 1 and 10.")).toBeTruthy();
    expect(isDisabled(save)).toBe(true);
    fireEvent.change(level, { target: { value: "3" } });
    fireEvent.click(within(list).getByRole("switch", { name: "Low balance" }));
    fireEvent.click(save);
    await screen.findByText(/Rules saved/);
    const put = calls.find((c) => c.method === "PUT" && c.url === "/api/alerts/rules/1");
    expect(put?.body).toEqual({
      rules: [
        { rule: "halt", enabled: true, threshold: null },
        { rule: "deep_mg", enabled: true, threshold: 3 },
        { rule: "low_balance", enabled: true, threshold: 100 },
      ],
    });
  });

  it("lists alerts with read state and Telegram outcome, and marks all read", async () => {
    const calls = setup();
    const hist = await screen.findByRole("list", { name: "Alert history" });
    expect(within(hist).getByText("Demo 1: ladder at MG5")).toBeTruthy();
    expect(within(hist).getByText("sent to Telegram")).toBeTruthy();
    expect(within(hist).getByText("dashboard only (quiet hours)")).toBeTruthy();
    expect(within(hist).getAllByLabelText("unread")).toHaveLength(1);
    expect(screen.getByTestId("unread").textContent).toBe("1 unread");
    fireEvent.click(screen.getByRole("button", { name: "Mark all read" }));
    await waitFor(() => expect(calls.some((c) => c.url === "/api/alerts/read" && JSON.stringify(c.body) === '{"all":true}')).toBe(true));
  });

  it("loads older alerts page by page and hides the button on the last page", async () => {
    const calls = setup({ firstPage: FULL });
    const hist = await screen.findByRole("list", { name: "Alert history" });
    expect(within(hist).getAllByRole("listitem")).toHaveLength(100);
    fireEvent.click(screen.getByRole("button", { name: "Load older alerts" }));
    expect(await screen.findByText("The oldest alert")).toBeTruthy();
    expect(calls.some((c) => c.url === "/api/alerts?before=101")).toBe(true);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Load older alerts" })).toBeNull());
  });

  it("shows no older-alerts button when the first page is short", async () => {
    setup();
    await screen.findByRole("list", { name: "Alert history" });
    expect(screen.queryByRole("button", { name: "Load older alerts" })).toBeNull();
  });

  it("gets a one-time code with the bot's t.me link", async () => {
    setup();
    fireEvent.click(await screen.findByRole("button", { name: "Link Telegram" }));
    expect((await screen.findByTestId("link-code")).textContent).toBe("ABCD2345");
    const open = screen.getByRole("link", { name: /Open @bsdash_alerts_bot/ });
    expect(open.getAttribute("href")).toBe("https://t.me/bsdash_alerts_bot?start=ABCD2345");
    expect(open.getAttribute("rel")).toBe("noreferrer");
  });

  it("shows a linked chat with an unlink button", async () => {
    const calls = setup({ linked: true });
    expect(await screen.findByText("Linked")).toBeTruthy();
    expect(screen.getByText(/Chat \.\.\.4242/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Unlink" }));
    await screen.findByRole("button", { name: "Link Telegram" });
    expect(calls.some((c) => c.method === "DELETE" && c.url === "/api/alerts/telegram")).toBe(true);
  });

  it("says plainly when the bot is not set up, and shows the test alert's rate limit message", async () => {
    setup({ telegram: false });
    expect(await screen.findByText(/alerts bot is not set up/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Send test alert" }));
    expect(await screen.findByText("Wait 42 s before sending another test alert.")).toBeTruthy();
  });

  it("saves quiet hours and the hourly limit", async () => {
    const calls = setup();
    fireEvent.click(await screen.findByRole("switch", { name: "Quiet hours" }));
    fireEvent.change(screen.getByLabelText("Time zone"), { target: { value: "Europe/Berlin" } });
    fireEvent.change(screen.getByLabelText("Telegram messages per hour, at most"), { target: { value: "0" } });
    expect(isDisabled(screen.getByRole("button", { name: "Save delivery settings" }))).toBe(true);
    fireEvent.change(screen.getByLabelText("Telegram messages per hour, at most"), { target: { value: "10" } });
    fireEvent.click(screen.getByRole("button", { name: "Save delivery settings" }));
    await screen.findByText("Saved.");
    expect(calls.find((c) => c.method === "PUT" && c.url === "/api/alerts/prefs")?.body).toEqual({
      quiet_start: "22:00", quiet_end: "07:00", tz: "Europe/Berlin", max_per_hour: 10,
    });
  });

  it("lets only the owner set a chat id by hand", async () => {
    setup();
    await screen.findByRole("list", { name: "Alert rules" });
    expect(screen.queryByText("Owner: set a user's chat id")).toBeNull();
    cleanup();
    const calls = setup({ role: "owner" });
    fireEvent.change(await screen.findByLabelText("Chat id"), { target: { value: "12ab" } });
    expect(screen.getByText("Digits only.")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Chat id"), { target: { value: "123456789" } });
    fireEvent.click(screen.getByRole("button", { name: "Save chat id" }));
    expect(await screen.findByText("Saved: chat ...6789.")).toBeTruthy();
    expect(calls.find((c) => c.url === "/api/alerts/users/2/telegram")?.body).toEqual({ chat_id: 123456789 });
  });
});

describe("threshold helpers", () => {
  it("formats and validates thresholds", () => {
    const [halt, mg, bal] = META.rules;
    expect(thresholdText(mg, 5)).toBe("MG5");
    expect(thresholdText(bal, 100)).toBe("$100.00");
    expect(thresholdText(halt, null)).toBe("");
    expect(parseThreshold(mg, "2.5").error).toBe("Use a whole number.");
    expect(parseThreshold(mg, "").error).toBe("Enter a number.");
    expect(parseThreshold(bal, "99.5")).toEqual({ value: 99.5, error: null });
    expect(parseThreshold(halt, "")).toEqual({ value: null, error: null });
  });
});
