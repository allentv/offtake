import { useState } from "react";
import { DataTable, type Column } from "../../app/DataTable";
import { EmptyState } from "../../app/EmptyState";
import { ErrorNotice } from "../../app/ErrorNotice";
import { FilterBar } from "../../app/FilterBar";
import { StatusChip, statusForState } from "../../app/StatusChip";
import { useApi } from "../../app/useApi";
import { formatDuration, formatTimestamp, formatTrigger } from "./format";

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

interface JobsResponse {
  jobs: { name: string; environment: string }[];
}

const STATUS_VALUES = ["Queued", "Running", "Success", "Error"];
const STATUS_SET = new Set(STATUS_VALUES);
const STATUS_OPTIONS = STATUS_VALUES.map((value) => ({ value, label: value }));

export default function RunsList() {
  const { data, error, loading, reload } = useApi<RunsResponse>("/api/runs");
  // Environment comes from the job spec; when this fetch fails or a run's
  // job is unknown there, the column degrades to an em dash.
  const jobsState = useApi<JobsResponse>("/api/jobs");
  const [active, setActive] = useState<string[]>([]);

  const runs = data?.runs ?? [];
  const jobs = jobsState.data?.jobs ?? [];
  const environmentByJob = new Map(jobs.map((job) => [job.name, job.environment]));
  const jobSet = new Set([...jobs.map((job) => job.name), ...runs.map((run) => run.job)]);
  const jobOptions = [...jobSet].map((name) => ({ value: name, label: name }));

  // One bar mixes status and job chips: split the active values by the set
  // they belong to, then narrow with AND semantics across the two kinds.
  const activeStatuses = active.filter((value) => STATUS_SET.has(value));
  const activeJobs = active.filter((value) => jobSet.has(value));
  const visible = runs.filter(
    (run) =>
      (activeStatuses.length === 0 || activeStatuses.includes(statusForState(run.state))) &&
      (activeJobs.length === 0 || activeJobs.includes(run.job)),
  );

  const toggleFilter = (value: string) =>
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

  const columns: Column<RunRow>[] = [
    { key: "job", header: "Job", render: (run) => run.job },
    {
      key: "environment",
      header: "Environment",
      render: (run) => environmentByJob.get(run.job) ?? "—",
    },
    { key: "status", header: "Status", render: (run) => <StatusChip state={run.state} /> },
    { key: "trigger", header: "Trigger", render: (run) => formatTrigger(run.trigger) },
    { key: "start", header: "Start", render: (run) => formatTimestamp(run.start_date) },
    { key: "duration", header: "Duration", render: (run) => formatDuration(run.duration_seconds) },
  ];

  return (
    <div className="space-y-3">
      <FilterBar
        options={[...STATUS_OPTIONS, ...jobOptions]}
        active={active}
        onToggle={toggleFilter}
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
        <DataTable caption="Runs" columns={columns} rows={visible} rowKey={(run) => run.run_id} />
      )}
    </div>
  );
}
