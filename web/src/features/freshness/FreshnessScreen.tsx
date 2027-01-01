import type { ReactNode } from "react";
import { DataTable, type Column } from "../../app/DataTable";
import { EmptyState } from "../../app/EmptyState";
import { ErrorNotice } from "../../app/ErrorNotice";
import { useApi } from "../../app/useApi";
import { formatTimestamp } from "../runs/format";

/** dbt source freshness vocabulary — Pass/Warn/Error, distinct from run chips. */
export type FreshnessStatus = "Pass" | "Warn" | "Error";

export interface FreshnessThreshold {
  count: number;
  period: "minute" | "hour" | "day";
}

export interface FreshnessEntry {
  /** dbt freshness results carry unique_id; some shapes also carry name. */
  name?: string;
  unique_id?: string;
  status: FreshnessStatus;
  max_loaded_at: string | null;
  /** Recorded age in seconds; computed from max_loaded_at when absent. */
  age?: number | null;
  /** dbt (incl. dbt-oss) nests the configured thresholds under `criteria`. */
  criteria?: {
    warn_after?: FreshnessThreshold | null;
    error_after?: FreshnessThreshold | null;
  } | null;
}

interface FreshnessResponse {
  produced_at: string | null;
  results: FreshnessEntry[] | null;
}

const STATUS_CLASSES: Record<FreshnessStatus, string> = {
  Pass: "bg-green-100 text-green-700 ring-green-300",
  Warn: "bg-amber-100 text-amber-700 ring-amber-300",
  Error: "bg-red-100 text-red-700 ring-red-300",
};

export function FreshnessChip({ status }: { status: FreshnessStatus }) {
  return (
    <span
      className={`inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium ring-1 ring-inset ${STATUS_CLASSES[status]}`}
      data-status={status}
    >
      {status}
    </span>
  );
}

const PERIOD_SUFFIX: Record<FreshnessThreshold["period"], string> = {
  minute: "m",
  hour: "h",
  day: "d",
};

function formatAge(totalSeconds: number): string {
  if (totalSeconds < 60) return `${totalSeconds}s`;
  if (totalSeconds < 60 * 60) return `${Math.floor(totalSeconds / 60)}m`;
  if (totalSeconds < 60 * 60 * 24) return `${Math.floor(totalSeconds / 3600)}h`;
  return `${Math.floor(totalSeconds / (60 * 60 * 24))}d`;
}

function ageSeconds(entry: FreshnessEntry): number | null {
  if (entry.age != null) return entry.age;
  if (!entry.max_loaded_at) return null;
  return Math.floor((Date.now() - new Date(entry.max_loaded_at).getTime()) / 1000);
}

function formatThreshold(threshold: FreshnessThreshold | null | undefined): string {
  if (!threshold) return "—";
  return `${threshold.count}${PERIOD_SUFFIX[threshold.period]}`;
}

const COLUMNS: Column<FreshnessEntry>[] = [
  {
    key: "name",
    header: "Source",
    render: (entry) =>
      entry.name || entry.unique_id?.split(".").at(-1) || entry.unique_id || "—",
  },
  {
    key: "max_loaded_at",
    header: "Max loaded at",
    render: (entry) => formatTimestamp(entry.max_loaded_at),
  },
  {
    key: "age",
    header: "Age",
    render: (entry) => {
      const age = ageSeconds(entry);
      return age === null ? "—" : formatAge(age);
    },
  },
  {
    key: "warn_after",
    header: "Warn threshold",
    render: (entry) => formatThreshold(entry.criteria?.warn_after),
  },
  {
    key: "error_after",
    header: "Error threshold",
    render: (entry) => formatThreshold(entry.criteria?.error_after),
  },
  {
    key: "status",
    header: "Status",
    render: (entry) => <FreshnessChip status={entry.status} />,
  },
];

export default function FreshnessScreen() {
  const { data, error, loading, reload } = useApi<FreshnessResponse>("/api/freshness");
  const results = data?.results ?? [];

  // The h1 renders in every state so the route always carries a heading.
  let content: ReactNode;
  if (error) content = <ErrorNotice message={error} onRetry={reload} />;
  else if (loading && !data)
    content = <p className="text-sm text-muted">Loading freshness…</p>;
  else if (results.length === 0)
    content = (
      <EmptyState
        title="No freshness results yet"
        hint="Freshness results are produced by jobs that opt in: a job with freshness: true runs dbt source freshness, and its snapshot lands under that run's artifacts — results appear here once such a job completes."
      />
    );
  else
    content = (
      <>
        {data?.produced_at ? (
          <p className="text-xs text-muted">
            Snapshot produced at {formatTimestamp(data.produced_at)}
          </p>
        ) : null}
        <DataTable
          caption="Source freshness"
          columns={COLUMNS}
          rows={results}
          rowKey={(entry) => entry.unique_id || entry.name || "row"}
        />
      </>
    );

  return (
    <div className="space-y-3">
      <h1 className="text-xl font-semibold">Source freshness</h1>
      {content}
    </div>
  );
}
