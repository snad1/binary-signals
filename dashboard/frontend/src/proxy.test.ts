// @vitest-environment node
import { NextRequest } from "next/server";
import { describe, expect, it } from "vitest";

import { proxy } from "./proxy";

function run(path: string, cookie?: string) {
  const headers = cookie ? { cookie } : undefined;
  return proxy(new NextRequest(new URL(path, "https://binary.example.com"), { headers }));
}

describe("route protection (Next proxy)", () => {
  it.each(["/", "/health", "/account", "/owner/users", "/enrol"])("redirects %s to /login without a session", (path) => {
    const res = run(path);
    expect(res.status).toBe(307);
    const to = new URL(res.headers.get("location")!);
    expect(to.pathname).toBe("/login");
    expect(to.searchParams.get("next")).toBe(path === "/" ? null : path);
  });

  it("keeps the query string in next", () => {
    const res = run("/?from=2026-12-01");
    expect(new URL(res.headers.get("location")!).searchParams.get("next")).toBe("/?from=2026-12-01");
  });

  it.each(["__Host-bsdash_session=abc", "bsdash_session=abc"])("lets a request with %s through", (cookie) => {
    const res = run("/owner/audit", cookie);
    expect(res.status).toBe(200);
    expect(res.headers.get("x-middleware-next")).toBe("1");
  });

  it.each(["/login", "/login/2fa", "/invite/some-token"])("never blocks %s", (path) => {
    expect(run(path).headers.get("x-middleware-next")).toBe("1");
  });

  it("ignores an empty cookie", () => {
    expect(run("/health", "__Host-bsdash_session=").status).toBe(307);
  });
});
