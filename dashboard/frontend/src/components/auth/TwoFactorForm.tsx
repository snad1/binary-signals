"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import { apiFetch } from "@/lib/api";
import { errorText, isSignedOut, safeNext } from "@/lib/auth";

import { Alert, AuthCard, Button, Field } from "../ui";

/** Second sign-in step: a code from the authenticator app, or one of the recovery codes. */
export function TwoFactorForm({ next }: { next: string }) {
  const router = useRouter();
  const [useRecovery, setUseRecovery] = useState(false);
  const [value, setValue] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await apiFetch("/api/auth/2fa", {
        method: "POST",
        body: useRecovery ? { recovery_code: value } : { code: value },
      });
      router.replace(safeNext(next));
    } catch (err) {
      if (isSignedOut(err)) {
        router.replace("/login?reason=expired");
        return;
      }
      setError(errorText(err, "That code did not work."));
      setBusy(false);
    }
  }

  const ready = useRecovery ? value.replace(/[^a-z0-9]/gi, "").length === 16 : value.length === 6;
  return (
    <AuthCard
      title="Two-factor check"
      intro={useRecovery ? "Enter one of your saved recovery codes. Each code works once." : "Open your authenticator app and enter the 6-digit code for binary-signals."}
    >
      <form onSubmit={submit} className="flex flex-col gap-5">
        {error ? <Alert>{error}</Alert> : null}
        {useRecovery ? (
          <Field
            id="recovery"
            label="Recovery code"
            autoComplete="off"
            placeholder="XXXX-XXXX-XXXX-XXXX"
            autoFocus
            value={value}
            onChange={(e) => setValue(e.target.value.toUpperCase())}
          />
        ) : (
          <Field
            id="code"
            label="6-digit code"
            inputMode="numeric"
            autoComplete="one-time-code"
            maxLength={6}
            autoFocus
            value={value}
            onChange={(e) => setValue(e.target.value.replace(/\D/g, ""))}
          />
        )}
        <Button type="submit" full disabled={busy || !ready}>
          {busy ? "Checking" : "Continue"}
        </Button>
        <Button
          variant="ghost"
          onClick={() => {
            setUseRecovery((r) => !r);
            setValue("");
            setError(null);
          }}
        >
          {useRecovery ? "Use the authenticator app instead" : "Lost your phone? Use a recovery code"}
        </Button>
      </form>
    </AuthCard>
  );
}
