import type { Metadata } from "next";

import { AuditClient } from "@/components/AuditClient";
import { OwnerOnly } from "@/components/AuthGate";

export const metadata: Metadata = { title: "Audit log" };

export default function AuditPage() {
  return (
    <div className="flex flex-col gap-6">
      <div>
        <h1 className="text-h1 font-extrabold">Audit log</h1>
        <p className="mt-2 text-p3 text-muted">Sign-ins, 2FA, invites, sessions and user changes: who, when, from where.</p>
      </div>
      <OwnerOnly>
        <AuditClient />
      </OwnerOnly>
    </div>
  );
}
