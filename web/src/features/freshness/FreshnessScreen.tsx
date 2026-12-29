import { DataTable, type Column } from "../../app/DataTable";
import { EmptyState } from "../../app/EmptyState";
import { ErrorNotice } from "../../app/ErrorNotice";
import { useApi } from "../../app/useApi";

export interface FreshnessEntry {
  name: string;
  status: string;
  max_loaded_at: string | null;
}

interface FreshnessResponse {
  produced_at: string | null;
  results: FreshnessEntry[] | null;
}

const COLUMNS: Column<FreshnessEntry>[] = [
  { key: "name", header: "Source", render: (entry) => entry.name },
  { key: "status", header: "Status", render: (entry) => entry.status },
  { key: "max_loaded_at", header: "Max loaded at", render: (entry) => entry.max_loaded_at ?? "—" },
];

export default function FreshnessScreen() {
  const { data, error, loading, reload } = useApi<FreshnessResponse>("/api/freshness");
  const results = data?.results ?? [];

  if (error) return <ErrorNotice message={error} onRetry={reload} />;
  if (loading && !data) return <p className="text-sm text-muted">Loading freshness…</p>;
  if (results.length === 0)
    return (
      <EmptyState
        title="No freshness results yet"
        hint="Freshness results appear after a job with freshness: true runs dbt source freshness."
      />
    );
  return (
    <div className="space-y-3">
      {data?.produced_at ? (
        <p className="text-xs text-muted">Produced at {data.produced_at}</p>
      ) : null}
      <DataTable
        caption="Source freshness"
        columns={COLUMNS}
        rows={results}
        rowKey={(entry) => entry.name}
      />
    </div>
  );
}
