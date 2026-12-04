import type { Metadata } from "next";

import { AnalyticsClient } from "@/components/AnalyticsClient";

export const metadata: Metadata = { title: "Analytics" };

export default function AnalyticsPage() {
  return (
    <div className="flex flex-col gap-6">
      <div>
        <h1 className="text-h1 font-extrabold">Analytics</h1>
        <p className="mt-2 text-p3 text-muted">
          Every number the 07:00 report sent, for any range: balance, P&amp;L per day, ladders, Martingale depth, drops,
          first-entry rate against break-even, per source and per asset, why signals were skipped, which signal features
          went with wins, CSV export, and the channels&apos; own claims.
        </p>
      </div>
      <AnalyticsClient />
    </div>
  );
}
