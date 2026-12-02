import type { ReactNode } from "react";

import { AuthGate } from "@/components/AuthGate";
import { Navbar } from "@/components/Navbar";
import { Sidebar } from "@/components/Sidebar";
import { StepUpProvider } from "@/components/StepUpDialog";

/** Signed-in area: navbar, menu and the page, which renders only for a full session. */
export default function AppLayout({ children }: { children: ReactNode }) {
  return (
    <StepUpProvider>
      <div className="flex min-h-screen flex-col">
        <Navbar />
        <div className="flex flex-1">
          <aside className="hidden w-56 shrink-0 border-r border-border-subtle bg-sunken md:block">
            <Sidebar />
          </aside>
          <main className="min-w-0 flex-1 p-5 md:p-8">
            <div className="mb-4 md:hidden">
              <Sidebar />
            </div>
            <AuthGate>{children}</AuthGate>
          </main>
        </div>
      </div>
    </StepUpProvider>
  );
}
