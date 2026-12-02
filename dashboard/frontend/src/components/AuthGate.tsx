"use client";

import { useQuery } from "@tanstack/react-query";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, type ReactNode } from "react";

import { getJson, type Me } from "@/lib/api";
import { isSignedOut, stagePath } from "@/lib/auth";

import { Alert } from "./ui";

export function useMe() {
  return useQuery({
    queryKey: ["me"],
    queryFn: ({ signal }) => getJson<Me>("/api/auth/me", signal),
    staleTime: 60_000,
  });
}

/**
 * Renders the page only for a fully signed-in session. A pending session is sent to its 2FA or enrolment step;
 * a missing one is redirected to /login by the query cache. The backend checks every call anyway.
 */
export function AuthGate({ children }: { children: ReactNode }) {
  const me = useMe();
  const router = useRouter();
  const pathname = usePathname();
  const stage = me.data?.stage;

  useEffect(() => {
    if (stage && stage !== "full") router.replace(stagePath(stage, pathname));
  }, [stage, pathname, router]);

  if (stage === "full") return <>{children}</>;
  if (me.isError && !isSignedOut(me.error)) return <Alert>The dashboard API is not answering.</Alert>;
  return <p className="rounded-md border border-border-subtle bg-surface p-4 text-p1 text-muted">Checking your sign-in</p>;
}

/** Owner pages: a plain message for other roles (the API answers 403 for them anyway). */
export function OwnerOnly({ children }: { children: ReactNode }) {
  const me = useMe();
  if (me.data?.role === "owner") return <>{children}</>;
  return <Alert tone="warning">Only the owner can see this page.</Alert>;
}
