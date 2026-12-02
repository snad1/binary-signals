"use client";

import { useQuery } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import { apiFetch, getJson } from "@/lib/api";
import { errorText } from "@/lib/auth";

import { Alert, AuthCard, Button, Field } from "../ui";

const MIN = 12;

/** Invitee sets a password; the account then has to enrol 2FA before it can open anything. */
export function AcceptInviteForm({ token }: { token: string }) {
  const router = useRouter();
  const invite = useQuery({
    queryKey: ["invite", token],
    queryFn: ({ signal }) => getJson<{ email: string; expires_at: string }>(`/api/invites/${encodeURIComponent(token)}`, signal),
    retry: false,
  });
  const [password, setPassword] = useState("");
  const [again, setAgain] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const tooShort = password.length > 0 && password.length < MIN;
  const mismatch = again.length > 0 && again !== password;

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await apiFetch("/api/invites/accept", { method: "POST", body: { token, password } });
      router.replace("/enrol");
    } catch (err) {
      setError(errorText(err, "Could not create the account."));
      setBusy(false);
    }
  }

  if (invite.isError) {
    return (
      <AuthCard title="Invite not valid">
        <Alert>{errorText(invite.error, "This invite link is not valid any more. Ask for a new one.")}</Alert>
      </AuthCard>
    );
  }
  return (
    <AuthCard
      title="Create your account"
      intro={invite.data ? <>You were invited as <strong className="text-fg">{invite.data.email}</strong>.</> : "Checking your invite"}
    >
      <form onSubmit={submit} className="flex flex-col gap-5">
        {error ? <Alert>{error}</Alert> : null}
        <Field
          id="password"
          label="Password"
          hint="Mandatory"
          type="password"
          autoComplete="new-password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          error={tooShort ? `Use at least ${MIN} characters.` : null}
          help={`At least ${MIN} characters. A few random words work well.`}
        />
        <Field
          id="again"
          label="Password again"
          hint="Mandatory"
          type="password"
          autoComplete="new-password"
          value={again}
          onChange={(e) => setAgain(e.target.value)}
          error={mismatch ? "The two passwords differ." : null}
        />
        <Button type="submit" full disabled={busy || !invite.data || password.length < MIN || again !== password}>
          {busy ? "Creating" : "Continue"}
        </Button>
      </form>
    </AuthCard>
  );
}
