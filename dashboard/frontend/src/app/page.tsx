import { OverviewClient } from "@/components/OverviewClient";

export default function OverviewPage() {
  return (
    <div className="flex flex-col gap-6">
      <div>
        <h1 className="font-display text-h0 font-black tracking-tight">Overview</h1>
        <p className="mt-2 text-p3 text-muted">Pocket Option DEMO bot: balance, ladders and sources for a date range.</p>
      </div>
      <OverviewClient />
    </div>
  );
}
