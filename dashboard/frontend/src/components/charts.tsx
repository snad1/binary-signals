/**
 * Small dependency-free charts for the Analytics page: a balance line with drawdown shading (SVG) and bar charts
 * built from plain elements. No chart library: the page needs five simple shapes, these render in tests (jsdom has
 * no layout, which most chart libraries need), and they add nothing to the shared bundle.
 */
import type { RateRow } from "@/lib/api";
import { money, pct, signedMoney } from "@/lib/format";

export interface CurvePoint {
  t: number | null;
  balance: number;
  peak: number;
}

const W = 800;
const H = 220;

/** Balance after each settled order, the running peak dashed, and the gap between them (drawdown) shaded red. */
export function BalanceChart({ points, label, unit = "$" }: { points: CurvePoint[]; label: string; unit?: string }) {
  if (points.length < 2) return <p className="text-p1 text-muted">Not enough settled orders for a curve.</p>;
  const lo = Math.min(...points.map((p) => p.balance));
  const hi = Math.max(...points.map((p) => p.peak));
  const span = hi - lo || 1;
  const x = (i: number) => (i / (points.length - 1)) * W;
  const y = (v: number) => H - ((v - lo) / span) * (H - 8) - 4;
  const line = points.map((p, i) => `${x(i).toFixed(1)},${y(p.balance).toFixed(1)}`).join(" ");
  const peak = points.map((p, i) => `${x(i).toFixed(1)},${y(p.peak).toFixed(1)}`).join(" ");
  const back = points
    .map((p, i) => `${x(i).toFixed(1)},${y(p.balance).toFixed(1)}`)
    .reverse()
    .join(" ");
  return (
    <figure className="flex flex-col gap-1">
      <div className="flex justify-between text-p2 text-muted">
        <span>high {money(hi, unit)}</span>
        <span>low {money(lo, unit)}</span>
      </div>
      <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" role="img" aria-label={label} className="h-56 w-full">
        <polygon data-testid="drawdown" points={`${peak} ${back}`} className="fill-danger/25" />
        <polyline points={peak} fill="none" strokeDasharray="4 4" className="stroke-muted" strokeWidth={1} />
        <polyline points={line} fill="none" className="stroke-primary" strokeWidth={2} vectorEffect="non-scaling-stroke" />
      </svg>
      <figcaption className="text-p2 text-muted">{label}</figcaption>
    </figure>
  );
}

export interface Bar {
  label: string;
  value: number;
  hint?: string;
}

/** Vertical bars around a zero line; money values coloured by sign. */
export function Bars({
  bars,
  label,
  format = signedMoney,
  signed = true,
}: {
  bars: Bar[];
  label: string;
  format?: (v: number) => string;
  signed?: boolean;
}) {
  if (!bars.length) return <p className="text-p1 text-muted">Nothing in this range.</p>;
  const max = Math.max(...bars.map((b) => Math.abs(b.value)), 1e-9);
  const hasNeg = signed && bars.some((b) => b.value < 0);
  return (
    <figure className="flex flex-col gap-2">
      <div role="img" aria-label={label} className="flex h-48 items-stretch gap-1 overflow-x-auto">
        {bars.map((b) => {
          const h = `${(Math.abs(b.value) / max) * 100}%`;
          const neg = b.value < 0;
          return (
            <div
              key={b.label}
              data-testid="bar"
              title={`${b.label}: ${format(b.value)}${b.hint ? ` (${b.hint})` : ""}`}
              className="flex min-w-3 flex-1 flex-col"
            >
              <div className={`flex flex-col justify-end ${hasNeg ? "h-1/2" : "h-full"}`}>
                {!neg ? (
                  <div className={`rounded-t-sm ${signed ? "bg-success" : "bg-primary"}`} style={{ height: h }} />
                ) : null}
              </div>
              {hasNeg ? (
                <div className="flex h-1/2 flex-col justify-start border-t border-border">
                  {neg ? <div className="rounded-b-sm bg-danger" style={{ height: h }} /> : null}
                </div>
              ) : null}
            </div>
          );
        })}
      </div>
      <div className="flex gap-1 overflow-x-auto text-p4 text-muted">
        {bars.map((b) => (
          <span key={b.label} className="min-w-3 flex-1 truncate text-center">
            {b.label}
          </span>
        ))}
      </div>
      <figcaption className="text-p2 text-muted">{label}</figcaption>
    </figure>
  );
}

/** Horizontal money bars (best on top), for P&L by asset or channel. */
export function HBars({ bars, label, unit = "$" }: { bars: Bar[]; label: string; unit?: string }) {
  if (!bars.length) return <p className="text-p1 text-muted">Nothing in this range.</p>;
  const max = Math.max(...bars.map((b) => Math.abs(b.value)), 1e-9);
  return (
    <figure className="flex flex-col gap-1.5" role="img" aria-label={label}>
      {bars.map((b) => {
        const w = `${(Math.abs(b.value) / max) * 50}%`;
        return (
          <div key={b.label} data-testid="hbar" className="grid grid-cols-[9rem_1fr_6rem] items-center gap-2 text-p2">
            <span className="truncate text-fg" title={b.label}>
              {b.label}
            </span>
            <div className="relative h-3">
              <div className="absolute inset-y-0 left-1/2 w-px bg-border" />
              <div
                className={`absolute inset-y-0 rounded-sm ${b.value < 0 ? "right-1/2 bg-danger" : "left-1/2 bg-success"}`}
                style={{ width: w }}
              />
            </div>
            <span className={`text-right tabular-nums ${b.value < 0 ? "text-danger" : "text-success"}`}>
              {signedMoney(b.value, unit)}
            </span>
          </div>
        );
      })}
      <figcaption className="text-p2 text-muted">{label}</figcaption>
    </figure>
  );
}

/** Win rate per split with its 95% interval as a whisker and the break-even as a tick; small samples greyed. */
export function RateBars({ rows, label }: { rows: RateRow[]; label: string }) {
  if (!rows.length) return <p className="text-p1 text-muted">No first entries in this range.</p>;
  return (
    <figure className="flex flex-col gap-1.5" role="img" aria-label={label}>
      {rows.map((r) => (
        <div
          key={r.key}
          data-testid="rate"
          className={`grid grid-cols-[7rem_1fr_7rem] items-center gap-2 text-p2 ${r.small ? "opacity-50" : ""}`}
          title={`${r.label}: ${r.wins}/${r.n} = ${pct(r.rate)} (95% ${pct(r.ci_low)}-${pct(r.ci_high)})`}
        >
          <span className="truncate text-fg">{r.label}</span>
          <div className="relative h-3 rounded-sm bg-sunken">
            <div className="absolute inset-y-0 left-0 rounded-sm bg-primary/70" style={{ width: pct(r.rate ?? 0, 1) }} />
            {r.ci_low !== null && r.ci_high !== null ? (
              <div
                className="absolute top-1/2 h-px bg-fg"
                style={{ left: pct(r.ci_low, 1), width: pct(r.ci_high - r.ci_low, 1) }}
              />
            ) : null}
            {r.break_even !== null ? (
              <div className="absolute -inset-y-0.5 w-0.5 bg-warning" style={{ left: pct(r.break_even, 1) }} />
            ) : null}
          </div>
          <span className="text-right tabular-nums text-muted">
            {pct(r.rate)} of {r.n}
          </span>
        </div>
      ))}
      <figcaption className="text-p2 text-muted">{label}</figcaption>
    </figure>
  );
}
