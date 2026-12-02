import { describe, expect, it } from "vitest";

import { ApiError } from "./api";
import { errorText, isPublicPath, loginUrl, safeNext, stagePath } from "./auth";

describe("safeNext", () => {
  it.each([
    ["/owner/users", "/owner/users"],
    ["/?from=1", "/?from=1"],
    [null, "/"],
    ["https://evil.example/", "/"],
    ["//evil.example/x", "/"],
    ["/\\evil.example", "/"],
    ["/login", "/"],
    ["/invite/abc", "/"],
  ])("%s -> %s", (input, out) => {
    expect(safeNext(input)).toBe(out);
  });
});

describe("paths", () => {
  it("knows the public pages", () => {
    expect(isPublicPath("/login")).toBe(true);
    expect(isPublicPath("/login/2fa")).toBe(true);
    expect(isPublicPath("/invite/tok")).toBe(true);
    expect(isPublicPath("/loginx")).toBe(false);
    expect(isPublicPath("/account")).toBe(false);
    expect(isPublicPath("/enrol")).toBe(false);
  });

  it("sends each session stage to its page", () => {
    expect(stagePath("mfa", "/health")).toBe("/login/2fa?next=%2Fhealth");
    expect(stagePath("enrol", "/health")).toBe("/enrol");
    expect(stagePath("full", "/health")).toBe("/health");
    expect(loginUrl("/owner/audit")).toBe("/login?next=%2Fowner%2Faudit");
    expect(loginUrl("/")).toBe("/login");
  });

  it("shows the API's plain message, never raw server errors", () => {
    expect(errorText(new ApiError(401, "invalid_credentials", "Email or password is wrong."))).toBe(
      "Email or password is wrong.",
    );
    expect(errorText(new ApiError(500))).toMatch(/not answering/);
    expect(errorText(new Error("boom"), "fallback")).toBe("fallback");
  });
});
