import type { Metadata } from "next";

import { ChannelsClient } from "@/components/ChannelsClient";

export const metadata: Metadata = { title: "Channels" };

export default function ChannelsPage() {
  return (
    <div className="flex flex-col gap-6">
      <div>
        <h1 className="text-h1 font-extrabold">Channels</h1>
        <p className="mt-2 text-p3 text-muted">
          Signal sources. New channels are recorded but never traded until their sample posts parse and they are marked ready. The
          recorder and the bot still read their own files; switches here take effect when the bot moves to the dashboard.
        </p>
      </div>
      <ChannelsClient />
    </div>
  );
}
