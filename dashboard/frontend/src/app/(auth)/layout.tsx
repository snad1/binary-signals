import type { ReactNode } from "react";

import { Brand } from "@/components/Navbar";

/** Sign-in pages: one centred card on the dark page, no menu. */
export default function AuthLayout({ children }: { children: ReactNode }) {
  return (
    <div className="flex min-h-screen flex-col items-center justify-center gap-8 p-5">
      <Brand />
      {children}
    </div>
  );
}
