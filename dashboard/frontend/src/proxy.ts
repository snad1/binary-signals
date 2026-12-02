import { NextResponse, type NextRequest } from "next/server";

import { isPublicPath, loginUrl, SESSION_COOKIES } from "@/lib/auth";

/**
 * Route protection (Next 16 "proxy", formerly middleware). It only checks that a session cookie is present and
 * sends visitors without one to /login; the backend decides whether the session is valid, which stage it is in
 * and which role it has.
 */
export function proxy(request: NextRequest) {
  const { pathname, search } = request.nextUrl;
  if (isPublicPath(pathname)) return NextResponse.next();
  const hasSession = SESSION_COOKIES.some((name) => request.cookies.get(name)?.value);
  if (hasSession) return NextResponse.next();
  return NextResponse.redirect(new URL(loginUrl(pathname + search), request.url));
}

export const config = {
  matcher: ["/((?!api/|_next/static|_next/image|favicon.ico|robots.txt).*)"],
};
