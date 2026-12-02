import type { Metadata } from "next";

import { AccountClient } from "@/components/AccountClient";

export const metadata: Metadata = { title: "Account" };

export default function AccountPage() {
  return (
    <div className="flex flex-col gap-6">
      <div>
        <h1 className="text-h1 font-extrabold">Account and security</h1>
        <p className="mt-2 text-p3 text-muted">Your devices, sign-out and recovery codes.</p>
      </div>
      <AccountClient />
    </div>
  );
}
