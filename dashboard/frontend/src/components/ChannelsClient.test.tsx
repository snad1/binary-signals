import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { Channel, ChannelSamples, Me, ParsedSample, TradingAccount } from "@/lib/api";

import { ChannelsClient, clockText, splitSamples } from "./ChannelsClient";
import { StepUpProvider } from "./StepUpDialog";

const me = (role: "owner" | "user" = "user"): Me => ({
  id: 2,
  email: "alice@x.io",
  role,
  stage: "full",
  last_2fa_at: null,
  recovery_codes_left: 10,
});

function channel(over: Partial<Channel> = {}): Channel {
  return {
    id: 1,
    peer: "-1001940077808",
    chat_id: "1940077808",
    label: "Magic Trader",
    tz: "UTC-3",
    format: "custom",
    templates: ["^(?P<asset>X);(?P<time>T);(?P<direction>CALL|PUT)"],
    expiry_s: 300,
    max_mg: 2,
    unmarked_otc: "weekend",
    incoming_only: false,
    status: "recording",
    is_bot_chat: false,
    tradeable: true,
    nudge: null,
    samples: 0,
    created_at: "2026-12-02T10:00:00Z",
    ready_at: "2026-12-02T10:00:00Z",
    archived_at: null,
    ...over,
  };
}

const LORENZO = channel({ id: 2, peer: "-1002074799242", chat_id: "2074799242", label: "Lorenzo Free", tz: "UTC+0", format: "generic", templates: [], status: "onboarding", tradeable: false, ready_at: null, samples: 3 });
const POCKET = channel({ id: 3, peer: "1385109737", chat_id: "1385109737", label: "PocketSignals", tz: "UTC+0", format: "po_signal_bot", templates: [], is_bot_chat: true, nudge: { enabled: true, command: "/start", quiet_min: 60, min_gap_min: 60 } });

const SIGNAL: ParsedSample = {
  ok: true,
  kind: "signal",
  note: "",
  signals: [
    {
      asset: "USDJPY",
      asset_raw: "USD/JPY",
      otc: false,
      direction: "CALL",
      expiry_s: 300,
      entry: { utc: "2026-11-28T06:05:00+00:00", channel: "2026-11-28T06:05:00+00:00" },
      tz_used: "UTC+0(default)",
      martingale: [{ utc: "2026-11-28T06:10:00+00:00", channel: "2026-11-28T06:10:00+00:00" }],
      flags: ["tz_defaulted"],
    },
  ],
  result: null,
  why: null,
};
const RESULT: ParsedSample = { ok: false, kind: "result", note: "", signals: [], result: { claim: "WIN", step: 1, asset: null }, why: "A result post, not a signal." };

function samples(over: Partial<ChannelSamples> = {}): ChannelSamples {
  return {
    channel_id: 2,
    samples: [
      { id: 11, text: "USD/JPY CALL 06:05", posted_at: "2026-11-28T06:00:00Z", parsed: SIGNAL },
      { id: 12, text: "WIN MG1", posted_at: "2026-11-28T06:20:00Z", parsed: RESULT },
    ],
    parsed_ok: 1,
    needed: 3,
    can_mark_ready: false,
    blockers: ["2 more sample(s) must parse as signals (1 of 3)."],
    ...over,
  };
}

const ACCOUNTS: TradingAccount[] = [{ id: 7, label: "Alice demo", kind: "demo", enabled: true, user_id: 2, user_email: "alice@x.io", channel_ids: [3] }];

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

type Handler = (method: string, url: string, body: unknown) => Response | undefined;

function setup({
  role = "user" as "owner" | "user",
  channels = [channel(), LORENZO, POCKET],
  accounts = ACCOUNTS,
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
    if (url === "/api/channels/meta")
      return json(200, { formats: ["generic", "po_signal_bot", "custom"], statuses: ["recording", "onboarding", "archived"], min_ready_samples: 3, max_sample_len: 4000, max_samples_per_request: 20 });
    if (url === "/api/channels/trading") return json(200, { accounts });
    if (url === "/api/channels" && method === "GET") return json(200, channels);
    if (url.endsWith("/samples") && method === "GET") return json(200, samples());
    return json(200, channel());
  });
  vi.stubGlobal("fetch", fetchMock);
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <StepUpProvider>
        <ChannelsClient />
      </StepUpProvider>
    </QueryClientProvider>,
  );
  return { calls, writes: () => calls.filter((c) => c.method !== "GET") };
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("splitSamples and clockText", () => {
  it("splits pasted posts on --- lines and keeps multi-line posts whole", () => {
    expect(splitSamples("GBP/CAD; 01:30; PUT\n\nTIME TO 01:35\n---\nDIRECT WIN\n  ----  \n\n")).toEqual(["GBP/CAD; 01:30; PUT\n\nTIME TO 01:35", "DIRECT WIN"]);
    expect(splitSamples("   ")).toEqual([]);
  });
  it("shows times in UTC or with the channel offset", () => {
    expect(clockText("2026-11-28T04:30:00+00:00")).toBe("04:30 UTC");
    expect(clockText("2026-11-28T01:30:00-03:00")).toBe("01:30 (-03:00)");
  });
});

describe("ChannelsClient", () => {
  it("lists channels with status, timezone and format, and lets a user switch trading only on ready channels", async () => {
    const { writes } = setup();
    const magic = await screen.findByRole("row", { name: "Magic Trader" });
    expect(within(magic).getByText("Recording")).toBeTruthy();
    expect(within(magic).getByText("UTC-3")).toBeTruthy();
    expect(within(magic).getByText("Custom template")).toBeTruthy();
    const lor = screen.getByRole("row", { name: "Lorenzo Free" });
    expect(within(lor).getByText("Onboarding")).toBeTruthy();
    const lorSwitch = within(lor).getByRole("switch", { name: "Trade Lorenzo Free on Alice demo" }) as HTMLButtonElement;
    expect(lorSwitch.disabled).toBe(true);
    const pocket = within(screen.getByRole("row", { name: "PocketSignals" })).getByRole("switch", { name: "Trade PocketSignals on Alice demo" });
    expect(pocket.getAttribute("aria-checked")).toBe("true");
    expect(screen.getByText("Nudge /start after 60 min quiet")).toBeTruthy();
    expect(screen.queryByText("Add a channel")).toBeNull();
    expect(screen.queryByText("Archive")).toBeNull();
    expect(screen.queryByText("Export")).toBeNull();
    fireEvent.click(within(magic).getByRole("switch", { name: "Trade Magic Trader on Alice demo" }));
    await waitFor(() => expect(writes()).toEqual([{ method: "PUT", url: "/api/channels/1/accounts/7", body: { enabled: true } }]));
    fireEvent.click(pocket);
    await waitFor(() => expect(writes()[1]).toEqual({ method: "PUT", url: "/api/channels/3/accounts/7", body: { enabled: false } }));
  });

  it("shows a refusal from the backend", async () => {
    setup({ handler: (m, url) => (m === "PUT" && url.includes("/accounts/") ? json(409, { detail: "Archived channels are never traded.", code: "not_tradeable" }) : undefined) });
    fireEvent.click(await screen.findByRole("switch", { name: "Trade Magic Trader on Alice demo" }));
    expect(await screen.findByText("Archived channels are never traded.")).toBeTruthy();
  });

  it("owner switches Reverse on a traded demo channel with a 2FA code; a user only sees it", async () => {
    let calls = 0;
    const { writes } = setup({
      role: "owner",
      handler: (m, url) => {
        if (url === "/api/channels/3/accounts/7/reverse") {
          calls += 1;
          return calls === 1 ? json(403, { detail: "Confirm", code: "step_up_required" }) : json(200, { ...ACCOUNTS[0], reversed_channel_ids: [3] });
        }
        if (url === "/api/auth/step-up") return json(200, { last_2fa_at: "2026-12-02T10:00:00Z" });
        return undefined;
      },
    });
    const pocket = await screen.findByRole("row", { name: "PocketSignals" });
    // only on a channel the account trades
    expect(within(screen.getByRole("row", { name: "Magic Trader" })).queryByRole("switch", { name: /Reverse/ })).toBeNull();
    const rev = within(pocket).getByRole("switch", { name: "Reverse PocketSignals on Alice demo" });
    expect(rev.getAttribute("aria-checked")).toBe("false");
    fireEvent.click(rev);
    fireEvent.change(await screen.findByLabelText("6-digit code"), { target: { value: "123456" } });
    fireEvent.click(screen.getByText("Confirm"));
    await waitFor(() => expect(calls).toBe(2));
    expect(writes()).toEqual([
      { method: "PUT", url: "/api/channels/3/accounts/7/reverse", body: { enabled: true } },
      { method: "POST", url: "/api/auth/step-up", body: { code: "123456" } },
      { method: "PUT", url: "/api/channels/3/accounts/7/reverse", body: { enabled: true } },
    ]);
    cleanup();
    vi.unstubAllGlobals();
    setup({ accounts: [{ ...ACCOUNTS[0], reversed_channel_ids: [3] }] });
    const row = await screen.findByRole("row", { name: "PocketSignals" });
    expect(within(row).queryByRole("switch", { name: /Reverse/ })).toBeNull();
    expect(within(row).getByText("Reversed")).toBeTruthy();
  });

  it("owner switches Instant entry next to Reverse with a 2FA code; a user only sees it", async () => {
    let calls = 0;
    const { writes } = setup({
      role: "owner",
      handler: (m, url) => {
        if (url === "/api/channels/3/accounts/7/instant") {
          calls += 1;
          return calls === 1 ? json(403, { detail: "Confirm", code: "step_up_required" }) : json(200, { ...ACCOUNTS[0], instant_channel_ids: [3] });
        }
        if (url === "/api/auth/step-up") return json(200, { last_2fa_at: "2026-12-02T10:00:00Z" });
        return undefined;
      },
    });
    const pocket = await screen.findByRole("row", { name: "PocketSignals" });
    expect(within(screen.getByRole("row", { name: "Magic Trader" })).queryByRole("switch", { name: /Instant entry/ })).toBeNull();
    const inst = within(pocket).getByRole("switch", { name: "Instant entry PocketSignals on Alice demo" });
    expect(inst.getAttribute("aria-checked")).toBe("false");
    fireEvent.click(inst);
    fireEvent.change(await screen.findByLabelText("6-digit code"), { target: { value: "123456" } });
    fireEvent.click(screen.getByText("Confirm"));
    await waitFor(() => expect(calls).toBe(2));
    expect(writes()).toEqual([
      { method: "PUT", url: "/api/channels/3/accounts/7/instant", body: { enabled: true } },
      { method: "POST", url: "/api/auth/step-up", body: { code: "123456" } },
      { method: "PUT", url: "/api/channels/3/accounts/7/instant", body: { enabled: true } },
    ]);
    cleanup();
    vi.unstubAllGlobals();
    setup({ accounts: [{ ...ACCOUNTS[0], instant_channel_ids: [3] }] });
    const row = await screen.findByRole("row", { name: "PocketSignals" });
    expect(within(row).queryByRole("switch", { name: /Instant entry/ })).toBeNull();
    expect(within(row).getByText("Instant entry")).toBeTruthy();
  });

  it("Reverse switch on a real account (the API allows it once real trading is on), none on a tournament", async () => {
    setup({ role: "owner", accounts: [{ ...ACCOUNTS[0], kind: "real" }, { ...ACCOUNTS[0], id: 8, label: "Cup", kind: "tournament" }] });
    const pocket = await screen.findByRole("row", { name: "PocketSignals" });
    expect(within(pocket).getByRole("switch", { name: "Reverse PocketSignals on Alice demo" })).toBeTruthy();
    expect(within(pocket).queryByRole("switch", { name: "Reverse PocketSignals on Cup" })).toBeNull();
  });

  it("owner adds a channel by link with timezone, format and template", async () => {
    const { writes } = setup({ role: "owner", handler: (m, url) => (m === "POST" && url === "/api/channels" ? json(201, channel({ id: 9, label: "New", status: "onboarding" })) : undefined) });
    const form = await screen.findByRole("form", { name: "Add channel" });
    fireEvent.change(within(form).getByLabelText("Telegram link or id"), { target: { value: "t.me/c/1940077808" } });
    fireEvent.change(within(form).getByLabelText("Name"), { target: { value: "New" } });
    fireEvent.change(within(form).getByLabelText("Timezone"), { target: { value: "UTC-3" } });
    fireEvent.click(within(form).getByRole("radio", { name: "Custom template" }));
    fireEvent.change(within(form).getByLabelText("Templates (one regex per line)"), { target: { value: "^(?P<asset>X)(?P<time>T)(?P<direction>D)\n\n" } });
    fireEvent.change(within(form).getByLabelText("Martingale levels"), { target: { value: "2" } });
    fireEvent.click(within(form).getByText("Add channel"));
    await screen.findByText(/Added "New" as onboarding/);
    expect(writes()).toEqual([
      {
        method: "POST",
        url: "/api/channels",
        body: { link: "t.me/c/1940077808", label: "New", tz: "UTC-3", format: "custom", templates: ["^(?P<asset>X)(?P<time>T)(?P<direction>D)"], expiry_s: 300, max_mg: 2, unmarked_otc: "never" },
      },
    ]);
  });

  it("onboarding: previews pasted samples without saving, then saves them", async () => {
    const preview: ChannelSamples = samples({ samples: [{ id: null, text: "USD/JPY CALL 06:05", posted_at: "2026-11-28T06:00:00Z", parsed: SIGNAL }], parsed_ok: 1, blockers: ["Preview only"] });
    const { writes } = setup({ role: "owner", handler: (m, url) => (m === "POST" && url.endsWith("/preview") ? json(200, preview) : undefined) });
    fireEvent.click(within(await screen.findByRole("row", { name: "Lorenzo Free" })).getByText("Onboard"));
    const drawer = screen.getByRole("dialog", { name: "Onboarding Lorenzo Free" });
    expect(await within(drawer).findByTestId("ready-count")).toBeTruthy();
    expect(within(drawer).getByTestId("ready-count").textContent).toBe("1 of 3 needed samples parse as signals.");
    expect(within(drawer).getByText(/Not a signal: A result post/)).toBeTruthy();
    expect(within(drawer).getByText(/2 more sample/)).toBeTruthy();
    expect((within(drawer).getByText("Mark ready") as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(within(drawer).getByLabelText(/^Samples/), { target: { value: "USD/JPY CALL 06:05\n---\nWIN MG1" } });
    fireEvent.change(within(drawer).getByLabelText("Posted at (UTC, optional)"), { target: { value: "2026-11-28T06:00" } });
    fireEvent.click(within(drawer).getByText("Preview parse"));
    const section = await within(drawer).findByRole("region", { name: "Preview" });
    expect(within(section).getByText(/USDJPY CALL/)).toBeTruthy();
    expect(within(section).getByText(/entry 06:05 UTC = 06:05 UTC channel time, 1 MG level/)).toBeTruthy();
    fireEvent.click(within(drawer).getByText("Save samples"));
    await waitFor(() => expect(writes()).toHaveLength(2));
    const body = { samples: [{ text: "USD/JPY CALL 06:05", posted_at: "2026-11-28T06:00:00Z" }, { text: "WIN MG1", posted_at: "2026-11-28T06:00:00Z" }] };
    expect(writes()[0]).toEqual({ method: "POST", url: "/api/channels/2/preview", body: { ...body, tz: "UTC+0", format: "generic", templates: [], expiry_s: 300, max_mg: 2, unmarked_otc: "weekend" } });
    expect(writes()[1]).toEqual({ method: "POST", url: "/api/channels/2/samples", body });
  });

  it("mark ready asks for confirmation, then a 2FA code, then retries", async () => {
    let readyCalls = 0;
    const { writes } = setup({
      role: "owner",
      handler: (m, url) => {
        if (url.endsWith("/samples") && m === "GET") return json(200, samples({ parsed_ok: 3, can_mark_ready: true, blockers: [] }));
        if (url === "/api/channels/2/ready") {
          readyCalls += 1;
          return readyCalls === 1 ? json(403, { detail: "Confirm", code: "step_up_required" }) : json(200, { ...LORENZO, status: "recording", tradeable: true });
        }
        if (url === "/api/auth/step-up") return json(200, { last_2fa_at: "2026-12-02T10:00:00Z" });
        return undefined;
      },
    });
    fireEvent.click(within(await screen.findByRole("row", { name: "Lorenzo Free" })).getByText("Onboard"));
    const drawer = screen.getByRole("dialog", { name: "Onboarding Lorenzo Free" });
    await within(drawer).findByText("3 of 3 needed samples parse as signals.");
    fireEvent.click(within(drawer).getByText("Mark ready"));
    const confirm = screen.getByRole("dialog", { name: 'Mark "Lorenzo Free" ready?' });
    fireEvent.click(within(confirm).getByText("Mark ready"));
    fireEvent.change(await screen.findByLabelText("6-digit code"), { target: { value: "123456" } });
    fireEvent.click(screen.getByText("Confirm"));
    await waitFor(() => expect(readyCalls).toBe(2));
    expect(writes()).toEqual([
      { method: "POST", url: "/api/channels/2/ready", body: undefined },
      { method: "POST", url: "/api/auth/step-up", body: { code: "123456" } },
      { method: "POST", url: "/api/channels/2/ready", body: undefined },
    ]);
    expect(await within(drawer).findByText(/Marked ready/)).toBeTruthy();
  });

  it("archives after a confirmation and restores from the archived view", async () => {
    const archived = channel({ id: 4, label: "Old", status: "archived", tradeable: false, archived_at: "2026-12-02T11:00:00Z" });
    const { writes, calls } = setup({
      role: "owner",
      handler: (m, url) => (m === "GET" && url === "/api/channels?archived=true" ? json(200, [channel(), archived]) : undefined),
    });
    fireEvent.click(within(await screen.findByRole("row", { name: "Magic Trader" })).getByText("Archive"));
    expect(writes()).toEqual([]);
    fireEvent.click(within(screen.getByRole("dialog")).getByText("Archive"));
    await waitFor(() => expect(writes()).toEqual([{ method: "POST", url: "/api/channels/1/archive", body: undefined }]));
    fireEvent.click(screen.getByRole("switch", { name: "Show archived" }));
    const old = await screen.findByRole("row", { name: "Old" });
    expect(calls.some((c) => c.url === "/api/channels?archived=true")).toBe(true);
    expect(within(old).getByText("Archived")).toBeTruthy();
    expect((within(old).getByRole("switch", { name: "Trade Old on Alice demo" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(within(old).getByText("Restore"));
    await waitFor(() => expect(writes()[1]).toEqual({ method: "POST", url: "/api/channels/4/restore", body: undefined }));
  });

  it("deletes only onboarding channels without samples, after a confirmation", async () => {
    const empty = channel({ id: 5, label: "Typo", status: "onboarding", tradeable: false, samples: 0 });
    const { writes } = setup({ role: "owner", channels: [LORENZO, empty] });
    expect(within(await screen.findByRole("row", { name: "Lorenzo Free" })).queryByText("Delete")).toBeNull();
    fireEvent.click(within(screen.getByRole("row", { name: "Typo" })).getByText("Delete"));
    fireEvent.click(within(screen.getByRole("dialog")).getByText("Delete"));
    await waitFor(() => expect(writes()).toEqual([{ method: "DELETE", url: "/api/channels/5", body: undefined }]));
  });

  it("edits nudge settings on a bot chat only", async () => {
    const { writes } = setup({ role: "owner" });
    expect(within(await screen.findByRole("row", { name: "Magic Trader" })).queryByText("Nudge")).toBeNull();
    fireEvent.click(within(screen.getByRole("row", { name: "PocketSignals" })).getByText("Nudge"));
    const dialog = screen.getByRole("dialog", { name: "Nudge PocketSignals" });
    fireEvent.change(within(dialog).getByLabelText("Quiet minutes"), { target: { value: "90" } });
    fireEvent.click(within(dialog).getByRole("switch", { name: "Nudge on" }));
    fireEvent.click(within(dialog).getByText("Save"));
    await waitFor(() =>
      expect(writes()).toEqual([{ method: "PUT", url: "/api/channels/3/nudge", body: { enabled: false, command: "/start", quiet_min: 90, min_gap_min: 60 } }]),
    );
  });

  it("owner sees the export for comparison", async () => {
    setup({
      role: "owner",
      handler: (m, url) =>
        url === "/api/channels/export"
          ? json(200, {
              recorder_yaml: "channels:\n- id: -1001940077808\n  label: Magic Trader\n",
              po_demo: [{ account_id: 7, account_label: "Alice demo", user_email: "alice@x.io", channels: { "1940077808": "Magic Trader" }, config_json: '{\n  "channels": {\n    "1940077808": "Magic Trader"\n  }\n}' }],
              warnings: ["New: no numeric id yet"],
            })
          : undefined,
    });
    fireEvent.click(await screen.findByText("Export"));
    expect((await screen.findByTestId("export-yaml")).textContent).toContain("label: Magic Trader");
    expect(screen.getByText(/po-demo config.json channels: Alice demo/)).toBeTruthy();
    expect(screen.getByText("New: no numeric id yet")).toBeTruthy();
  });
});
