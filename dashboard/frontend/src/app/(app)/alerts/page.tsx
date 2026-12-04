import type { Metadata } from "next";

import { AlertsClient } from "@/components/AlertsClient";

export const metadata: Metadata = { title: "Alerts" };

export default async function AlertsPage({ searchParams }: { searchParams: Promise<{ account?: string }> }) {
  const { account } = await searchParams;
  const initial = account && /^\d+$/.test(account) ? Number(account) : undefined;
  return (
    <div className="flex flex-col gap-6">
      <div>
        <h1 className="text-h1 font-extrabold">Alerts</h1>
        <p className="mt-2 text-p3 text-muted">
          Get told when a bot needs you: quiet bot, disconnected, HALT, deep Martingale, long hold, daily stop, full loss, low balance
          or settings out of sync. Alerts always show in the list below; with Telegram linked they also come to your chat. Each
          problem alerts once, then once more when it clears.
        </p>
      </div>
      <AlertsClient initialAccount={initial} />
    </div>
  );
}
