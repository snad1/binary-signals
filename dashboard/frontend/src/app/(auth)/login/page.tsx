import type { Metadata } from "next";

import { LoginForm } from "@/components/auth/LoginForm";
import { safeNext } from "@/lib/auth";

export const metadata: Metadata = { title: "Log in" };

const NOTICES: Record<string, string> = {
  expired: "Your session ended. Please sign in again.",
};

export default async function LoginPage({ searchParams }: { searchParams: Promise<Record<string, string | undefined>> }) {
  const sp = await searchParams;
  return <LoginForm next={safeNext(sp.next)} notice={sp.reason ? (NOTICES[sp.reason] ?? null) : null} />;
}
