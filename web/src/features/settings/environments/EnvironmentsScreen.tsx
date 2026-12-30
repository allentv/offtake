import type { ReactNode } from "react";
import { DataTable, type Column } from "../../../app/DataTable";
import { EmptyState } from "../../../app/EmptyState";
import { ErrorNotice } from "../../../app/ErrorNotice";
import { useApi } from "../../../app/useApi";
import { formatTimestamp } from "../../runs/format";

/** Verbatim from docs/ci.md — the screen points at the CLI, never mutates the store. */
const SEED_STATE_COMMAND = "offtake artifacts seed-state --project <dir> --file <manifest.json>";

interface EnvironmentEntry {
  key: string;
  has_manifest: boolean;
  has_catalog: boolean;
  last_written: string | null;
}

interface EnvironmentsResponse {
  environments: EnvironmentEntry[];
  prod: { seeded: boolean; last_written: string | null };
  context: {
    artifacts_root: string;
    s3: boolean;
    dev_environment: string | null;
    job_retries: number;
  };
}

interface JobEntry {
  name: string;
  target: string;
  apply: boolean;
  freshness: boolean;
  defer: boolean;
}

const INVENTORY_COLUMNS: Column<EnvironmentEntry>[] = [
  {
    key: "key",
    header: "Environment",
    sortable: true,
    sortValue: (row) => row.key,
    render: (row) => <span className="font-medium">{row.key}</span>,
  },
  {
    key: "manifest",
    header: "Manifest",
    render: (row) => (row.has_manifest ? "Present" : "Missing"),
  },
  {
    key: "catalog",
    header: "Catalog",
    render: (row) => (row.has_catalog ? "Present" : "Missing"),
  },
  {
    key: "last_written",
    header: "Last written",
    sortable: true,
    sortValue: (row) => row.last_written,
    render: (row) => formatTimestamp(row.last_written),
  },
];

const JOB_COLUMNS: Column<JobEntry>[] = [
  {
    key: "name",
    header: "Job",
    sortable: true,
    sortValue: (row) => row.name,
    render: (row) => <span className="font-medium">{row.name}</span>,
  },
  { key: "environment", header: "Environment", render: (row) => row.target },
  { key: "freshness", header: "Freshness", render: (row) => (row.freshness ? "Yes" : "—") },
  { key: "defer", header: "Defer", render: (row) => (row.defer ? "Yes" : "—") },
  {
    key: "role",
    header: "Role",
    render: (row) =>
      row.apply ? (
        <span className="inline-flex items-center rounded-full bg-accent/10 px-2 py-0.5 text-xs font-medium text-accent ring-1 ring-inset ring-accent/30">
          Prod writer
        </span>
      ) : (
        <span className="text-muted">—</span>
      ),
  },
];

/**
 * Environment settings (add-environment-settings): a read-only overview of
 * what the artifact store holds, whether prod state is seeded (D2 — derived
 * from the inventory, and the missing case points at the CLI command), the
 * context this stack runs in (D3), and the job → environment matrix joined
 * from GET /api/jobs (D4). No mutation controls, by design (D5).
 */
export default function EnvironmentsScreen() {
  const envApi = useApi<EnvironmentsResponse>("/api/environments");
  const jobsApi = useApi<{ jobs: JobEntry[] }>("/api/jobs");

  let content: ReactNode;
  if (envApi.error) {
    content = <ErrorNotice message={envApi.error} onRetry={envApi.reload} />;
  } else if (envApi.loading && !envApi.data) {
    content = <p className="text-sm text-muted">Loading environments…</p>;
  } else {
    const data = envApi.data as EnvironmentsResponse;
    const matrix = jobsApi.error ? (
      <ErrorNotice message={jobsApi.error} onRetry={jobsApi.reload} />
    ) : jobsApi.loading && !jobsApi.data ? (
      <p className="text-sm text-muted">Loading jobs…</p>
    ) : (
      <DataTable
        columns={JOB_COLUMNS}
        rows={jobsApi.data?.jobs ?? []}
        rowKey={(row) => row.name}
        caption="Jobs by environment"
      />
    );

    content = (
      <>
        <section aria-labelledby="inventory-heading" className="space-y-2">
          <h2 id="inventory-heading" className="text-sm font-semibold">
            Environments in the artifact store
          </h2>
          {data.environments.length === 0 ? (
            <EmptyState
              title="No environments yet"
              hint="Running a build creates environments in the artifact store."
            />
          ) : (
            <DataTable
              columns={INVENTORY_COLUMNS}
              rows={data.environments}
              rowKey={(row) => row.key}
              caption="Environments"
            />
          )}
        </section>

        <section aria-labelledby="prod-heading" className="space-y-2">
          <h2 id="prod-heading" className="text-sm font-semibold">
            Prod state
          </h2>
          {data.prod.seeded ? (
            <div
              role="status"
              className="rounded-lg border border-green-300 bg-green-50 px-4 py-3 text-sm text-green-800"
            >
              Prod state seeded — manifest written {formatTimestamp(data.prod.last_written)}.
            </div>
          ) : (
            <div
              role="status"
              className="space-y-2 rounded-lg border border-amber-300 bg-amber-50 px-4 py-3 text-sm text-amber-800"
            >
              <p>
                No prod manifest — state comparison is degraded until state is seeded or the first
                apply publishes it.
              </p>
              <p>CI falls back to full builds until state exists.</p>
              <code className="block overflow-x-auto rounded border border-border bg-surface px-3 py-2 text-xs text-fg">
                {SEED_STATE_COMMAND}
              </code>
            </div>
          )}
        </section>

        <section aria-labelledby="context-heading" className="space-y-2">
          <h2 id="context-heading" className="text-sm font-semibold">
            Deployment context
          </h2>
          <dl className="divide-y divide-border rounded-lg border border-border text-sm">
            <div className="flex items-center justify-between gap-4 px-4 py-2.5">
              <dt className="text-muted">Artifacts root</dt>
              <dd className="text-right">
                <span className="font-medium">{data.context.artifacts_root}</span>
                <span className="ml-2 text-xs text-muted">
                  {data.context.s3 ? "S3 store" : "Filesystem"}
                </span>
              </dd>
            </div>
            <div className="flex items-center justify-between gap-4 px-4 py-2.5">
              <dt className="text-muted">Dev identity</dt>
              <dd className="text-right">
                {data.context.dev_environment !== null ? (
                  <span className="font-medium">{data.context.dev_environment}</span>
                ) : (
                  <span>
                    None set <span className="text-xs text-muted">(OFFTAKE_DEV_USER)</span>
                  </span>
                )}
              </dd>
            </div>
            <div className="flex items-center justify-between gap-4 px-4 py-2.5">
              <dt className="text-muted">Retries per DAG task</dt>
              <dd className="font-medium">{data.context.job_retries}</dd>
            </div>
          </dl>
        </section>

        <section aria-labelledby="matrix-heading" className="space-y-2">
          <h2 id="matrix-heading" className="text-sm font-semibold">
            Job → environment matrix
          </h2>
          {matrix}
        </section>
      </>
    );
  }

  return (
    <div className="space-y-4">
      <h1 className="text-xl font-semibold">Environment settings</h1>
      {content}
    </div>
  );
}