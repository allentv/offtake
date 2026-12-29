import { DataTable, type Column } from "../../app/DataTable";
import { EmptyState } from "../../app/EmptyState";
import { ErrorNotice } from "../../app/ErrorNotice";
import { useApi } from "../../app/useApi";

export interface JobRow {
  name: string;
  schedule: string | null;
  dbt_args: string[];
  freshness: boolean;
  docs_refresh: boolean;
  apply: boolean;
  environment: string;
}

interface JobsResponse {
  jobs: JobRow[];
}

const COLUMNS: Column<JobRow>[] = [
  { key: "name", header: "Job", render: (job) => job.name },
  { key: "environment", header: "Environment", render: (job) => job.environment },
];

export default function JobsList() {
  const { data, error, loading, reload } = useApi<JobsResponse>("/api/jobs");
  const jobs = data?.jobs ?? [];

  if (error) return <ErrorNotice message={error} onRetry={reload} />;
  if (loading && !data) return <p className="text-sm text-muted">Loading jobs…</p>;
  if (jobs.length === 0)
    return (
      <EmptyState
        title="No jobs yet"
        hint="Jobs appear here once offtake.jobs.yml defines them."
      />
    );
  return <DataTable caption="Jobs" columns={COLUMNS} rows={jobs} rowKey={(job) => job.name} />;
}
