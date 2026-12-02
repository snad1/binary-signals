"use client";

import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";

import { apiFetch, setStepUpHandler } from "@/lib/api";
import { errorText } from "@/lib/auth";

import { IconShield } from "./icons";
import { Alert, Button, Field } from "./ui";

/**
 * Answers the backend's `403 step_up_required`: shows a 2FA code prompt, posts it to /api/auth/step-up and lets
 * apiFetch retry the original request. Cancelling rejects the original request.
 */
export function StepUpProvider({ children }: { children: ReactNode }) {
  const [open, setOpen] = useState(false);
  const [code, setCode] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const resolver = useRef<((ok: boolean) => void) | null>(null);

  useEffect(
    () =>
      setStepUpHandler(
        () =>
          new Promise<boolean>((resolve) => {
            resolver.current?.(false);
            resolver.current = resolve;
            setCode("");
            setError(null);
            setOpen(true);
          }),
      ),
    [],
  );

  function finish(ok: boolean) {
    resolver.current?.(ok);
    resolver.current = null;
    setOpen(false);
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await apiFetch("/api/auth/step-up", { method: "POST", body: { code } });
      finish(true);
    } catch (err) {
      setError(errorText(err, "That code did not work."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      {children}
      {open ? (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4">
          <form
            role="dialog"
            aria-modal="true"
            aria-labelledby="step-up-title"
            onSubmit={submit}
            onKeyDown={(e) => e.key === "Escape" && finish(false)}
            className="flex w-full max-w-sm flex-col gap-4 rounded-lg border border-border-subtle bg-surface p-6 shadow-soft-lg"
          >
            <div className="flex items-center gap-2 text-primary">
              <IconShield width={20} height={20} />
              <h2 id="step-up-title" className="text-h4 font-semibold text-fg">
                Confirm it is you
              </h2>
            </div>
            <p className="text-p1 text-muted">
              This action needs a fresh code from your authenticator app.
            </p>
            {error ? <Alert>{error}</Alert> : null}
            <Field
              id="step-up-code"
              label="6-digit code"
              inputMode="numeric"
              autoComplete="one-time-code"
              autoFocus
              maxLength={6}
              value={code}
              onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))}
            />
            <div className="flex justify-end gap-2">
              <Button variant="secondary" onClick={() => finish(false)}>
                Cancel
              </Button>
              <Button type="submit" disabled={busy || code.length !== 6}>
                {busy ? "Checking" : "Confirm"}
              </Button>
            </div>
          </form>
        </div>
      ) : null}
    </>
  );
}
