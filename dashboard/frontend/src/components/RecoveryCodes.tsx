"use client";

import { useState } from "react";

import { Button } from "./ui";

function asText(codes: string[], email?: string): string {
  const head = ["binary-signals dashboard: recovery codes", email ? `Account: ${email}` : null, ""];
  const tail = ["", "Each code works once. Keep them somewhere safe, away from your phone."];
  return [...head.filter((l) => l !== null), ...codes, ...tail].join("\n");
}

/** The recovery codes, shown once, with download and copy. */
export function RecoveryCodes({ codes, email }: { codes: string[]; email?: string }) {
  const [copied, setCopied] = useState(false);

  function download() {
    const url = URL.createObjectURL(new Blob([asText(codes, email)], { type: "text/plain" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = "binary-signals-recovery-codes.txt";
    a.click();
    URL.revokeObjectURL(url);
  }

  async function copy() {
    await navigator.clipboard.writeText(codes.join("\n"));
    setCopied(true);
  }

  return (
    <div className="flex flex-col gap-3">
      <ul className="grid grid-cols-2 gap-2 rounded-md border border-border bg-sunken p-4 font-mono text-p1">
        {codes.map((c) => (
          <li key={c}>{c}</li>
        ))}
      </ul>
      <div className="flex flex-wrap gap-2">
        <Button variant="secondary" onClick={download}>
          Download .txt
        </Button>
        <Button variant="secondary" onClick={copy}>
          {copied ? "Copied" : "Copy"}
        </Button>
      </div>
    </div>
  );
}
