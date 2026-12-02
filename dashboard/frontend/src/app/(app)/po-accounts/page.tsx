import type { Metadata } from "next";

import { AccountsClient } from "@/components/AccountsClient";

export const metadata: Metadata = { title: "PO accounts" };

export default function PoAccountsPage() {
  return (
    <div className="flex flex-col gap-6">
      <div>
        <h1 className="text-h1 font-extrabold">Pocket Option accounts</h1>
        <p className="mt-2 text-p3 text-muted">
          Sessions are stored encrypted and never shown again. Switching an account on does not start trading yet.
        </p>
      </div>
      <AccountsClient />
    </div>
  );
}
