import type { Metadata } from "next";
import { Maven_Pro, Open_Sans } from "next/font/google";
import type { ReactNode } from "react";

import { Providers } from "@/components/Providers";

import "./globals.css";

const openSans = Open_Sans({ subsets: ["latin"], variable: "--font-open-sans", display: "swap" });
// Maven Pro is only used for the H0 display line, so it is not preloaded (PERF-06).
const mavenPro = Maven_Pro({
  subsets: ["latin"],
  weight: "900",
  variable: "--font-maven-pro",
  display: "swap",
  preload: false,
});

export const metadata: Metadata = {
  title: { default: "binary-signals dashboard", template: "%s | binary-signals" },
  robots: { index: false, follow: false },
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en" className={`${openSans.variable} ${mavenPro.variable}`}>
      <body className="min-h-screen antialiased">
        <Providers>{children}</Providers>
      </body>
    </html>
  );
}
