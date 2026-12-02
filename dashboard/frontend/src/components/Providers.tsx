"use client";

import { QueryCache, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";

import { ApiError } from "@/lib/api";
import { isPublicPath, isSignedOut, loginUrl } from "@/lib/auth";

/** A 4xx will not fix itself; retry only network errors and 5xx, once. */
function retry(count: number, err: unknown): boolean {
  if (err instanceof ApiError && err.status < 500) return false;
  return count < 1;
}

export function Providers({ children }: { children: ReactNode }) {
  const [client] = useState(
    () =>
      new QueryClient({
        defaultOptions: { queries: { retry, refetchOnWindowFocus: true } },
        queryCache: new QueryCache({
          onError: (err) => {
            // a session that ends while a page is open (expired, revoked, user disabled) goes back to sign-in
            const path = window.location.pathname;
            if (isSignedOut(err) && !isPublicPath(path) && path !== "/enrol") {
              window.location.assign(loginUrl(path + window.location.search));
            }
          },
        }),
      }),
  );
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}
