"use client";

import { PRESETS, type Preset } from "@/lib/range";

export interface RangeState {
  preset: Preset;
  tz: string;
  customFrom: string;
  customTo: string;
}

const segment = "h-9 rounded-sm px-3 text-p1 font-semibold transition-colors border";
const on = "border-primary bg-primary text-page hover:bg-primary-hover active:bg-primary-pressed";
const off = "border-border bg-transparent text-fg hover:bg-surface";
const field =
  "h-9 rounded-sm border border-border bg-sunken px-3 text-p1 text-fg focus:border-primary focus:outline-none";

/** Range presets, a time-zone switch (browser zone or UTC) and custom from/to date-times. */
export function RangePicker({
  value,
  localTz,
  onChange,
}: {
  value: RangeState;
  localTz: string;
  onChange: (next: RangeState) => void;
}) {
  const set = (patch: Partial<RangeState>) => onChange({ ...value, ...patch });
  return (
    <div className="flex flex-wrap items-end gap-3">
      <div role="group" aria-label="Date range" className="flex flex-wrap gap-2">
        {PRESETS.map((p) => (
          <button
            key={p.id}
            type="button"
            aria-pressed={value.preset === p.id}
            className={`${segment} ${value.preset === p.id ? on : off}`}
            onClick={() => set({ preset: p.id })}
          >
            {p.label}
          </button>
        ))}
      </div>
      <label className="flex flex-col gap-1 text-p2 text-muted">
        Time zone
        <select className={field} value={value.tz} onChange={(e) => set({ tz: e.target.value })}>
          <option value={localTz}>{localTz} (this browser)</option>
          {localTz !== "UTC" ? <option value="UTC">UTC (like the 07:00 report)</option> : null}
        </select>
      </label>
      {value.preset === "custom" ? (
        <>
          <label className="flex flex-col gap-1 text-p2 text-muted">
            From
            <input
              type="datetime-local"
              className={field}
              value={value.customFrom}
              onChange={(e) => set({ customFrom: e.target.value })}
            />
          </label>
          <label className="flex flex-col gap-1 text-p2 text-muted">
            To
            <input
              type="datetime-local"
              className={field}
              value={value.customTo}
              onChange={(e) => set({ customTo: e.target.value })}
            />
          </label>
        </>
      ) : null}
    </div>
  );
}
