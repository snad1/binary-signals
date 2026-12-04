"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import type { ComponentType, SVGProps } from "react";

import { useMe } from "./AuthGate";
import {
  IconBell,
  IconChart,
  IconCoins,
  IconHealth,
  IconList,
  IconLive,
  IconOverview,
  IconShield,
  IconSignal,
  IconUsers,
  IconWallet,
} from "./icons";

type Item = { href: string; label: string; icon: ComponentType<SVGProps<SVGSVGElement>>; owner?: boolean };

const ITEMS: Item[] = [
  { href: "/", label: "Overview", icon: IconOverview },   // per PO account: the owner sees all, a user their own
  { href: "/live", label: "Live", icon: IconLive },   // per PO account, scoped the same way (Epic 8 phase B)
  { href: "/analytics", label: "Analytics", icon: IconChart },   // Epic 7, scoped like Overview
  { href: "/po-accounts", label: "PO accounts", icon: IconWallet },
  { href: "/money", label: "Money", icon: IconCoins },
  { href: "/channels", label: "Channels", icon: IconSignal },
  { href: "/alerts", label: "Alerts", icon: IconBell },
  { href: "/health", label: "Health", icon: IconHealth, owner: true },
  { href: "/account", label: "Account", icon: IconShield },
  { href: "/owner/users", label: "Users", icon: IconUsers, owner: true },
  { href: "/owner/audit", label: "Audit log", icon: IconList, owner: true },
];

/** Left vertical menu, after the Figma "Menu Vertical": icon + label, active item filled with the primary colour. */
export function Sidebar() {
  const path = usePathname();
  const me = useMe();
  const isOwner = me.data?.role === "owner";
  return (
    <nav aria-label="Main" className="flex flex-col gap-1 p-3">
      {ITEMS.filter((i) => !i.owner || isOwner).map(({ href, label, icon: Icon }) => {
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
