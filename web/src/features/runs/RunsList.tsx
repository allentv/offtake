import { useMemo, useState, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";
import {
  DataTable,
  sortRows,
  type Column,
  type SortState,
} from "../../app/DataTable";
import { EmptyState } from "../../app/EmptyState";
import { ErrorNotice } from "../../app/ErrorNotice";
import { FilterBar } from "../../app/FilterBar";
import { StatusChip } from "../../app/StatusChip";
import { RUN_REFRESH_MS, useApi } from "../../app/useApi";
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

// Status-filter convention shared with JobsList (F17): options are the
// statuses present in the data, always in this order — the API's labels,
// including the approval overlay (Pending approval / Cancelled).
const STATUS_ORDER = ["Queued", "Running", "Success", "Error", "Pending approval", "Cancelled"] as const;
const STATUS_SET = new Set<string>(STATUS_ORDER);

const PAGE_SIZES = [10, 20, 30, 50, 75, 100];
const DEFAULT_PAGE_SIZE = 20;

export default function RunsList() {
  const { data, error, loading, reload } = useApi<RunsResponse>("/api/runs", {
    refreshMs: RUN_REFRESH_MS,
  });
  // Sort is screen-owned (controlled DataTable) so it can apply to the whole
  // filtered set BEFORE pagination — DataTable's sort within a page alone
  // would reorder only the visible window (F15).
  const [sort, setSort] = useState<SortState>(null);
  // Environment comes from the job spec; when this fetch fails or a run's
  // job is unknown there, the column degrades to an em dash.
  const jobsState = useApi<JobsResponse>("/api/jobs");
  // Filters, search and paging live in the URL (F14) so refresh/back/share
  // restore them; the inputs below initialize from it on mount.
  const [searchParams, setSearchParams] = useSearchParams();

  const runs = data?.runs ?? [];
  const jobs = jobsState.data?.jobs ?? [];
  const environmentByJob = useMemo(
    () => new Map(jobs.map((job) => [job.name, job.environment])),
    [jobs],
  );
  const jobSet = new Set([...jobs.map((job) => job.name), ...runs.map((run) => run.job)]);
  const jobOptions = [...jobSet].map((name) => ({ value: name, label: name, group: "Job" }));

  const statusesPresent = new Set(runs.map((run) => run.status));
  const statusOptions = STATUS_ORDER.filter((status) => statusesPresent.has(status)).map(
    (status) => ({ value: status, label: status, group: "Status" }),
  );

  const activeStatuses = searchParams.getAll("status");
  const activeJobs = searchParams.getAll("job");
  const active = [...activeStatuses, ...activeJobs];
  const q = searchParams.get("q") ?? "";

  const pageSizeParam = Number(searchParams.get("pageSize"));
  const pageSize = PAGE_SIZES.includes(pageSizeParam) ? pageSizeParam : DEFAULT_PAGE_SIZE;
  const pageParam = Number(searchParams.get("page"));
  const page = Number.isInteger(pageParam) && pageParam >= 1 ? pageParam : 1;

  const mutateParams = (
    mutate: (params: URLSearchParams) => void,
    options?: { replace?: boolean },
  ) => {
    const next = new URLSearchParams(searchParams);
    mutate(next);
    setSearchParams(next, { replace: options?.replace ?? false });
  };

  const toggleFilter = (value: string) =>
    mutateParams((next) => {
      const key = STATUS_SET.has(value) ? "status" : "job";
      const current = next.getAll(key);
      const remaining = current.filter((entry) => entry !== value);
      // Active → remove; inactive → add.
      if (!current.includes(value)) remaining.push(value);
      next.delete(key);
      for (const entry of remaining) next.append(key, entry);
      // Narrowing or widening the set invalidates the current page.
      next.delete("page");
    });

  const clearAll = () =>
    mutateParams((next) => {
      next.delete("status");
      next.delete("job");
      next.delete("q");
      next.delete("page");
    });

  const goToPage = (target: number) =>
    mutateParams((next) => {
      if (target <= 1) next.delete("page");
      else next.set("page", String(target));
    });

  const changePageSize = (size: number) =>
    mutateParams((next) => {
      next.set("pageSize", String(size));
      next.delete("page");
    });

  const setQuery = (value: string) =>
    mutateParams(
      (next) => {
        if (value) next.set("q", value);
        else next.delete("q");
        next.delete("page");
      },
      // Typing replaces the history entry; chips and paging push.
      { replace: true },
    );

  // One bar mixes status and job chips: split the active values by the param
  // key they came from, then narrow with AND semantics across the two kinds.
  const needle = q.trim().toLowerCase();
  const visible = runs.filter(
    (run) =>
      (activeStatuses.length === 0 || activeStatuses.includes(run.status)) &&
      (activeJobs.length === 0 || activeJobs.includes(run.job)) &&
      (needle === "" ||
        run.run_id.toLowerCase().includes(needle) ||
        run.job.toLowerCase().includes(needle)),
  );

  const columns = useMemo<Column<RunRow>[]>(
    () => [
      {
        key: "run",
        header: "Run",
        render: (run) => (
          <Link
            to={`/runs/${run.run_id}`}
            className="text-accent hover:underline"
            title={run.run_id}
            aria-label={run.run_id}
          >
            {runSlug(run.run_id)}
          </Link>
        ),
      },
      {
        key: "job",
        header: "Job",
        render: (run) => (
          <Link to={`/jobs/${run.job}`} className="text-accent hover:underline">
            {run.job}
          </Link>
        ),
      },
      {
        key: "environment",
        header: "Environment",
        render: (run) => environmentByJob.get(run.job) ?? "—",
      },
      {
        key: "status",
        header: "Status",
        render: (run) => <StatusChip state={run.state} status={run.status} />,
      },
      { key: "trigger", header: "Trigger", render: (run) => formatTrigger(run.trigger) },
      {
        key: "start",
        header: "Start",
        sortable: true,
        sortValue: (run) => run.start_date,
        render: (run) => formatTimestamp(run.start_date),
      },
      {
        key: "duration",
        header: "Duration",
        sortable: true,
        sortValue: (run) => run.duration_seconds,
        render: (run) => formatDuration(run.duration_seconds),
      },
    ],
    [environmentByJob],
  );

  // The page is derived, not effectful: narrowing filters or shrinking the
  // page size clamps it to the last real page instead of stranding it.
  // Sorting runs across the whole filtered set first; only then the page
  // window is cut (paginate after sort).
  const sorted = sortRows(visible, columns, sort);
  const pageCount = Math.max(1, Math.ceil(sorted.length / pageSize));
  const currentPage = Math.min(page, pageCount);
  const pageStart = (currentPage - 1) * pageSize;
  const pageRows = sorted.slice(pageStart, pageStart + pageSize);
  const pageEnd = Math.min(pageStart + pageSize, sorted.length);

  let content: ReactNode;
  if (error) content = <ErrorNotice message={error} onRetry={reload} />;
  else if (loading && !data)
    content = <p className="text-sm text-muted">Loading runs…</p>;
  else if (runs.length === 0)
    content = (
      <EmptyState
        title="No runs yet"
        hint="Runs appear here after a job is triggered or its schedule fires."
      />
    );
  else
    content = (
      <>
        <FilterBar
          options={[...statusOptions, ...jobOptions]}
          active={active}
          onToggle={toggleFilter}
          onClear={clearAll}
          shown={visible.length}
          total={runs.length}
          noun="runs"
        >
          <input
            type="search"
            value={q}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Search runs"
            aria-label="Search runs"
            className="w-48 rounded border border-border bg-surface px-2.5 py-1 text-sm text-fg placeholder:text-muted"
          />
        </FilterBar>
        {visible.length === 0 ? (
          <EmptyState
            title="No runs match these filters"
            hint={
              needle === ""
                ? "Remove a filter chip to see more runs."
                : "Clear the search or remove a filter chip to see more runs."
            }
          />
        ) : (
          <>
            <DataTable
              caption="Runs"
              columns={columns}
              rows={pageRows}
              rowKey={(run) => run.run_id}
              sort={sort}
              onSortChange={setSort}
            />
            <div className="flex flex-wrap items-center justify-between gap-3">
              <label className="flex items-center gap-2 text-sm text-muted">
                Rows per page
                <select
                  value={pageSize}
                  onChange={(event) => changePageSize(Number(event.target.value))}
                  className="rounded border border-border bg-surface px-2 py-1 text-sm text-fg"
                >
                  {PAGE_SIZES.map((size) => (
                    <option key={size} value={size}>
                      {size}
                    </option>
                  ))}
                </select>
              </label>
              <div className="flex flex-wrap items-center gap-3 text-sm">
                <span className="text-muted">
                  {pageStart + 1}–{pageEnd} of {visible.length} runs
                </span>
                <button
                  type="button"
                  onClick={() => goToPage(currentPage - 1)}
                  disabled={currentPage <= 1}
                  className="rounded-full border border-border px-2.5 py-1 text-xs font-medium hover:bg-surface-alt disabled:cursor-not-allowed disabled:opacity-40"
                >
                  Previous
                </button>
                <button
                  type="button"
                  onClick={() => goToPage(currentPage + 1)}
                  disabled={currentPage >= pageCount}
                  className="rounded-full border border-border px-2.5 py-1 text-xs font-medium hover:bg-surface-alt disabled:cursor-not-allowed disabled:opacity-40"
                >
                  Next
                </button>
              </div>
            </div>
          </>
        )}
      </>
    );

  return (
    <div className="space-y-3">
      <h1 className="text-xl font-semibold">Runs</h1>
      {content}
    </div>
  );
}
