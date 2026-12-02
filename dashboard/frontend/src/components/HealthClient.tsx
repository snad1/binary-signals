"use client";

import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";

import { getJson, type Health, type SourceHealth } from "@/lib/api";

import { Panel, Tag } from "./ui";

const METHOD: Record<string, string> = {
  sqlite_ro: "read-only SQLite backup",
  file_copy: "file copy (read-only open failed)",
};

const ERROR: Record<string, string> = {
  missing: "file not found",
  sqlite_ro_failed: "read-only open failed",
  file_copy_failed: "could not copy the file",
};

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex items-center justify-between gap-4 border-b border-border-subtle py-2 text-p1 last:border-0">
      <span className="text-muted">{label}</span>
      <span className="text-right">{children}</span>
    </div>
  );
}

function SourceCard({ title, s }: { title: string; s: SourceHealth }) {
  return (
    <Panel title={title}>
      <Row label="Status">
        {s.readable ? (
          <Tag tone={s.stale ? "warning" : "success"}>{s.stale ? "Readable (stale copy)" : "Readable"}</Tag>
        ) : (
          <Tag tone="danger">Not readable</Tag>
        )}
      </Row>
      <Row label="File">
        <code className="text-p2">{s.source}</code>
      </Row>
      <Row label="Copied with">{s.method ? (METHOD[s.method] ?? s.method) : "-"}</Row>
      <Row label="Copy age">{s.age_s === null ? "-" : `${Math.round(s.age_s)} s`}</Row>
      {s.error ? <Row label="Last problem">{ERROR[s.error] ?? s.error}</Row> : null}
    </Panel>
  );
}

export function HealthClient() {
  const q = useQuery({
    queryKey: ["health"],
    queryFn: ({ signal }) => getJson<Health>("/api/health", signal),
    refetchInterval: 30_000,
  });
  if (q.isError) {
    return (
      <div role="alert" className="rounded-md border border-danger-strong bg-danger-bg px-4 py-3 text-p1 text-danger">
        The dashboard API is not answering.
      </div>
    );
  }
  if (!q.data) {
    return <p className="rounded-md border border-border-subtle bg-surface p-4 text-p1 text-muted">Checking health</p>;
  }
  const h = q.data;
  const pg = h.postgres;
  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-2">
        <Tag tone={h.status === "ok" ? "success" : "warning"}>{h.status === "ok" ? "All good" : "Degraded"}</Tag>
        <Tag tone="neutral">API v{h.version}</Tag>
        <Tag tone="neutral">{h.env}</Tag>
        {h.halted ? <Tag tone="danger">Bot HALTED</Tag> : null}
      </div>
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
        <SourceCard title="Pocket Option bot data" s={h.po_demo} />
        <SourceCard title="Signal recorder data" s={h.signals} />
        <Panel title="Dashboard database">
          <Row label="Status">
            {!pg.configured ? (
              <Tag tone="neutral">Not configured</Tag>
            ) : pg.reachable ? (
              <Tag tone="success">Reachable</Tag>
            ) : (
              <Tag tone="danger">Unreachable</Tag>
            )}
          </Row>
          <Row label="Migration">{pg.migration ?? "-"}</Row>
        </Panel>
      </div>
    </div>
  );
}
