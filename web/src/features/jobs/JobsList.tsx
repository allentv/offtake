import { useState } from "react";
import { DataTable, type Column } from "../../app/DataTable";
import { EmptyState } from "../../app/EmptyState";
import { ErrorNotice } from "../../app/ErrorNotice";
import { FilterBar } from "../../app/FilterBar";
import { StatusChip, statusForState } from "../../app/StatusChip";
import { useApi } from "../../app/useApi";
import { RunNowButton } from "./RunNowButton";
import { formatDateTime, nextRunAt } from "./schedule";
import type { JobRow, JobRun, JobsResponse, RunsResponse } from "./types";

const STATUS_ORDER = ["Queued", "Running", "Success", "Error"] as const;

export default function JobsList() {
  const jobsApi = useApi<JobsResponse>("/api/jobs");
  const runsApi = useApi<RunsResponse>("/api/runs");
  const [active, setActive] = useState<string[]>([]);

  const jobs = jobsApi.data?.jobs ?? [];
  const runs = runsApi.data?.runs ?? [];

  // The API returns runs newest first, so the first run seen per job is its last run.
  const lastRuns = new Map<string, JobRun>();
  for (const run of runs) {
    if (!lastRuns.has(run.job)) lastRuns.set(run.job, run);
  }

  const statusesPresent = new Set<string>();
  for (const job of jobs) {
    const run = lastRuns.get(job.name);
    if (run) statusesPresent.add(statusForState(run.state));
  }
  const statusOptions = STATUS_ORDER.filter((status) => statusesPresent.has(status)).map(
    (status) => ({ value: status, label: status }),
  );
  const environments = new Set(jobs.map((job) => job.environment));
  const environmentOptions = [...environments].map((value) => ({ value, label: value }));

  // One bar mixes kinds: split active values by membership in our own sets,
  // then AND across kinds (both must pass).
  const activeStatuses = active.filter((value) => statusesPresent.has(value));
  const activeEnvironments = active.filter((value) => environments.has(value));
  const visible = jobs.filter((job) => {
    const run = lastRuns.get(job.name);
    const statusMatches =
      activeStatuses.length === 0 ||
      (run !== undefined && activeStatuses.includes(statusForState(run.state)));
    const environmentMatches =
      activeEnvironments.length === 0 || activeEnvironments.includes(job.environment);
    return statusMatches && environmentMatches;
  });

  const toggle = (value: string) =>
    setActive((current) =>
      current.includes(value)
        ? current.filter((entry) => entry !== value)
        : [...current, value],
    );

  const loadError = jobsApi.error ?? runsApi.error;
  if (loadError)
    return (
      <ErrorNotice
        message={loadError}
        onRetry={() => {
          jobsApi.reload();
          runsApi.reload();
        }}
      />
    );
  if (jobsApi.loading && !jobsApi.data)
    return <p className="text-sm text-muted">Loading jobs…</p>;
  if (jobs.length === 0)
    return (
      <EmptyState
        title="No jobs yet"
        hint="Jobs appear here once offtake.jobs.yml defines them."
      />
    );

  const columns: Column<JobRow>[] = [
    { key: "name", header: "Job", render: (job) => job.name },
    {
      key: "schedule",
      header: "Schedule",
      render: (job) => job.schedule ?? "Manual only",
    },
    {
      key: "next-run",
      header: "Next run",
      render: (job) => (job.schedule ? formatDateTime(nextRunAt(job.schedule)) : null),
    },
    { key: "environment", header: "Environment", render: (job) => job.environment },
    {
      key: "status",
      header: "Last run",
      render: (job) => {
        const run = lastRuns.get(job.name);
        return run ? <StatusChip state={run.state} /> : null;
      },
    },
    {
      key: "actions",
      header: "Actions",
      render: (job) => <RunNowButton jobName={job.name} />,
    },
  ];

  return (
    <div className="space-y-3">
      <FilterBar
        options={[...statusOptions, ...environmentOptions]}
        active={active}
        onToggle={toggle}
        shown={visible.length}
        total={jobs.length}
        noun="jobs"
      />
      {visible.length === 0 ? (
        <EmptyState
          title="No jobs match these filters"
          hint="Remove a filter chip to see more jobs."
        />
      ) : (
        <DataTable
          caption="Jobs"
          columns={columns}
          rows={visible}
          rowKey={(job) => job.name}
        />
      )}
    </div>
  );
}
