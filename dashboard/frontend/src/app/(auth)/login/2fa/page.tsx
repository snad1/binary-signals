import type { Metadata } from "next";

import { TwoFactorForm } from "@/components/auth/TwoFactorForm";
import { safeNext } from "@/lib/auth";

export const metadata: Metadata = { title: "Two-factor check" };

export default async function TwoFactorPage({ searchParams }: { searchParams: Promise<{ next?: string }> }) {
  const { next } = await searchParams;
  return <TwoFactorForm next={safeNext(next)} />;
}
