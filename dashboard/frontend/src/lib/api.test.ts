import { afterEach, describe, expect, it, vi } from "vitest";

import { apiFetch, ApiError, setStepUpHandler } from "./api";

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

const STEP_UP = { detail: "Confirm with a code from your authenticator app.", code: "step_up_required" };

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("apiFetch step-up retry", () => {
  it("asks for a 2FA code on 403 step_up_required, then retries the same request once", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(json(403, STEP_UP))
      .mockResolvedValueOnce(json(201, { id: 7, path: "/invite/abc" }));
    vi.stubGlobal("fetch", fetchMock);
    const handler = vi.fn().mockResolvedValue(true);
    const off = setStepUpHandler(handler);

    const out = await apiFetch<{ id: number }>("/api/admin/invites", { method: "POST", body: { email: "a@x.io" } });

    expect(out.id).toBe(7);
    expect(handler).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    const [first, second] = fetchMock.mock.calls;
    expect(second).toEqual(first);
    expect(first[1].body).toBe(JSON.stringify({ email: "a@x.io" }));
    off();
  });

  it("rejects with the step-up error when the user cancels", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(json(403, STEP_UP));
    vi.stubGlobal("fetch", fetchMock);
    const off = setStepUpHandler(() => Promise.resolve(false));

    const err = await apiFetch("/api/auth/recovery-codes", { method: "POST" }).catch((e: unknown) => e);

    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).code).toBe("step_up_required");
    expect(fetchMock).toHaveBeenCalledTimes(1);
    off();
  });

  it("does not loop: a second 403 after the retry is returned as an error", async () => {
    const fetchMock = vi.fn().mockResolvedValue(json(403, STEP_UP));
    vi.stubGlobal("fetch", fetchMock);
    const handler = vi.fn().mockResolvedValue(true);
    const off = setStepUpHandler(handler);

    await expect(apiFetch("/api/admin/invites", { method: "POST", body: {} })).rejects.toBeInstanceOf(ApiError);
    expect(handler).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    off();
  });

  it("other 403s (role) are not treated as step-up", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(json(403, { detail: "Only the owner can do this.", code: "forbidden" })));
    const handler = vi.fn();
    const off = setStepUpHandler(handler);
    const err = (await apiFetch("/api/admin/users").catch((e: unknown) => e)) as ApiError;
    expect(err.code).toBe("forbidden");
    expect(err.userMessage).toBe("Only the owner can do this.");
    expect(handler).not.toHaveBeenCalled();
    off();
  });
});

describe("apiFetch headers", () => {
  it("sends the CSRF header on writes only", async () => {
    const fetchMock = vi.fn().mockImplementation(() => Promise.resolve(json(200, {})));
    vi.stubGlobal("fetch", fetchMock);
    await apiFetch("/api/auth/me");
    await apiFetch("/api/auth/logout", { method: "POST" });
    expect(fetchMock.mock.calls[0][1].headers["x-requested-with"]).toBeUndefined();
    expect(fetchMock.mock.calls[1][1].headers["x-requested-with"]).toBe("bsdash");
    expect(fetchMock.mock.calls[1][1].credentials).toBe("same-origin");
  });

  it("keeps non-JSON error bodies out of the error message", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("Traceback (most recent call last)", { status: 500 })));
    const err = (await apiFetch("/api/summary").catch((e: unknown) => e)) as ApiError;
    expect(err.status).toBe(500);
    expect(err.userMessage).toBeNull();
    expect(err.message).not.toContain("Traceback");
  });
});
