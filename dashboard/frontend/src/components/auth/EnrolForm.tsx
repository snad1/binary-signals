"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState, type FormEvent } from "react";

import { apiFetch } from "@/lib/api";
import { errorText, isSignedOut } from "@/lib/auth";

import { RecoveryCodes } from "../RecoveryCodes";
import { Alert, AuthCard, Button, Field } from "../ui";

interface Start {
  secret: string;
  otpauth_uri: string;
  qr_svg: string;
}

/** Required 2FA set-up: scan the QR code (secret shown once), confirm a code, save the recovery codes. */
export function EnrolForm() {
  const router = useRouter();
  const qc = useQueryClient();
  const started = useRef(false);
  const [start, setStart] = useState<Start | null>(null);
  const [code, setCode] = useState("");
  const [codes, setCodes] = useState<string[] | null>(null);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    // each call makes a new secret, so only one per page visit (StrictMode runs effects twice in dev)
    if (started.current) return;
    started.current = true;
    apiFetch<Start>("/api/auth/enrol/start", { method: "POST" })
      .then(setStart)
      .catch((err) => {
        if (isSignedOut(err)) router.replace("/login?reason=expired");
        else setError(errorText(err, "Could not start the set-up."));
      });
  }, [router]);

  async function confirm(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const r = await apiFetch<{ recovery_codes: string[] }>("/api/auth/enrol/confirm", {
        method: "POST",
        body: { code },
      });
      setCodes(r.recovery_codes);
    } catch (err) {
      setError(errorText(err, "That code did not work."));
    } finally {
      setBusy(false);
    }
  }

  if (codes) {
    return (
      <AuthCard
        title="Save your recovery codes"
        intro="If you lose your phone, each of these codes lets you sign in once. They are shown only now."
      >
        <RecoveryCodes codes={codes} />
        <label className="flex items-center gap-2 text-p1">
          <input type="checkbox" checked={saved} onChange={(e) => setSaved(e.target.checked)} className="h-4 w-4 accent-primary" />
          I saved these codes somewhere safe
        </label>
        <Button
          full
          disabled={!saved}
          onClick={() => {
            qc.removeQueries({ queryKey: ["me"] });
            router.replace("/");
          }}
        >
          Continue to the dashboard
        </Button>
      </AuthCard>
    );
  }

  return (
    <AuthCard
      title="Set up two-factor sign-in"
      intro="Every account needs an authenticator app, such as Google Authenticator, 1Password or Authy. Scan the code, then enter the 6 digits it shows."
    >
      {error ? <Alert>{error}</Alert> : null}
      {start ? (
        <>
          <div className="flex justify-center">
            {/* eslint-disable-next-line @next/next/no-img-element -- inline data URL, nothing to optimise */}
            <img src={start.qr_svg} alt="QR code for your authenticator app" width={200} height={200} className="rounded-md" />
          </div>
          <div className="text-p2 text-muted">
            Cannot scan? Enter this key by hand:
            <code className="mt-1 block break-all rounded-sm bg-sunken px-2 py-1.5 font-mono text-p1 text-fg">
              {start.secret.match(/.{1,4}/g)?.join(" ")}
            </code>
          </div>
          <form onSubmit={confirm} className="flex flex-col gap-4">
            <Field
              id="code"
              label="6-digit code"
              hint="Mandatory"
              inputMode="numeric"
              autoComplete="one-time-code"
              maxLength={6}
              value={code}
              onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))}
            />
            <Button type="submit" full disabled={busy || code.length !== 6}>
              {busy ? "Checking" : "Turn on two-factor sign-in"}
            </Button>
          </form>
        </>
      ) : !error ? (
        <p className="text-p1 text-muted">Preparing your QR code</p>
      ) : null}
    </AuthCard>
  );
}
