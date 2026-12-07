import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { Me, PoAccount, PoAccountsMeta } from "@/lib/api";

import { AccountsClient } from "./AccountsClient";
import { StepUpProvider } from "./StepUpDialog";

const DEMO_URLS = [
  "wss://demo-api-eu.po.market/socket.io/?EIO=4&transport=websocket",
  "wss://try-demo-eu.po.market/socket.io/?EIO=4&transport=websocket",
];
const FRAME = '42["auth",{"session":"secret-sess-123","isDemo":1}]';

const meta = (guard = false): PoAccountsMeta => ({
  default_endpoints: { demo: DEMO_URLS, real: [], tournament: [] },
  allowed_domains: ["po.market", "pocketoption.com"],
  bot_session_guard: guard,
  test_timeout_s: 30,
  test_min_interval_s: 60,
});

const me = (role: "owner" | "user" = "user"): Me => ({
  id: 2,
  email: "alice@x.io",
  role,
  stage: "full",
  last_2fa_at: null,
  recovery_codes_left: 10,
});

function account(over: Partial<PoAccount> = {}): PoAccount {
  return {
    id: 1,
    user_id: 2,
    user_email: "alice@x.io",
    label: "Demo 1",
    kind: "demo",
    enabled: false,
    has_session: true,
    session_fingerprint: "ab12cd34",
    session_updated_at: new Date(Date.now() - 3 * 86400_000).toISOString(),
    endpoints: DEMO_URLS,
    created_at: "2026-12-01T10:00:00Z",
    last_test: null,
    ...over,
  };
}

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

type Handler = (method: string, url: string, body: unknown) => Response | undefined;

function setup({
  accounts = [account()],
  guard = false,
  role = "user" as "owner" | "user",
  handler = (() => undefined) as Handler,
} = {}) {
  const calls: { method: string; url: string; body: unknown }[] = [];
  const fetchMock = vi.fn(async (url: string, init: RequestInit) => {
    const method = init?.method ?? "GET";
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ method, url, body });
    const custom = handler(method, url, body);
    if (custom) return custom;
    if (url === "/api/auth/me") return json(200, me(role));
    if (url === "/api/po-accounts/meta") return json(200, meta(guard));
    if (url === "/api/po-accounts" && method === "GET") return json(200, accounts);
    if (url === "/api/admin/users")
      return json(200, [
        { id: 1, email: "owner@x.io", role: "owner", created_at: "", two_factor: true, disabled: false, active_sessions: 1 },
        { id: 2, email: "alice@x.io", role: "user", created_at: "", two_factor: true, disabled: false, active_sessions: 1 },
      ]);
    return json(200, account());
  });
  vi.stubGlobal("fetch", fetchMock);
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <StepUpProvider>
        <AccountsClient />
      </StepUpProvider>
    </QueryClientProvider>,
  );
  return { calls, writes: () => calls.filter((c) => c.method !== "GET") };
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("AccountsClient", () => {
  it("lists accounts with type, switch, fingerprint, age and last test, and never a session", async () => {
    setup({
      accounts: [
        account(),
        account({
          id: 2,
          label: "Live",
          kind: "real",
          enabled: true,
          last_test: { at: "2026-12-02T10:00:00Z", ok: false, balance: null, is_demo: false, error: "Pocket Option did not confirm a demo account" },
        }),
      ],
    });
    const demo = await screen.findByRole("listitem", { name: "Demo 1" });
    expect(within(demo).getByText("DEMO")).toBeTruthy();
    expect(within(demo).getByText("ab12cd34")).toBeTruthy();
    expect(within(demo).getByText(/set 3 days ago/)).toBeTruthy();
    expect(within(demo).getByRole("switch").getAttribute("aria-checked")).toBe("false");
    expect(within(demo).getByTestId("last-test-1").textContent).toBe("never");
    const live = screen.getByRole("listitem", { name: "Live" });
    expect(within(live).getByText("REAL")).toBeTruthy();
    expect(within(live).getByRole("switch").getAttribute("aria-checked")).toBe("true");
    expect(within(live).getByText(/Failed: Pocket Option did not confirm/)).toBeTruthy();
    expect((within(live).getByText("Test connection") as HTMLButtonElement).disabled).toBe(true);
    expect(document.body.textContent).not.toContain("secret-sess");
  });

  it("adds an account with a masked session field that is cleared after submit, even on error", async () => {
    const { writes } = setup({
      handler: (method, url) =>
        method === "POST" && url === "/api/po-accounts"
          ? json(400, { detail: "A DEMO account needs a demo session frame (isDemo 1).", code: "invalid_frame" })
          : undefined,
    });
    const session = (await screen.findByLabelText("Session frame")) as HTMLInputElement;
    expect(session.type).toBe("password");
    expect((screen.getByLabelText("Socket URLs (one per line)") as HTMLTextAreaElement).value).toBe(DEMO_URLS.join("\n"));
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "New demo" } });
    fireEvent.change(session, { target: { value: FRAME } });
    fireEvent.click(screen.getByText("Add account"));
    await screen.findByText("A DEMO account needs a demo session frame (isDemo 1).");
    expect(session.value).toBe("");
    expect(writes()).toEqual([
      { method: "POST", url: "/api/po-accounts", body: { label: "New demo", kind: "demo", session_frame: FRAME, endpoints: DEMO_URLS } },
    ]);
  });

  it("switching the form to REAL empties the URLs and shows the REAL warning", async () => {
    setup();
    fireEvent.click(await screen.findByRole("radio", { name: "REAL" }));
    expect((screen.getByLabelText("Socket URLs (one per line)") as HTMLTextAreaElement).value).toBe("");
    expect(screen.getByText(/REAL accounts trade real money/)).toBeTruthy();
  });

  it("warns before testing a DEMO account when the backend cannot see the bot's session", async () => {
    const { writes } = setup({
      handler: (method, url) =>
        method === "POST" && url.endsWith("/test")
          ? json(200, account({ last_test: { at: "2026-12-02T10:00:00Z", ok: true, balance: 9876.5, is_demo: true, error: null } }))
          : undefined,
    });
    fireEvent.click(await screen.findByText("Test connection"));
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText(/testing will disconnect the bot for a moment/)).toBeTruthy();
    expect(writes()).toEqual([]);
    fireEvent.click(within(dialog).getByText("Test now"));
    await waitFor(() => expect(writes()).toEqual([{ method: "POST", url: "/api/po-accounts/1/test", body: undefined }]));
  });

  it("tests straight away when the bot-session guard is on, and shows a refusal", async () => {
    const { writes } = setup({
      guard: true,
      handler: (method, url) =>
        method === "POST" && url.endsWith("/test")
          ? json(409, { detail: "This is the session the demo bot is using.", code: "bot_session" })
          : undefined,
    });
    fireEvent.click(await screen.findByText("Test connection"));
    await screen.findByText("This is the session the demo bot is using.");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(writes()).toHaveLength(1);
  });

  it("switching on a REAL account needs the typed name, then a 2FA code, then retries with the confirmation", async () => {
    let enableCalls = 0;
    const { writes } = setup({
      accounts: [account({ id: 5, label: "My Real", kind: "real", endpoints: [] })],
      handler: (method, url) => {
        if (url === "/api/po-accounts/5/enable") {
          enableCalls += 1;
          if (enableCalls === 1) return json(403, { detail: "Confirm", code: "step_up_required" });
          return json(200, account({ id: 5, label: "My Real", kind: "real", enabled: true }));
        }
        if (url === "/api/auth/step-up") return json(200, { last_2fa_at: "2026-12-02T10:00:00Z" });
        return undefined;
      },
    });
    fireEvent.click(await screen.findByRole("switch", { name: "My Real off" }));
    const dialog = screen.getByRole("dialog");
    const confirm = within(dialog).getByText("Switch on") as HTMLButtonElement;
    expect(confirm.disabled).toBe(true);
    fireEvent.change(within(dialog).getByLabelText('Type "My Real" to confirm'), { target: { value: "my real" } });
    expect(confirm.disabled).toBe(true);
    fireEvent.change(within(dialog).getByLabelText('Type "My Real" to confirm'), { target: { value: "My Real" } });
    fireEvent.click(confirm);
    fireEvent.change(await screen.findByLabelText("6-digit code"), { target: { value: "123456" } });
    fireEvent.click(screen.getByText("Confirm"));
    await waitFor(() => expect(enableCalls).toBe(2));
    expect(writes()).toEqual([
      { method: "POST", url: "/api/po-accounts/5/enable", body: { confirm: "My Real" } },
      { method: "POST", url: "/api/auth/step-up", body: { code: "123456" } },
      { method: "POST", url: "/api/po-accounts/5/enable", body: { confirm: "My Real" } },
    ]);
  });

  it("switching off needs no dialog", async () => {
    const { writes } = setup({ accounts: [account({ kind: "real", label: "R", enabled: true })] });
    fireEvent.click(await screen.findByRole("switch", { name: "R on" }));
    await waitFor(() => expect(writes()).toEqual([{ method: "POST", url: "/api/po-accounts/1/disable", body: undefined }]));
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("replaces a session and clears the field", async () => {
    const { writes } = setup();
    fireEvent.click(await screen.findByText("Replace session"));
    const form = screen.getByRole("form", { name: "Replace session of Demo 1" });
    const input = within(form).getByLabelText("Session frame") as HTMLInputElement;
    fireEvent.change(input, { target: { value: FRAME } });
    fireEvent.click(within(form).getByText("Save new session"));
    await waitFor(() =>
      expect(writes()).toEqual([{ method: "PUT", url: "/api/po-accounts/1/session", body: { session_frame: FRAME } }]),
    );
    expect(input.value).toBe("");
  });

  it("deletes after a confirmation", async () => {
    const { writes } = setup();
    fireEvent.click(await screen.findByText("Delete"));
    expect(writes()).toEqual([]);
    fireEvent.click(within(screen.getByRole("dialog")).getByText("Delete"));
    await waitFor(() => expect(writes()).toEqual([{ method: "DELETE", url: "/api/po-accounts/1", body: undefined }]));
  });

  it("owner sees accounts grouped by user and can add one for another user", async () => {
    const { writes } = setup({
      role: "owner",
      accounts: [account(), account({ id: 3, user_id: 7, user_email: "bob@x.io", label: "Bob demo" })],
    });
    expect(await screen.findByRole("region", { name: "alice@x.io" })).toBeTruthy();
    expect(within(screen.getByRole("region", { name: "bob@x.io" })).getByText("Bob demo")).toBeTruthy();
    const select = (await screen.findByLabelText("For user")) as HTMLSelectElement;
    fireEvent.change(select, { target: { value: "1" } });
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "For owner" } });
    fireEvent.change(screen.getByLabelText("Session frame"), { target: { value: FRAME } });
    fireEvent.click(screen.getByText("Add account"));
    await waitFor(() => expect(writes()).toHaveLength(1));
    expect(writes()[0].body).toMatchObject({ label: "For owner", user_id: 1 });
  });

  it("only the owner can pick TOURNAMENT", async () => {
    setup();
    await screen.findByRole("radio", { name: "REAL" });
    expect(screen.queryByRole("radio", { name: "TOURNAMENT" })).toBeNull();
  });

  it("owner adds a tournament account: no session field, typed name, then 2FA, then retries", async () => {
    let calls = 0;
    const { writes } = setup({
      role: "owner",
      handler: (method, url) => {
        if (method === "POST" && url === "/api/po-accounts") {
          calls += 1;
          if (calls === 1) return json(403, { detail: "Confirm", code: "step_up_required" });
          return json(201, account({ id: 9, label: "T100", kind: "tournament", has_session: false, endpoints: [] }));
        }
        if (url === "/api/auth/step-up") return json(200, { last_2fa_at: "2026-12-02T10:00:00Z" });
        return undefined;
      },
    });
    fireEvent.click(await screen.findByRole("radio", { name: "TOURNAMENT" }));
    expect(screen.queryByLabelText("Session frame")).toBeNull();
    expect(screen.queryByLabelText("For user")).toBeNull();
    expect(screen.getByText(/run as a DRY RUN/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "T100" } });
    fireEvent.change(screen.getByLabelText("Tournament"), { target: { value: "Daily Free" } });
    fireEvent.change(screen.getByLabelText("Max stake per order (T, at most 25)"), { target: { value: "5" } });
    fireEvent.click(screen.getByText("Add account"));
    const dialog = screen.getByRole("dialog");
    expect(writes()).toEqual([]);
    fireEvent.change(within(dialog).getByLabelText('Type "T100" to confirm'), { target: { value: "T100" } });
    fireEvent.click(within(dialog).getByText("Add"));
    fireEvent.change(await screen.findByLabelText("6-digit code"), { target: { value: "123456" } });
    fireEvent.click(screen.getByText("Confirm"));
    await waitFor(() => expect(calls).toBe(2));
    const body = {
      label: "T100",
      kind: "tournament",
      confirm: "T100",
      tournament: { name: "Daily Free", ref: null, start_balance: 100, max_stake: 5 },
    };
    expect(writes()[0]).toEqual({ method: "POST", url: "/api/po-accounts", body });
    expect(writes()[2]).toEqual({ method: "POST", url: "/api/po-accounts", body });
    expect(JSON.stringify(writes())).not.toContain("session_frame");
  });

  it("a tournament account shows its tournament in T, has no session buttons, and switching on asks for the name", async () => {
    setup({
      role: "owner",
      accounts: [
        account({
          id: 9,
          user_id: 1,
          user_email: "owner@x.io",
          label: "T100",
          kind: "tournament",
          has_session: false,
          session_fingerprint: null,
          endpoints: [],
          tournament: { name: "Daily Free", ref: "777", start_balance: 100, max_stake: 1 },
        }),
      ],
    });
    const card = await screen.findByRole("listitem", { name: "T100" });
    expect(within(card).getByText("TOURNAMENT")).toBeTruthy();
    expect(within(card).getByText("DRY RUN")).toBeTruthy();
    expect(within(card).getByText("T100.00")).toBeTruthy();
    expect(within(card).getByText("T1.00")).toBeTruthy();
    expect(within(card).queryByText("Replace session")).toBeNull();
    expect(within(card).queryByText("Test connection")).toBeNull();
    fireEvent.click(within(card).getByRole("switch", { name: "T100 off" }));
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText("Switch on a tournament account?")).toBeTruthy();
    expect((within(dialog).getByText("Switch on") as HTMLButtonElement).disabled).toBe(true);
  });
});
