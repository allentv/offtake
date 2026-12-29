import { useState } from "react";
import { DataTable, type Column } from "../../app/DataTable";
import { EmptyState } from "../../app/EmptyState";
import { ErrorNotice } from "../../app/ErrorNotice";
import { FilterBar } from "../../app/FilterBar";
import { StatusChip, statusForState } from "../../app/StatusChip";
import { useApi } from "../../app/useApi";

export interface RunRow {
  run_id: string;
  job: string;
  state: string | null;
  status: string;
  trigger: string | null;
  start_date: string | null;
  end_date: string | null;
  duration_seconds: number | null;
}

interface RunsResponse {
  runs: RunRow[];
}

const STATUS_OPTIONS = ["Queued", "Running", "Success", "Error"].map((value) => ({
  value,
  label: value,
}));

const COLUMNS: Column<RunRow>[] = [
  { key: "job", header: "Job", render: (run) => run.job },
  { key: "status", header: "Status", render: (run) => <StatusChip state={run.state} /> },
];

export default function RunsList() {
  const { data, error, loading, reload } = useApi<RunsResponse>("/api/runs");
  const [active, setActive] = useState<string[]>([]);
  const runs = data?.runs ?? [];
  const visible =
    active.length === 0
      ? runs
      : runs.filter((run) => active.includes(statusForState(run.state)));

  const toggleStatus = (value: string) =>
    setActive((current) =>
      current.includes(value)
        ? current.filter((entry) => entry !== value)
        : [...current, value],
    );

  if (error) return <ErrorNotice message={error} onRetry={reload} />;
  if (loading && !data) return <p className="text-sm text-muted">Loading runs…</p>;
  if (runs.length === 0)
    return (
      <EmptyState
        title="No runs yet"
        hint="Runs appear here after a job is triggered or its schedule fires."
      />
    );
  return (
    <div className="space-y-3">
      <FilterBar
        options={STATUS_OPTIONS}
        active={active}
        onToggle={toggleStatus}
        shown={visible.length}
        total={runs.length}
        noun="runs"
      />
      {visible.length === 0 ? (
        <EmptyState
          title="No runs match these filters"
          hint="Remove a filter chip to see more runs."
        />
      ) : (
        <DataTable caption="Runs" columns={COLUMNS} rows={visible} rowKey={(run) => run.run_id} />
      )}
    </div>
  );
}
