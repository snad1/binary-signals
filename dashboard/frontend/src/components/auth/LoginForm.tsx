"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import { apiFetch } from "@/lib/api";
import { errorText, stagePath } from "@/lib/auth";

import { IconEye, IconEyeOff } from "../icons";
import { Alert, AuthCard, Button, Field } from "../ui";

/** Figma login card: email, password with show/hide, Continue. The next step depends on the session stage. */
export function LoginForm({ next, notice }: { next: string; notice?: string | null }) {
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [show, setShow] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const { stage } = await apiFetch<{ stage: "mfa" | "enrol" }>("/api/auth/login", {
        method: "POST",
        body: { email, password },
      });
      router.replace(stagePath(stage, next));
    } catch (err) {
      setError(errorText(err, "Could not sign in. Try again."));
      setBusy(false);
    }
  }

  return (
    <AuthCard title="Log in">
      <form onSubmit={submit} className="flex flex-col gap-5" noValidate>
        {notice ? <Alert tone="warning">{notice}</Alert> : null}
        {error ? <Alert>{error}</Alert> : null}
        <Field
          id="email"
          label="Email"
          hint="Mandatory"
          type="email"
          autoComplete="username"
          placeholder="you@example.com"
          required
          value={email}
          onChange={(e) => setEmail(e.target.value)}
        />
        <Field
          id="password"
          label="Password"
          hint="Mandatory"
          type={show ? "text" : "password"}
          autoComplete="current-password"
          required
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          help="Forgot your password? Ask the owner for a new invite."
          trailing={
            <button
              type="button"
              onClick={() => setShow((s) => !s)}
              aria-label={show ? "Hide password" : "Show password"}
              className="ml-2 text-subtle hover:text-fg"
            >
              {show ? <IconEyeOff width={18} height={18} /> : <IconEye width={18} height={18} />}
            </button>
          }
        />
        <Button type="submit" full disabled={busy || !email || !password}>
          {busy ? "Checking" : "Continue"}
        </Button>
      </form>
    </AuthCard>
  );
}
