"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useState, useSyncExternalStore } from "react";

import { ApiError, getJson, type Summary } from "@/lib/api";
import { browserTimeZone, presetRange, rangeQuery } from "@/lib/range";

import { RangePicker, type RangeState } from "./RangePicker";
import { SummaryView } from "./SummaryView";

const noop = () => () => {};

function errorText(err: unknown): string {
  if (err instanceof ApiError && err.status === 403)
    return "The demo bot figures are for the owner only until you have your own Pocket Option accounts.";
  if (err instanceof ApiError && err.status === 422) return "Check the dates: From must be before To.";
  if (err instanceof ApiError && err.status === 503) return "The bot data is not readable right now. See Health.";
  return "Could not load the numbers. See Health for what is down.";
}

export function OverviewClient() {
  // The browser zone is only known on the client; the server render uses UTC and the client swaps it in.
  const localTz = useSyncExternalStore(noop, browserTimeZone, () => "UTC");
  const [range, setRange] = useState<Omit<RangeState, "tz"> & { tz: string | null }>({
    preset: "today",
    tz: null,
    customFrom: "",
    customTo: "",
  });
  const tz = range.tz ?? localTz;

  const query = useQuery({
    queryKey: ["summary", range.preset, tz, range.customFrom, range.customTo],
    queryFn: ({ signal }) => {
      const r = presetRange(range.preset, Date.now(), tz, { from: range.customFrom, to: range.customTo });
      return getJson<Summary>(`/api/summary${rangeQuery(r)}`, signal);
    },
    refetchInterval: 60_000,
    placeholderData: keepPreviousData,
  });

  return (
    <div className="flex flex-col gap-5">
      <RangePicker value={{ ...range, tz }} localTz={localTz} onChange={(next) => setRange(next)} />
      {query.isError ? (
        <div role="alert" className="rounded-md border border-danger-strong bg-danger-bg px-4 py-3 text-p1 text-danger">
          {errorText(query.error)}
        </div>
      ) : null}
      {query.data ? (
        <div className={query.isFetching ? "opacity-80 transition-opacity" : undefined}>
          <SummaryView data={query.data} tz={tz} />
        </div>
      ) : query.isPending ? (
        <p className="rounded-md border border-border-subtle bg-surface p-4 text-p1 text-muted">Loading the numbers</p>
      ) : null}
    </div>
  );
}
