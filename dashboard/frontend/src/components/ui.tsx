import type { ReactNode } from "react";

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

export function Panel({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="rounded-md border border-border-subtle bg-surface shadow-soft">
      <h2 className="border-b border-border-subtle px-4 py-3 text-p3 font-semibold">{title}</h2>
      <div className="p-4">{children}</div>
    </section>
  );
}
