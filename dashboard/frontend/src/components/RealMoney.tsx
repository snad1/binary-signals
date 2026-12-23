"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { apiFetch, type PoAccount, type RealInfo } from "@/lib/api";
import { errorText } from "@/lib/auth";
import { signedMoney, when } from "@/lib/format";

import { ConfirmDialog } from "./controls";
import { Alert, Button, Panel, Tag } from "./ui";

const OFF_REASON: Record<string, string> = {
  owner: "switched off by the owner",
};

/** Live page: a REAL account's opt-in, whether the bot verified it as real with Pocket Option, today's real P&L and
 *  why the bot is not trading, from the real worker's newest report ("-" until it has reported). */
export function RealMoneyPanel({ real, label }: { real: RealInfo; label: string }) {
  return (
    <Panel title={`Real money: ${label}`}>
      <div className="flex flex-col gap-2" data-testid="real-money">
        <div className="flex flex-wrap items-center gap-2">
          <Tag tone="danger">REAL</Tag>
          {real.opted_in ? <Tag tone="danger">real trading ON (opt-in #{real.opt_in_id})</Tag> : <Tag tone="neutral">real trading off</Tag>}
          {real.verified === false ? <Tag tone="warning">real account not verified</Tag> : null}
        </div>
        {!real.opted_in && real.off_reason ? <p className="text-p2 text-muted">{OFF_REASON[real.off_reason] ?? real.off_reason}</p> : null}
        {real.refusal ? <p className="text-p2 text-warning">Bot: {real.refusal}</p> : null}
        <p className="text-p2">
          Today&apos;s real P&amp;L (UTC): <span className="font-semibold">{signedMoney(real.today_pnl ?? null)}</span>
        </p>
      </div>
    </Panel>
  );
}

type Busy = "on" | "off" | null;

/** Accounts page: a REAL account's real-money opt-in. Everyone sees its state; only the owner changes it, and every
 *  change asks for a 2FA code (the API's step-up). Switching on also needs the account name typed again. */
export function RealOptInPanel({ acc, isOwner, onChanged }: { acc: PoAccount; isOwner: boolean; onChanged?: () => void }) {
  const qc = useQueryClient();
  const r = acc.real!;
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<Busy>(null);
  const [dialog, setDialog] = useState<"on" | "off" | null>(null);

  async function call(name: Busy, path: string, init: Parameters<typeof apiFetch>[1]): Promise<boolean> {
    setBusy(name);
    setError(null);
    try {
      await apiFetch<PoAccount>(`/api/po-accounts/${acc.id}/real/${path}`, init);
      await qc.invalidateQueries({ queryKey: ["po-accounts"] });
      onChanged?.();
      return true;
    } catch (err) {
      setError(errorText(err));
      return false;
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="flex flex-col gap-2 rounded-md border border-danger-strong p-3" data-testid={`real-optin-${acc.id}`}>
      <div className="flex flex-wrap items-center gap-2 text-p2">
        <Tag tone="danger">REAL</Tag>
        <span className="font-semibold">Real-money trading:</span>
        {r.enabled ? <Tag tone="danger">ON (opt-in #{r.opt_in_id})</Tag> : <Tag tone="neutral">OFF</Tag>}
        {r.enabled && r.opted_in_at ? <span className="text-muted">since {when(r.opted_in_at)}</span> : null}
        {!r.enabled && r.off_reason ? <span className="text-muted">{OFF_REASON[r.off_reason] ?? r.off_reason}</span> : null}
      </div>
      <p className="text-p2 text-muted">
        When on, the bot trades real money with this account&apos;s Money page settings, channels and Reverse, exactly like a
        demo account. No limit is added.
      </p>
      {error ? <Alert>{error}</Alert> : null}
      {isOwner ? (
        <div className="flex flex-wrap gap-2">
          {r.enabled ? (
            <Button variant="danger" disabled={busy !== null} onClick={() => setDialog("off")}>
              {busy === "off" ? "Switching off" : "Switch real trading off"}
            </Button>
          ) : (
            <Button variant="danger" disabled={busy !== null || !acc.has_session} onClick={() => setDialog("on")}>
              {busy === "on" ? "Switching on" : "Switch real trading on"}
            </Button>
          )}
        </div>
      ) : (
        <p className="text-p2 text-muted">Only the owner can switch real trading on or off.</p>
      )}
      {dialog === "on" ? (
        <ConfirmDialog
          title="Trade REAL money on this account?"
          confirmLabel="Switch real trading on"
          danger
          typeToConfirm={acc.label}
          onCancel={() => setDialog(null)}
          onConfirm={(typed) => {
            setDialog(null);
            void call("on", "on", { method: "POST", body: { confirm: typed } });
          }}
        >
          <p>
            The bot will place real-money orders on {acc.label} with its Money page settings (Martingale depth, base stake,
            optional daily stops) on every channel switched on for it. No limit is added.
          </p>
          <p className="mt-2">
            You can lose the whole balance. At about 50% wins a ladder loses every level about 1 time in 2 to the power of
            (levels + 1): 1 in 256 at MG7, and that one loss costs about 380 to 430 times the base stake. You will also be asked
            for a 2FA code.
          </p>
        </ConfirmDialog>
      ) : null}
      {dialog === "off" ? (
        <ConfirmDialog
          title="Switch real trading off?"
          confirmLabel="Switch off"
          onCancel={() => setDialog(null)}
          onConfirm={() => {
            setDialog(null);
            void call("off", "off", { method: "POST" });
          }}
        >
          No new real ladder starts (the bot picks this up within about 30 s). An order already open runs to its expiry,
          then no further level is placed. You will be asked for a 2FA code; the account&apos;s own switch above stops it
          without one.
        </ConfirmDialog>
      ) : null}
    </div>
  );
}
