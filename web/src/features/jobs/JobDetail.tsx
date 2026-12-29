import type { ReactNode } from "react";
import { useParams } from "react-router-dom";
import { DataTable, type Column } from "../../app/DataTable";
import { EmptyState } from "../../app/EmptyState";
import { ErrorNotice } from "../../app/ErrorNotice";
import { RUN_STATUSES, StatusChip, statusForState } from "../../app/StatusChip";
import { useApi } from "../../app/useApi";
import { RunNowButton } from "./RunNowButton";
import { formatDateTime, nextRunAt } from "./schedule";
import type { JobRun, JobsResponse, RunsResponse } from "./types";

function formatDuration(seconds: number): string {
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  const rest = seconds % 60;
  if (hours > 0) return `${hours}h ${minutes}m`;
  if (minutes > 0) return `${minutes}m ${rest}s`;
  return `${rest}s`;
}

function ConfigRow({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex gap-4">
      <dt className="w-40 shrink-0 text-muted">{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}

export default function JobDetail() {
  const { jobName = "" } = useParams();
  const jobsApi = useApi<JobsResponse>("/api/jobs");
  const runsApi = useApi<RunsResponse>(`/api/runs?job=${encodeURIComponent(jobName)}`);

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
    return <p className="text-sm text-muted">Loading job…</p>;

  const job = jobsApi.data?.jobs.find((entry) => entry.name === jobName);
  if (!job)
    return (
      <EmptyState
        title="Job not found"
        hint={`No job named "${jobName}" is defined in offtake.jobs.yml.`}
      />
    );

  const runs = runsApi.data?.runs ?? [];
  const counts = new Map<string, number>();
  for (const run of runs) {
    const status = statusForState(run.state);
    counts.set(status, (counts.get(status) ?? 0) + 1);
  }

  const historyColumns: Column<JobRun>[] = [
    {
      key: "status",
      header: "Status",
      render: (run) => (
        <a href={`/runs/${run.run_id}`} className="inline-block hover:underline">
          <StatusChip state={run.state} />
        </a>
      ),
    },
    {
      key: "trigger",
      header: "Trigger",
      render: (run) =>
        run.trigger === null ? "—" : run.trigger === "manual" ? "Manual" : "Scheduled",
    },
    {
      key: "start",
      header: "Start",
      render: (run) =>
        run.start_date === null ? "—" : run.start_date.slice(0, 16).replace("T", " "),
    },
    {
      key: "duration",
      header: "Duration",
      render: (run) =>
        run.duration_seconds === null ? "—" : formatDuration(run.duration_seconds),
    },
  ];

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center gap-3">
        <h1 className="text-xl font-semibold">{job.name}</h1>
        <span className="text-sm text-muted">{job.environment}</span>
        {job.apply ? (
          <span className="inline-flex items-center rounded-full border border-border px-2 py-0.5 text-xs font-medium">
            Apply · Production
          </span>
        ) : null}
        <span className="ml-auto">
          <RunNowButton jobName={job.name} />
        </span>
      </div>

      {runsApi.data && runs.length > 0 ? (
        <section aria-label="Recent runs">
          <h2 className="mb-2 text-sm font-semibold uppercase tracking-wide text-muted">
            Recent runs
          </h2>
          <div className="flex flex-wrap gap-2">
            {RUN_STATUSES.filter((status) => counts.has(status)).map((status) => (
              <div
                key={status}
                className="rounded-lg border border-border px-3 py-1.5 text-sm"
              >
                {counts.get(status)} {status}
              </div>
            ))}
          </div>
        </section>
      ) : null}

      <section>
        <h2 className="mb-2 text-sm font-semibold uppercase tracking-wide text-muted">
          Configuration
        </h2>
        <dl className="space-y-1 text-sm">
          <ConfigRow label="Schedule">{job.schedule ?? "Manual only"}</ConfigRow>
          <ConfigRow label="Next run">
            {job.schedule ? formatDateTime(nextRunAt(job.schedule)) : "—"}
          </ConfigRow>
          <ConfigRow label="dbt arguments">
            <ul className="list-inside list-disc">
              {job.dbt_args.map((arg, index) => (
                <li key={`${index}-${arg}`}>{arg}</li>
              ))}
            </ul>
          </ConfigRow>
          <ConfigRow label="Freshness">{job.freshness ? "Enabled" : "Disabled"}</ConfigRow>
          <ConfigRow label="Docs refresh">
            {job.docs_refresh ? "Enabled" : "Disabled"}
          </ConfigRow>
          <ConfigRow label="Apply">
            {job.apply ? "Yes — applies to production" : "No"}
          </ConfigRow>
        </dl>
      </section>

      <section>
        <h2 className="mb-2 text-sm font-semibold uppercase tracking-wide text-muted">
          Run history
        </h2>
        {runsApi.loading && !runsApi.data ? (
          <p className="text-sm text-muted">Loading runs…</p>
        ) : runs.length === 0 ? (
          <EmptyState
            title="No runs for this job yet"
            hint="Runs appear here after the job is triggered or its schedule fires."
          />
        ) : (
          <DataTable
            caption={`${job.name} run history`}
            columns={historyColumns}
            rows={runs}
            rowKey={(run) => run.run_id}
          />
        )}
      </section>
    </div>
  );
}
