import { useState } from "react";
import { DataTable, type Column } from "../../app/DataTable";
import { EmptyState } from "../../app/EmptyState";
import { ErrorNotice } from "../../app/ErrorNotice";
import { FilterBar } from "../../app/FilterBar";
import { StatusChip, statusForState } from "../../app/StatusChip";
import { useApi } from "../../app/useApi";
import { formatDuration, formatTimestamp, formatTrigger, runSlug } from "./format";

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

const PAGE_SIZES = [10, 20, 30, 50, 75, 100];
const DEFAULT_PAGE_SIZE = 20;

export default function RunsList() {
  const { data, error, loading, reload } = useApi<RunsResponse>("/api/runs");
  // Environment comes from the job spec; when this fetch fails or a run's
  // job is unknown there, the column degrades to an em dash.
  const jobsState = useApi<JobsResponse>("/api/jobs");
  const [active, setActive] = useState<string[]>([]);
  const [pageSize, setPageSize] = useState(DEFAULT_PAGE_SIZE);
  const [page, setPage] = useState(1);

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

  // The page is derived, not effectful: narrowing filters or shrinking the
  // page size clamps it to the last real page instead of stranding it.
  const pageCount = Math.max(1, Math.ceil(visible.length / pageSize));
  const currentPage = Math.min(page, pageCount);
  const pageStart = (currentPage - 1) * pageSize;
  const pageRows = visible.slice(pageStart, pageStart + pageSize);
  const pageEnd = Math.min(pageStart + pageSize, visible.length);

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
    {
      key: "run",
      header: "Run",
      render: (run) => (
        <a
          href={`/runs/${run.run_id}`}
          className="text-accent hover:underline"
          title={run.run_id}
          aria-label={run.run_id}
        >
          {runSlug(run.run_id)}
        </a>
      ),
    },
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
        <>
          <DataTable
            caption="Runs"
            columns={columns}
            rows={pageRows}
            rowKey={(run) => run.run_id}
          />
          <div className="flex flex-wrap items-center justify-between gap-3">
            <label className="flex items-center gap-2 text-sm text-muted">
              Rows per page
              <select
                value={pageSize}
                onChange={(event) => {
                  setPageSize(Number(event.target.value));
                  setPage(1);
                }}
                className="rounded border border-border bg-surface px-2 py-1 text-sm text-fg"
              >
                {PAGE_SIZES.map((size) => (
                  <option key={size} value={size}>
                    {size}
                  </option>
                ))}
              </select>
            </label>
            <div className="flex items-center gap-3 text-sm">
              <span className="text-muted">
                {pageStart + 1}–{pageEnd} of {visible.length} runs
              </span>
              <button
                type="button"
                onClick={() => setPage(currentPage - 1)}
                disabled={currentPage <= 1}
                className="rounded-full border border-border px-2.5 py-1 text-xs font-medium hover:bg-surface-alt disabled:cursor-not-allowed disabled:opacity-40"
              >
                Previous
              </button>
              <button
                type="button"
                onClick={() => setPage(currentPage + 1)}
                disabled={currentPage >= pageCount}
                className="rounded-full border border-border px-2.5 py-1 text-xs font-medium hover:bg-surface-alt disabled:cursor-not-allowed disabled:opacity-40"
              >
                Next
              </button>
            </div>
          </div>
        </>
      )}
    </div>
  );
}
