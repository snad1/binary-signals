import type { Metadata } from "next";

import { LiveClient } from "@/components/LiveClient";

export const metadata: Metadata = { title: "Live" };

export default function LivePage() {
  return (
    <div className="flex flex-col gap-6">
      <div>
        <h1 className="text-h1 font-extrabold">Live</h1>
        <p className="mt-2 text-p3 text-muted">
          One row per Pocket Option account with its own demo bot, then for the account shown: status, running and scheduled
          ladders with their countdowns, the last finished ladders, and the pause, resume, stop and clear-HALT controls.
        </p>
      </div>
      <LiveClient />
    </div>
  );
}
