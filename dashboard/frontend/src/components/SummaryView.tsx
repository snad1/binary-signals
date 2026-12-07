import type { FirstEntry, Summary } from "@/lib/api";
import { dateTime, level, money as fmtMoney, pct, signedMoney as fmtSigned, tone } from "@/lib/format";

import { Panel, StatCard, Tag } from "./ui";

const VERDICT: Record<NonNullable<FirstEntry["verdict"]>, { text: string; tone: "success" | "danger" | "neutral" }> = {
  above: { text: "above break-even", tone: "success" },
  below: { text: "below break-even", tone: "danger" },
  not_significant: { text: "not clearly different from break-even", tone: "neutral" },
};

function firstEntryText(fe: FirstEntry): string {
  if (!fe.n) return "-";
  return `${pct(fe.rate)} of ${fe.n}`;
}

const th = "px-3 py-2 text-left text-p2 font-semibold uppercase tracking-wide text-muted";
const td = "px-3 py-2 text-p1";
const num = `${td} text-right tabular-nums`;

/** The numbers of /api/summary as cards and tables, with the 07:00 report's wording. `dayZone` names the zone the
 *  per-day rows were cut in (the Overview's summary is always UTC; Analytics can use the browser zone). */
export function SummaryView({
  data,
  tz,
  dayZone = "UTC",
  unit = "$",
}: {
  data: Summary;
  tz: string;
  dayZone?: string;
  unit?: string;
}) {
  const money = (x: number | null | undefined) => fmtMoney(x, unit);
  const signedMoney = (x: number | null | undefined) => fmtSigned(x, unit);
  const { balance, ladders, first_entry: fe } = data;
  const verdict = fe.verdict ? VERDICT[fe.verdict] : null;
  return (
    <div className="flex flex-col gap-5">
      {data.halted ? (
        <div role="alert" className="rounded-md border border-danger-strong bg-danger-bg px-4 py-3 text-p1 text-danger">
          HALTED: the bot found data/HALT and refuses to run.
        </div>
      ) : null}

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <StatCard
          label="Balance"
          value={money(balance.end)}
          hint={balance.start === null ? "no orders in this range" : `from ${money(balance.start)} at start`}
        />
        <StatCard
          label="Profit / loss"
          value={signedMoney(balance.pnl)}
          tone={tone(balance.pnl)}
          hint={balance.pnl_pct === null ? undefined : `${balance.pnl_pct > 0 ? "+" : ""}${pct(balance.pnl_pct, 1)}`}
        />
        <StatCard
          label="Ladders finished"
          value={ladders.finished}
          hint={`${ladders.won} won, ${ladders.full_loss} lost all the way, ${ladders.stopped_early} stopped early (${signedMoney(ladders.stopped_early_pnl)})`}
        />
        <StatCard
          label="First entry right"
          value={firstEntryText(fe)}
          tone={verdict?.tone ?? "neutral"}
          hint={fe.break_even === null ? undefined : `break-even ${pct(fe.break_even)}${verdict ? `, ${verdict.text}` : ""}`}
        />
        <StatCard
          label="Deepest Martingale"
          value={level(data.deepest.level)}
          hint={data.deepest.level === null ? undefined : `${data.deepest.count}x`}
        />
        <StatCard label="Biggest stake" value={money(data.biggest_stake)} />
        <StatCard label="Most in one ladder" value={money(data.most_in_one_ladder)} />
        <StatCard
          label="Biggest drop"
          value={data.biggest_drop ? `-${money(data.biggest_drop)}` : money(0)}
          tone={data.biggest_drop ? "danger" : "neutral"}
          hint={`most at risk at once ${money(data.peak_at_risk)}`}
        />
      </div>

      <div className="grid grid-cols-1 gap-4 xl:grid-cols-3">
        <Panel title="Won at">
          {data.wins_per_level.length ? (
            <div className="flex flex-wrap gap-2">
              {data.wins_per_level.map((w) => (
                <Tag key={w.level} tone={w.level === 0 ? "success" : "primary"}>
                  {w.label} {w.count}
                </Tag>
              ))}
            </div>
          ) : (
            <p className="text-p1 text-muted">No won ladders in this range.</p>
          )}
        </Panel>
        <div className="xl:col-span-2">
          <Panel title={`Per day (${dayZone})`}>
            {data.per_day.length ? (
              <table className="w-full">
                <thead>
                  <tr className="border-b border-border-subtle">
                    <th className={th}>Day</th>
                    <th className={`${th} text-right`}>Ladders</th>
                    <th className={`${th} text-right`}>P&amp;L</th>
                  </tr>
                </thead>
                <tbody>
                  {data.per_day.map((d) => (
                    <tr key={d.date} className="border-b border-border-subtle last:border-0">
                      <td className={td}>{d.date}</td>
                      <td className={num}>{d.ladders}</td>
                      <td className={`${num} ${d.pnl < 0 ? "text-danger" : d.pnl > 0 ? "text-success" : ""}`}>
                        {signedMoney(d.pnl)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : (
              <p className="text-p1 text-muted">No finished ladders in this range.</p>
            )}
          </Panel>
        </div>
      </div>

      <Panel title="Per source">
        {data.channels.length ? (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[760px]">
              <thead>
                <tr className="border-b border-border-subtle">
                  <th className={th}>Channel</th>
                  <th className={`${th} text-right`}>Signals</th>
                  <th className={`${th} text-right`}>Finished</th>
                  <th className={`${th} text-right`}>Won</th>
                  <th className={`${th} text-right`}>Lost all</th>
                  <th className={`${th} text-right`}>P&amp;L</th>
                  <th className={`${th} text-right`}>Deepest</th>
                  <th className={`${th} text-right`}>First entry</th>
                  <th className={`${th} text-right`}>Skipped late</th>
                  <th className={`${th} text-right`}>Not on PO</th>
                </tr>
              </thead>
              <tbody>
                {data.channels.map((c) => (
                  <tr key={c.name} className="border-b border-border-subtle last:border-0">
                    <td className={`${td} font-semibold`}>{c.name}</td>
                    <td className={num}>{c.signals}</td>
                    <td className={num}>{c.finished}</td>
                    <td className={num}>{c.won}</td>
                    <td className={num}>{c.full_loss}</td>
                    <td className={`${num} ${c.pnl < 0 ? "text-danger" : c.pnl > 0 ? "text-success" : ""}`}>
                      {signedMoney(c.pnl)}
                    </td>
                    <td className={num}>{level(c.deepest_level)}</td>
                    <td className={num}>{firstEntryText(c.first_entry)}</td>
                    <td className={num}>{c.skipped_late}</td>
                    <td className={num}>{c.skipped_no_equivalent}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="text-p1 text-muted">No signals in this range.</p>
        )}
      </Panel>

      <p className="text-p2 text-muted">
        {data.signals} signals in range. Data as of {dateTime(data.data_as_of, tz)} (copied from the bot at most once a
        minute).
      </p>
    </div>
  );
}
