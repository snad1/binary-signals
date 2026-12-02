import type { Metadata } from "next";

import { HealthClient } from "@/components/HealthClient";

export const metadata: Metadata = { title: "Health" };

export default function HealthPage() {
  return (
    <div className="flex flex-col gap-6">
      <div>
        <h1 className="text-h1 font-extrabold">Health</h1>
        <p className="mt-2 text-p3 text-muted">Can the dashboard read the bot data, and is its own database up.</p>
      </div>
      <HealthClient />
    </div>
  );
}
