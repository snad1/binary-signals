"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import type { ComponentType, SVGProps } from "react";

import { IconHealth, IconOverview } from "./icons";

const ITEMS: { href: string; label: string; icon: ComponentType<SVGProps<SVGSVGElement>> }[] = [
  { href: "/", label: "Overview", icon: IconOverview },
  { href: "/health", label: "Health", icon: IconHealth },
];

/** Left vertical menu, after the Figma "Menu Vertical": icon + label, active item filled with the primary colour. */
export function Sidebar() {
  const path = usePathname();
  return (
    <nav aria-label="Main" className="flex flex-col gap-1 p-3">
      {ITEMS.map(({ href, label, icon: Icon }) => {
        const active = href === "/" ? path === "/" : path.startsWith(href);
        return (
          <Link
            key={href}
            href={href}
            aria-current={active ? "page" : undefined}
            className={
              "flex h-9 items-center gap-2.5 rounded-sm px-3 text-p1 transition-colors " +
              (active
                ? "bg-primary font-semibold text-page shadow-soft-sm hover:bg-primary-hover"
                : "text-muted hover:bg-surface hover:text-fg")
            }
          >
            <Icon />
            {label}
          </Link>
        );
      })}
    </nav>
  );
}
