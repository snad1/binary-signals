import { NextResponse, type NextRequest } from "next/server";

/**
 * Same-origin proxy: the browser calls /api/*, this forwards GETs to the backend container.
 * BACKEND_URL is read at request time so one image works in any environment.
 */
export const dynamic = "force-dynamic";

const TIMEOUT_MS = 15_000;

export async function GET(req: NextRequest, ctx: { params: Promise<{ path: string[] }> }) {
  const { path } = await ctx.params;
  if (path.some((p) => p === "." || p === ".." || p === "")) {
    return NextResponse.json({ detail: "Not found" }, { status: 404 });
  }
  const backend = process.env.BACKEND_URL ?? "http://localhost:8000";
  const url = new URL(`/api/${path.map(encodeURIComponent).join("/")}`, backend);
  url.search = req.nextUrl.search;
  try {
    const res = await fetch(url, {
      headers: { accept: "application/json" },
      cache: "no-store",
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
    return new NextResponse(res.body, {
      status: res.status,
      headers: {
        "content-type": res.headers.get("content-type") ?? "application/json",
        "cache-control": "no-store",
      },
    });
  } catch {
    return NextResponse.json({ detail: "The dashboard API is not reachable" }, { status: 502 });
  }
}
