"use client";

import { useState, type ReactNode } from "react";

import { IconWarning } from "./icons";
import { Button, Field } from "./ui";

/** Modal after the step-up dialog's look. With `typeToConfirm`, the confirm button waits for that exact text. */
export function ConfirmDialog({
  title,
  children,
  confirmLabel,
  danger = false,
  typeToConfirm,
  onConfirm,
  onCancel,
}: {
  title: string;
  children: ReactNode;
  confirmLabel: string;
  danger?: boolean;
  typeToConfirm?: string;
  onConfirm: (typed: string) => void;
  onCancel: () => void;
}) {
  const [typed, setTyped] = useState("");
  const ready = typeToConfirm === undefined || typed.trim() === typeToConfirm;
  return (
    <div className="fixed inset-0 z-40 flex items-center justify-center bg-black/70 p-4">
      <form
        role="dialog"
        aria-modal="true"
        aria-labelledby="confirm-title"
        onSubmit={(e) => {
          e.preventDefault();
          if (ready) onConfirm(typed.trim());
        }}
        onKeyDown={(e) => e.key === "Escape" && onCancel()}
        className="flex w-full max-w-md flex-col gap-4 rounded-lg border border-border-subtle bg-surface p-6 shadow-soft-lg"
      >
        <div className={`flex items-center gap-2 ${danger ? "text-danger" : "text-warning"}`}>
          <IconWarning width={20} height={20} />
          <h2 id="confirm-title" className="text-h4 font-semibold text-fg">
            {title}
          </h2>
        </div>
        <div className="text-p1 text-muted">{children}</div>
        {typeToConfirm !== undefined ? (
          <Field
            id="confirm-typed"
            label={`Type "${typeToConfirm}" to confirm`}
            autoFocus
            autoComplete="off"
            value={typed}
            onChange={(e) => setTyped(e.target.value)}
          />
        ) : null}
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={onCancel}>
            Cancel
          </Button>
          <Button type="submit" variant={danger ? "danger" : "primary"} disabled={!ready}>
            {confirmLabel}
          </Button>
        </div>
      </form>
    </div>
  );
}

export function Switch({ on, label, disabled, title, onChange }: { on: boolean; label: string; disabled?: boolean; title?: string; onChange: () => void }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={on}
      aria-label={label}
      title={title}
      disabled={disabled}
      onClick={onChange}
      className={
        "relative inline-flex h-6 w-11 shrink-0 items-center rounded-full border transition-colors disabled:cursor-not-allowed disabled:opacity-50 " +
        (on ? "border-primary bg-primary" : "border-border bg-sunken")
      }
    >
      <span className={`inline-block h-4 w-4 rounded-full bg-white shadow transition-transform ${on ? "translate-x-6" : "translate-x-1"}`} />
    </button>
  );
}
