import type { ButtonHTMLAttributes, InputHTMLAttributes, ReactNode } from "react";

export type Tone = "primary" | "success" | "danger" | "warning" | "neutral";

const TAG: Record<Tone, string> = {
  primary: "bg-primary-9 text-primary-3 border-primary-8",
  success: "bg-success-bg text-success border-success-strong",
  danger: "bg-danger-bg text-danger border-danger-strong",
  warning: "bg-warning-bg text-warning border-warning-strong",
  neutral: "bg-surface text-muted border-border",
};

export function Tag({ tone = "neutral", children }: { tone?: Tone; children: ReactNode }) {
  return (
    <span className={`inline-flex items-center rounded-sm border px-2 py-0.5 text-p2 font-semibold ${TAG[tone]}`}>
      {children}
    </span>
  );
}

const VALUE: Record<Tone, string> = {
  primary: "text-primary",
  success: "text-success",
  danger: "text-danger",
  warning: "text-warning",
  neutral: "text-fg",
};

/** One number on a card: label, big value, optional hint line. */
export function StatCard({
  label,
  value,
  hint,
  tone = "neutral",
}: {
  label: string;
  value: ReactNode;
  hint?: ReactNode;
  tone?: Tone;
}) {
  return (
    <div className="rounded-md border border-border-subtle bg-surface p-4 shadow-soft">
      <div className="text-p2 font-semibold uppercase tracking-wide text-muted">{label}</div>
      <div className={`mt-1 text-h3 font-bold ${VALUE[tone]}`}>{value}</div>
      {hint ? <div className="mt-1 text-p2 text-muted">{hint}</div> : null}
    </div>
  );
}

export function Panel({ title, children, actions }: { title: string; children: ReactNode; actions?: ReactNode }) {
  return (
    <section className="rounded-md border border-border-subtle bg-surface shadow-soft">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-subtle px-4 py-3">
        <h2 className="text-p3 font-semibold">{title}</h2>
        {actions}
      </div>
      <div className="p-4">{children}</div>
    </section>
  );
}

type ButtonVariant = "primary" | "secondary" | "danger" | "ghost";

const BUTTON: Record<ButtonVariant, string> = {
  primary: "bg-primary text-page hover:bg-primary-hover active:bg-primary-pressed",
  secondary: "border border-border bg-surface-raised text-fg hover:border-primary-4",
  danger: "border border-danger-strong bg-danger-bg text-danger hover:bg-danger-strong hover:text-white",
  ghost: "text-primary-3 hover:text-primary-2 underline-offset-2 hover:underline",
};

/** Figma button: 40 px high, small radius, semibold label; disabled state greys out. */
export function Button({
  variant = "primary",
  full = false,
  className = "",
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: ButtonVariant; full?: boolean }) {
  const size = variant === "ghost" ? "h-auto px-0" : "h-10 px-4";
  return (
    <button
      type="button"
      {...props}
      className={
        `inline-flex items-center justify-center gap-2 rounded-sm text-p1 font-semibold transition-colors ` +
        `disabled:cursor-not-allowed disabled:opacity-50 ${size} ${BUTTON[variant]} ${full ? "w-full" : ""} ${className}`
      }
    />
  );
}

/**
 * Labelled input after the Figma "Inputs" sheet: label on the left, hint ("Mandatory") on the right, rounded
 * field with a blue focus ring, optional trailing control (e.g. show password) and a helper line below.
 */
export function Field({
  label,
  hint,
  help,
  error,
  trailing,
  id,
  ...input
}: InputHTMLAttributes<HTMLInputElement> & {
  label: string;
  id: string;
  hint?: string;
  help?: ReactNode;
  error?: string | null;
  trailing?: ReactNode;
}) {
  return (
    <div className="flex flex-col gap-1.5">
      <div className="flex items-baseline justify-between">
        <label htmlFor={id} className="text-p3 text-fg">
          {label}
        </label>
        {hint ? <span className="text-p2 text-subtle">{hint}</span> : null}
      </div>
      <div
        className={
          "flex h-11 items-center rounded-md border bg-sunken px-3 transition-colors focus-within:border-primary " +
          "focus-within:ring-2 focus-within:ring-primary/30 " +
          (error ? "border-danger-strong" : "border-border")
        }
      >
        <input
          id={id}
          {...input}
          aria-invalid={error ? true : undefined}
          // the wrapper draws the focus ring, so the global :focus-visible outline would double it
          style={{ outline: "none" }}
          className="h-full min-w-0 flex-1 bg-transparent text-p1 text-fg placeholder:text-subtle"
        />
        {trailing}
      </div>
      {error ? <p className="text-p2 text-danger">{error}</p> : help ? <div className="text-p2 text-subtle">{help}</div> : null}
    </div>
  );
}

export function Alert({ tone = "danger", children }: { tone?: "danger" | "warning" | "success"; children: ReactNode }) {
  const cls = {
    danger: "border-danger-strong bg-danger-bg text-danger",
    warning: "border-warning-strong bg-warning-bg text-warning",
    success: "border-success-strong bg-success-bg text-success",
  }[tone];
  return (
    <div role={tone === "danger" ? "alert" : "status"} className={`rounded-md border px-3 py-2 text-p1 ${cls}`}>
      {children}
    </div>
  );
}

/** The Figma login card on the dark theme: raised surface, generous padding, H2 title. */
export function AuthCard({ title, intro, children }: { title: string; intro?: ReactNode; children: ReactNode }) {
  return (
    <section className="w-full max-w-md rounded-lg border border-border-subtle bg-surface p-7 shadow-soft-lg">
      <h1 className="text-h2 font-bold">{title}</h1>
      {intro ? <div className="mt-2 text-p1 text-muted">{intro}</div> : null}
      <div className="mt-6 flex flex-col gap-5">{children}</div>
    </section>
  );
}
