import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { apiFetch } from "@/lib/api";

import { StepUpProvider } from "./StepUpDialog";

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

function Sensitive() {
  const [out, setOut] = useState("idle");
  return (
    <>
      <button
        type="button"
        onClick={() =>
          apiFetch<{ ok: boolean }>("/api/admin/invites", { method: "POST", body: { email: "a@x.io" } }).then(
            () => setOut("done"),
            () => setOut("failed"),
          )
        }
      >
        Create invite
      </button>
      <p>{out}</p>
    </>
  );
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("StepUpProvider", () => {
  it("shows the 2FA prompt on step_up_required, verifies the code and retries the action", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(json(403, { detail: "Confirm", code: "step_up_required" }))
      .mockResolvedValueOnce(json(200, { last_2fa_at: "2026-12-02T10:00:00Z" }))
      .mockResolvedValueOnce(json(201, { ok: true }));
    vi.stubGlobal("fetch", fetchMock);
    render(
      <StepUpProvider>
        <Sensitive />
      </StepUpProvider>,
    );

    fireEvent.click(screen.getByText("Create invite"));
    const input = await screen.findByLabelText("6-digit code");
    expect(screen.getByRole("dialog")).toBeTruthy();
    fireEvent.change(input, { target: { value: "12a3456" } });
    fireEvent.click(screen.getByText("Confirm"));

    await screen.findByText("done");
    expect(screen.queryByRole("dialog")).toBeNull();
    const urls = fetchMock.mock.calls.map((c) => c[0]);
    expect(urls).toEqual(["/api/admin/invites", "/api/auth/step-up", "/api/admin/invites"]);
    expect(fetchMock.mock.calls[1][1].body).toBe(JSON.stringify({ code: "123456" }));
  });

  it("keeps the prompt open on a wrong code and fails the action on cancel", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(json(403, { detail: "Confirm", code: "step_up_required" }))
      .mockResolvedValueOnce(json(400, { detail: "That code did not work. Try the next one from your app.", code: "invalid_code" }));
    vi.stubGlobal("fetch", fetchMock);
    render(
      <StepUpProvider>
        <Sensitive />
      </StepUpProvider>,
    );

    fireEvent.click(screen.getByText("Create invite"));
    fireEvent.change(await screen.findByLabelText("6-digit code"), { target: { value: "000000" } });
    fireEvent.click(screen.getByText("Confirm"));
    await screen.findByText(/did not work/);
    expect(screen.getByRole("dialog")).toBeTruthy();

    fireEvent.click(screen.getByText("Cancel"));
    await waitFor(() => expect(screen.getByText("failed")).toBeTruthy());
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });
});
