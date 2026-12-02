import type { Metadata } from "next";

import { MoneyClient } from "@/components/MoneyClient";

export const metadata: Metadata = { title: "Money" };

export default async function MoneyPage({ searchParams }: { searchParams: Promise<{ account?: string }> }) {
  const { account } = await searchParams;
  const initial = account && /^\d+$/.test(account) ? Number(account) : undefined;
  return (
    <div className="flex flex-col gap-6">
      <div>
        <h1 className="text-h1 font-extrabold">Money and Martingale</h1>
        <p className="mt-2 text-p3 text-muted">
          Stakes, levels, payout rules and caps per Pocket Option account. A saved version applies to ladders that start after it;
          running ladders finish on the settings they started with. The bot still reads its own config.json until it moves to the
          dashboard.
        </p>
      </div>
      <MoneyClient initialAccount={initial} />
    </div>
  );
}
