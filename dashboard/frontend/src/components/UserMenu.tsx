"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useState } from "react";

import { apiFetch } from "@/lib/api";

import { useMe } from "./AuthGate";
import { IconLogout } from "./icons";
import { Tag } from "./ui";

export function UserMenu() {
  const me = useMe();
  const qc = useQueryClient();
  const router = useRouter();
  const [busy, setBusy] = useState(false);

  async function signOut() {
    setBusy(true);
    try {
      await apiFetch("/api/auth/logout", { method: "POST" });
    } finally {
      // drop every cached answer of the old session before the next person signs in
      qc.clear();
      router.replace("/login");
    }
  }

  if (!me.data || me.data.stage !== "full") return <Tag tone="neutral">Read-only</Tag>;
  return (
    <div className="flex items-center gap-3">
      <span className="hidden text-p1 text-muted sm:inline">{me.data.email}</span>
      {me.data.role === "owner" ? <Tag tone="primary">Owner</Tag> : null}
      <button
        type="button"
        onClick={signOut}
        disabled={busy}
        className="flex h-8 items-center gap-1.5 rounded-sm px-2 text-p1 text-muted hover:bg-surface hover:text-fg"
      >
        <IconLogout />
        Sign out
      </button>
    </div>
  );
}
