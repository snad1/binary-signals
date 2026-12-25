"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useState, useSyncExternalStore } from "react";

import { ApiError, getJson, type PoAccount, type Summary } from "@/lib/api";
import { dateTime } from "@/lib/format";
import { browserTimeZone, presetRange, rangeQuery } from "@/lib/range";

import { useMe } from "./AuthGate";
import { RangePicker, type RangeState } from "./RangePicker";
import { SummaryView } from "./SummaryView";

const noop = () => () => {};
export const NO_ACCOUNTS = "Add a Pocket Option account to see its bot figures here.";

function errorText(err: unknown): string {
  if (err instanceof ApiError && err.status === 403) return NO_ACCOUNTS;
  if (err instanceof ApiError && err.status === 422) return "Check the dates: From must be before To.";
  if (err instanceof ApiError && err.status === 503) return "The bot data is not readable right now. See Health.";
  return "Could not load the numbers. See Health for what is down.";
}

/** `/api/summary` for a range and, once the caller has accounts, one PO account (Epic 8 phase B). */
export function summaryUrl(range: string, accountId: number | null): string {
  if (accountId === null) return `/api/summary${range}`;
  return `/api/summary${range}${range ? "&" : "?"}account_id=${accountId}`;
}

/** Overview: one PO account's bot figures for a date range. The owner picks any account, a user their own; the
 *  backend scopes the figures the same way. */
export function OverviewClient() {
  const me = useMe();
  const isOwner = me.data?.role === "owner";
  // The browser zone is only known on the client; the server render uses UTC and the client swaps it in.
  const localTz = useSyncExternalStore(noop, browserTimeZone, () => "UTC");
  const [range, setRange] = useState<Omit<RangeState, "tz"> & { tz: string | null }>({
    preset: "today",
    tz: null,
    customFrom: "",
    customTo: "",
  });
  const [accountId, setAccountId] = useState<number | null>(null);
  const tz = range.tz ?? localTz;

  const accounts = useQuery({
    queryKey: ["overview-accounts"],
    queryFn: ({ signal }) => getJson<PoAccount[]>("/api/po-accounts", signal),
    enabled: Boolean(me.data),
  });
  const list = accounts.data ?? [];
  const chosen = list.find((a) => a.id === accountId) ?? list[0] ?? null;
  const chosenId = chosen ? chosen.id : null;

  const query = useQuery({
    queryKey: ["summary", chosenId, range.preset, tz, range.customFrom, range.customTo],
    queryFn: ({ signal }) => {
      const r = presetRange(range.preset, Date.now(), tz, { from: range.customFrom, to: range.customTo });
      return getJson<Summary>(summaryUrl(rangeQuery(r), chosenId), signal);
    },
    refetchInterval: 60_000,
    placeholderData: keepPreviousData,
    enabled: accounts.isSuccess && (chosen !== null || isOwner),
  });

  if (accounts.isSuccess && list.length === 0 && !isOwner)
    return (
      <div role="alert" className="rounded-md border border-warning-strong bg-warning-bg px-4 py-3 text-p1 text-warning">
        {NO_ACCOUNTS}
      </div>
    );

  return (
    <div className="flex flex-col gap-5">
      {list.length ? (
        <div className="flex flex-col gap-1.5">
          <label htmlFor="overview-account" className="text-p3 text-fg">
            Account
          </label>
          <select
            id="overview-account"
            value={chosenId ?? ""}
            onChange={(e) => setAccountId(Number(e.target.value))}
            className="h-11 w-fit min-w-64 rounded-md border border-border bg-sunken px-3 text-p1 text-fg"
          >
            {list.map((a) => (
              <option key={a.id} value={a.id}>
                {`${a.label} (${a.kind.toUpperCase()}${isOwner ? `, ${a.user_email}` : ""})`}
              </option>
            ))}
          </select>
        </div>
      ) : null}
      <RangePicker value={{ ...range, tz }} localTz={localTz} onChange={(next) => setRange(next)} />
      {query.isError ? (
        <div role="alert" className="rounded-md border border-danger-strong bg-danger-bg px-4 py-3 text-p1 text-danger">
          {errorText(query.error)}
        </div>
      ) : null}
      {query.data ? (
        <div className={query.isFetching ? "opacity-80 transition-opacity" : undefined}>
          {query.data.epoch ? (
            <p className="mb-3 text-p2 text-muted" data-testid="overview-fresh">
              {`Since the fresh start of ${dateTime(query.data.epoch.started_at, "UTC")} UTC${query.data.epoch.label ? ` (${query.data.epoch.label})` : ""}. Older ladders are on Analytics under an archive period.`}
            </p>
          ) : null}
          <SummaryView data={query.data} tz={tz} />
        </div>
      ) : query.isPending && query.fetchStatus !== "idle" ? (
        <p className="rounded-md border border-border-subtle bg-surface p-4 text-p1 text-muted">Loading the numbers</p>
      ) : null}
    </div>
  );
}
