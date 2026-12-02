import type { Metadata } from "next";

import { OwnerOnly } from "@/components/AuthGate";
import { UsersClient } from "@/components/UsersClient";

export const metadata: Metadata = { title: "Users" };

export default function UsersPage() {
  return (
    <div className="flex flex-col gap-6">
      <div>
        <h1 className="text-h1 font-extrabold">Users and invites</h1>
        <p className="mt-2 text-p3 text-muted">Invite people, see who has 2FA on, and disable accounts.</p>
      </div>
      <OwnerOnly>
        <UsersClient />
      </OwnerOnly>
    </div>
  );
}
