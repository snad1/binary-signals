import { NextResponse, type NextRequest } from "next/server";

/**
 * Same-origin proxy: the browser calls /api/*, this forwards the request to the backend container with the
 * headers the backend needs (session cookie, CSRF header, client IP, user agent) and passes Set-Cookie back.
 * BACKEND_URL is read at request time so one image works in any environment.
 */
export const dynamic = "force-dynamic";

const TIMEOUT_MS = 15_000;
const MAX_BODY_BYTES = 64 * 1024;
const FORWARD = ["accept", "content-type", "cookie", "user-agent", "x-requested-with", "x-forwarded-for"];

type Ctx = { params: Promise<{ path: string[] }> };

async function forward(req: NextRequest, ctx: Ctx): Promise<NextResponse> {
  const { path } = await ctx.params;
  if (path.some((p) => p === "." || p === ".." || p === "")) {
    return NextResponse.json({ detail: "Not found" }, { status: 404 });
  }
  const backend = process.env.BACKEND_URL ?? "http://localhost:8000";
  const url = new URL(`/api/${path.map(encodeURIComponent).join("/")}`, backend);
  url.search = req.nextUrl.search;
  const headers = new Headers();
  for (const name of FORWARD) {
    const value = req.headers.get(name);
    if (value) headers.set(name, value);
  }
  let body: ArrayBuffer | undefined;
  if (req.method !== "GET" && req.method !== "HEAD") {
    body = await req.arrayBuffer();
    if (body.byteLength > MAX_BODY_BYTES) return NextResponse.json({ detail: "Too large" }, { status: 413 });
  }
  try {
    const res = await fetch(url, {
      method: req.method,
      headers,
      body,
      cache: "no-store",
      redirect: "manual",
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
    const out = new NextResponse(res.body, {
      status: res.status,
      headers: {
        "content-type": res.headers.get("content-type") ?? "application/json",
        "cache-control": "no-store",
      },
    });
    // CSV exports name their file; nothing else from the backend's headers is passed on
    const disposition = res.headers.get("content-disposition");
    if (disposition?.startsWith("attachment;")) out.headers.set("content-disposition", disposition);
    for (const cookie of res.headers.getSetCookie()) out.headers.append("set-cookie", cookie);
    return out;
  } catch {
    return NextResponse.json({ detail: "The dashboard API is not reachable" }, { status: 502 });
  }
}

export const GET = forward;
export const POST = forward;
export const PUT = forward;
export const PATCH = forward;
export const DELETE = forward;
