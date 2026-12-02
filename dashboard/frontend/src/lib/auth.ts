import { ApiError } from "./api";

/** Session cookie names set by the backend: `__Host-` in production (Secure), plain for local http dev. */
export const SESSION_COOKIES = ["__Host-bsdash_session", "bsdash_session"] as const;

/** Pages reachable without a session cookie. */
export const PUBLIC_PATHS = ["/login", "/invite/"];

export function isPublicPath(path: string): boolean {
  return PUBLIC_PATHS.some((p) => (p.endsWith("/") ? path.startsWith(p) : path === p || path.startsWith(`${p}/`)));
}

/** Only same-site paths are allowed as a post-login target, so `?next=` cannot send anyone to another site. */
export function safeNext(next: string | null | undefined): string {
  if (!next || !next.startsWith("/") || next.startsWith("//") || next.startsWith("/\\")) return "/";
  return isPublicPath(next) ? "/" : next;
}

export function loginUrl(next?: string): string {
  const target = next ? safeNext(next) : "/";
  return target === "/" ? "/login" : `/login?next=${encodeURIComponent(target)}`;
}

/** Where a session in a given stage belongs. */
export function stagePath(stage: "mfa" | "enrol" | "full", next = "/"): string {
  if (stage === "mfa") return next === "/" ? "/login/2fa" : `/login/2fa?next=${encodeURIComponent(next)}`;
  if (stage === "enrol") return "/enrol";
  return safeNext(next);
}

/** True for errors meaning "you are not signed in (any more)". */
export function isSignedOut(err: unknown): boolean {
  return err instanceof ApiError && err.status === 401;
}

/** Plain text for the UI: the auth API's own message when it sent one, else a generic line. */
export function errorText(err: unknown, fallback = "Something went wrong. Try again."): string {
  if (err instanceof ApiError) {
    if (err.userMessage) return err.userMessage;
    if (err.status === 422) return "Check the form and try again.";
    if (err.status >= 500) return "The dashboard is not answering right now. Try again in a minute.";
  }
  return fallback;
}
