import { useMemo, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { DataTable, type Column } from "../../app/DataTable";
import { EmptyState } from "../../app/EmptyState";
import { ErrorNotice } from "../../app/ErrorNotice";
import { FilterBar } from "../../app/FilterBar";
import { StatusChip } from "../../app/StatusChip";
import { RUN_REFRESH_MS, useApi } from "../../app/useApi";
import { RunNowButton } from "./RunNowButton";
import { formatTimestamp } from "../runs/format";
import { formatDateTime, nextRunAt } from "./schedule";
import type { JobRow, JobRun, JobsResponse, RunsResponse } from "./types";

// Status-filter convention shared with RunsList (F17): options are the
// statuses present in the data, always in this order — the API's labels,
// including the approval overlay (Pending approval / Cancelled).
const STATUS_ORDER = ["Queued", "Running", "Success", "Error", "Pending approval", "Cancelled"] as const;

export default function JobsList() {
  const jobsApi = useApi<JobsResponse>("/api/jobs", { refreshMs: RUN_REFRESH_MS });
  const runsApi = useApi<RunsResponse>("/api/runs", { refreshMs: RUN_REFRESH_MS });
  // Filters and search live in the URL (F14) so refresh/back/share restore them.
  const [searchParams, setSearchParams] = useSearchParams();

  const jobs = jobsApi.data?.jobs ?? [];
  const runs = runsApi.data?.runs ?? [];
  const runsLoading = runsApi.loading && !runsApi.data;

  // The API returns runs newest first, so the first run seen per job is its last run.
  const lastRuns = useMemo(() => {
    const map = new Map<string, JobRun>();
    for (const run of runs) {
      if (!map.has(run.job)) map.set(run.job, run);
    }
    return map;
  }, [runs]);

  const statusesPresent = new Set<string>();
  for (const job of jobs) {
    const run = lastRuns.get(job.name);
    if (run) statusesPresent.add(run.status);
  }
  const statusOptions = STATUS_ORDER.filter((status) => statusesPresent.has(status)).map(
    (status) => ({ value: status, label: status, group: "Status" }),
  );
  const environments = new Set(jobs.map((job) => job.environment));
  const environmentOptions = [...environments].map((value) => ({
    value,
    label: value,
    group: "Environment",
  }));

  const activeStatuses = searchParams.getAll("status");
  const activeEnvironments = searchParams.getAll("environment");
  const active = [...activeStatuses, ...activeEnvironments];
  const q = searchParams.get("q") ?? "";

  const mutateParams = (
    mutate: (params: URLSearchParams) => void,
    options?: { replace?: boolean },
  ) => {
    const next = new URLSearchParams(searchParams);
    mutate(next);
    setSearchParams(next, { replace: options?.replace ?? false });
  };

  const toggle = (value: string) =>
    mutateParams((next) => {
      const key = statusesPresent.has(value) ? "status" : "environment";
      const current = next.getAll(key);
      const remaining = current.filter((entry) => entry !== value);
      // Active → remove; inactive → add.
      if (!current.includes(value)) remaining.push(value);
      next.delete(key);
      for (const entry of remaining) next.append(key, entry);
    });

  const clearAll = () =>
    mutateParams((next) => {
      next.delete("status");
      next.delete("environment");
      next.delete("q");
    });

  const needle = q.trim().toLowerCase();
  const visible = jobs.filter((job) => {
    const run = lastRuns.get(job.name);
    const statusMatches =
      activeStatuses.length === 0 ||
      (run !== undefined && activeStatuses.includes(run.status));
    const environmentMatches =
      activeEnvironments.length === 0 || activeEnvironments.includes(job.environment);
    const searchMatches = needle === "" || job.name.toLowerCase().includes(needle);
    return statusMatches && environmentMatches && searchMatches;
  });

  const columns = useMemo<Column<JobRow>[]>(
    () => [
      {
        key: "name",
        header: "Job",
        sortable: true,
        sortValue: (job) => job.name,
        render: (job) => (
          <Link to={`/jobs/${job.name}`} className="text-accent hover:underline">
            {job.name}
          </Link>
        ),
      },
      {
        key: "schedule",
        header: "Schedule",
        render: (job) => job.schedule ?? "Manual only",
      },
      {
        key: "next-run",
        header: "Next run",
        sortable: true,
        sortValue: (job) => (job.schedule ? nextRunAt(job.schedule).getTime() : null),
        render: (job) => (job.schedule ? formatDateTime(nextRunAt(job.schedule)) : null),
      },
      { key: "environment", header: "Environment", render: (job) => job.environment },
      {
        key: "status",
        header: "Last run",
        sortable: true,
        sortValue: (job) => lastRuns.get(job.name)?.start_date ?? null,
        render: (job) => {
          // A blank cell while runs load would read as "never ran" (F24).
          if (runsLoading)
            return (
              <span
                aria-busy="true"
                className="inline-block h-4 w-24 animate-pulse rounded bg-surface-alt"
              >
                <span className="sr-only">Loading last run…</span>
              </span>
            );
          const run = lastRuns.get(job.name);
          if (!run) return "—";
          const status = run.status;
          return (
            <span className="inline-flex items-center gap-2">
              <Link
                to={`/runs/${run.run_id}`}
                aria-label={`Run ${formatTimestamp(run.start_date)}, ${status}`}
              >
                <StatusChip state={run.state} status={run.status} />
              </Link>
              <span className="whitespace-nowrap text-xs text-muted">
                {formatTimestamp(run.start_date)}
              </span>
            </span>
          );
        },
      },
      {
        key: "actions",
        header: "Actions",
        render: (job) => <RunNowButton jobName={job.name} />,
      },
    ],
    [lastRuns, runsLoading],
  );

  const loadError = jobsApi.error ?? runsApi.error;
  let content: ReactNode;
  if (loadError)
    content = (
      <ErrorNotice
        message={loadError}
        onRetry={() => {
          jobsApi.reload();
          runsApi.reload();
        }}
      />
    );
  else if (jobsApi.loading && !jobsApi.data)
    content = <p className="text-sm text-muted">Loading jobs…</p>;
  else if (jobs.length === 0)
    content = (
      <EmptyState
        title="No jobs yet"
        hint="Jobs appear here once offtake.jobs.yml defines them."
      />
    );
  else
    content = (
      <>
        <FilterBar
          options={[...statusOptions, ...environmentOptions]}
          active={active}
          onToggle={toggle}
          onClear={clearAll}
          shown={visible.length}
          total={jobs.length}
          noun="jobs"
        >
          <input
            type="search"
            value={q}
            onChange={(event) =>
              mutateParams(
                (next) => {
                  if (event.target.value) next.set("q", event.target.value);
                  else next.delete("q");
                },
                // Typing replaces the history entry; chips and paging push.
                { replace: true },
              )
            }
            placeholder="Search jobs"
            aria-label="Search jobs"
            className="w-48 rounded border border-border bg-surface px-2.5 py-1 text-sm text-fg placeholder:text-muted"
          />
        </FilterBar>
        {visible.length === 0 ? (
          <EmptyState
            title="No jobs match these filters"
            hint={
              needle === ""
                ? "Remove a filter chip to see more jobs."
                : "Clear the search or remove a filter chip to see more jobs."
            }
          />
        ) : (
          <DataTable
            caption="Jobs"
            columns={columns}
            rows={visible}
            rowKey={(job) => job.name}
          />
        )}
      </>
    );

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between gap-3">
        <h1 className="text-xl font-semibold">Jobs</h1>
        {/* add-job-scaffold: the scaffold flow starts here and ends at the
            copy block on /jobs/new — no server write from this screen. */}
        <Link
          to="/jobs/new"
          className="rounded bg-accent px-3 py-1.5 text-sm font-medium text-white hover:bg-accent-strong"
        >
          New job
        </Link>
      </div>
      {content}
    </div>
  );
}
