import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { DataTable, type Column } from "../../app/DataTable";
import { EmptyState } from "../../app/EmptyState";
import { ErrorNotice } from "../../app/ErrorNotice";
import { StatusChip, type RunStatus } from "../../app/StatusChip";
import { apiPost } from "../../app/api";
import { useApi } from "../../app/useApi";
import { LogView, type LogMode } from "./LogView";
import { formatDuration, formatTimestamp, formatTrigger, runSlug } from "./format";
import type { RunRow } from "./RunsList";

export interface NodeResult {
  unique_id: string;
  /** dbt-oss run_results carry only unique_id; standard dbt adds name. */
  name?: string;
  status: string;
  message?: string | null;
}

export interface RunResultsResponse {
  run_id: string;
  results: NodeResult[] | null;
  logs: Record<string, string> | null;
}

/** One DAG step from the run detail payload (ordered timeline). */
export interface StepRow {
  task: string;
  state: string | null;
  status: RunStatus;
  duration_seconds: number | null;
  start_date: string | null;
}

type Outcome = "Success" | "Failure" | "Warning" | "Skipped";

/** dbt run_results status → node-results facet (unknown status → Failure). */
const OUTCOME_BY_STATUS: Record<string, Outcome> = {
  success: "Success",
  pass: "Success",
  fail: "Failure",
  error: "Failure",
  warn: "Warning",
  skipped: "Skipped",
};

const OUTCOME_CLASSES: Record<Outcome, string> = {
  Success: "bg-green-100 text-green-700 ring-green-300",
  Failure: "bg-red-100 text-red-700 ring-red-300",
  Warning: "bg-amber-100 text-amber-700 ring-amber-300",
  Skipped: "bg-zinc-100 text-zinc-600 ring-zinc-300",
};

const LOG_LIMIT = 10_000;

const STEP_COLUMNS: Column<StepRow>[] = [
  { key: "task", header: "Step", render: (step) => step.task },
  { key: "status", header: "State", render: (step) => <StatusChip status={step.status} /> },
  { key: "start", header: "Started", render: (step) => formatTimestamp(step.start_date) },
  { key: "duration", header: "Duration", render: (step) => formatDuration(step.duration_seconds) },
];

/** Human label for a node: dbt-oss run_results omit `name`. */
function nodeLabel(entry: NodeResult): string {
  if (entry.name) return entry.name;
  const parts = entry.unique_id.split(".");
  // dbt test ids end in a hash (`test.<pkg>.<name>.<hash>`) — the name is
  // the segment before it.
  if (parts[0] === "test" && parts.length >= 4) return parts[parts.length - 2];
  return parts.at(-1) || entry.unique_id;
}

const RESULT_COLUMNS: Column<NodeResult>[] = [
  {
    key: "name",
    header: "Node",
    render: (entry) => nodeLabel(entry),
  },
  {
    key: "outcome",
    header: "Outcome",
    render: (entry) => {
      const outcome = OUTCOME_BY_STATUS[entry.status.toLowerCase()] ?? "Failure";
      return (
        <span
          className={`inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium ring-1 ring-inset ${OUTCOME_CLASSES[outcome]}`}
          data-outcome={outcome}
        >
          {outcome}
        </span>
      );
    },
  },
  {
    key: "reason",
    header: "Failure reason",
    render: (entry) => (entry.message?.trim() ? entry.message : "—"),
  },
];

const LOG_MODES: { mode: LogMode; label: string }[] = [
  { mode: "compact", label: "Compact" },
  { mode: "full", label: "Full" },
];

function StepLogs({ logs }: { logs: Record<string, string> }) {
  const steps = Object.keys(logs);
  const [selected, setSelected] = useState(steps[0]);
  const [mode, setMode] = useState<LogMode>("compact");
  const text = logs[selected];
  const omitted = text.length - LOG_LIMIT;
  const visible = omitted > 0 ? text.slice(0, LOG_LIMIT) : text;

  return (
    <section className="space-y-2">
      <div className="flex items-center justify-between gap-2">
        <h2 className="text-sm font-semibold uppercase tracking-wide text-muted">Step logs</h2>
        <div className="flex gap-1" role="group" aria-label="Log detail">
          {LOG_MODES.map(({ mode: value, label }) => (
            <button
              key={value}
              type="button"
              aria-pressed={mode === value}
              title={
                value === "compact"
                  ? "Level column and message only"
                  : "Raw log with timestamps and logger names"
              }
              onClick={() => setMode(value)}
              className={
                mode === value
                  ? "rounded-full bg-accent px-2.5 py-1 text-xs font-medium text-white"
                  : "rounded-full border border-border px-2.5 py-1 text-xs font-medium hover:bg-surface-alt"
              }
            >
              {label}
            </button>
          ))}
        </div>
      </div>
      <div className="flex flex-wrap gap-2" role="group" aria-label="Steps">
        {steps.map((step) => (
          <button
            key={step}
            type="button"
            aria-pressed={selected === step}
            onClick={() => setSelected(step)}
            className={
              selected === step
                ? "rounded-full bg-accent px-2.5 py-1 text-xs font-medium text-white"
                : "rounded-full border border-border px-2.5 py-1 text-xs font-medium hover:bg-surface-alt"
            }
          >
            {step}
          </button>
        ))}
      </div>
      {omitted > 0 ? (
        <p className="rounded border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-800">
          Showing the first {LOG_LIMIT.toLocaleString("en-US")} characters of this log;{" "}
          {omitted} characters omitted.
        </p>
      ) : null}
      <div
        data-testid="step-log"
        className={`max-h-80 overflow-auto rounded-lg border border-border bg-surface-alt p-3 font-mono text-xs leading-5 ${
          mode === "full" ? "whitespace-pre" : ""
        }`}
      >
        <LogView text={visible} mode={mode} />
      </div>
    </section>
  );
}

export default function RunDetail() {
  const { runId } = useParams();
  const runState = useApi<{ run: RunRow; steps: StepRow[] }>(`/api/runs/${runId}`);
  const resultsState = useApi<RunResultsResponse>(`/api/runs/${runId}/results`);
  const [confirming, setConfirming] = useState(false);
  const [rerunError, setRerunError] = useState<string | null>(null);
  const [newRunId, setNewRunId] = useState<string | null>(null);

  const confirmRerun = async () => {
    setConfirming(false);
    setRerunError(null);
    try {
      const { run_id } = await apiPost<{ run_id: string }>(`/api/runs/${runId}/rerun`);
      setNewRunId(run_id);
    } catch (err) {
      setRerunError(err instanceof Error ? err.message : String(err));
    }
  };

  if (runState.error) return <ErrorNotice message={runState.error} onRetry={runState.reload} />;
  if (runState.data === null)
    return <p className="text-sm text-muted">Loading run…</p>;
  const { run, steps } = runState.data;

  return (
    <div className="space-y-6">
      <header className="space-y-3">
        <div className="flex flex-wrap items-center gap-3">
          <h1 className="text-lg font-semibold" title={run.run_id}>
            {runSlug(run.run_id)}
          </h1>
          <StatusChip state={run.state} />
        </div>
        <dl className="grid grid-cols-2 gap-x-6 gap-y-1 text-sm sm:grid-cols-5">
          <div>
            <dt className="text-muted">Job</dt>
            <dd>{run.job}</dd>
          </div>
          <div>
            <dt className="text-muted">Trigger</dt>
            <dd>{formatTrigger(run.trigger)}</dd>
          </div>
          <div>
            <dt className="text-muted">Start</dt>
            <dd>{formatTimestamp(run.start_date)}</dd>
          </div>
          <div>
            <dt className="text-muted">End</dt>
            <dd>{formatTimestamp(run.end_date)}</dd>
          </div>
          <div>
            <dt className="text-muted">Duration</dt>
            <dd>{formatDuration(run.duration_seconds)}</dd>
          </div>
        </dl>
        {newRunId ? (
          <p className="text-sm">
            Rerun started:{" "}
            <Link
              to={`/runs/${newRunId}`}
              className="font-medium text-accent underline"
              title={newRunId}
            >
              {runSlug(newRunId)}
            </Link>
          </p>
        ) : confirming ? (
          <div className="flex flex-wrap items-center gap-3 text-sm">
            <span>Start a new run of this job?</span>
            <button
              type="button"
              onClick={confirmRerun}
              className="rounded bg-accent px-3 py-1 font-medium text-white hover:opacity-90"
            >
              Confirm rerun
            </button>
            <button
              type="button"
              onClick={() => setConfirming(false)}
              className="rounded border border-border px-3 py-1 font-medium hover:bg-surface-alt"
            >
              Cancel
            </button>
          </div>
        ) : (
          <button
            type="button"
            onClick={() => setConfirming(true)}
            className="rounded border border-border px-3 py-1 text-sm font-medium hover:bg-surface-alt"
          >
            Rerun
          </button>
        )}
        {rerunError ? <ErrorNotice message={rerunError} onRetry={confirmRerun} /> : null}
      </header>

      <section className="space-y-3">
        <h2 className="text-sm font-semibold uppercase tracking-wide text-muted">Steps</h2>
        {steps.length === 0 ? (
          <EmptyState
            title="No steps recorded"
            hint="Airflow reported no task instances for this run."
          />
        ) : (
          <DataTable
            caption="Run steps"
            columns={STEP_COLUMNS}
            rows={steps}
            rowKey={(step) => step.task}
          />
        )}
      </section>

      <section className="space-y-3">
        <h2 className="text-sm font-semibold uppercase tracking-wide text-muted">Node results</h2>
        {resultsState.error ? (
          <ErrorNotice message={resultsState.error} onRetry={resultsState.reload} />
        ) : resultsState.data === null ? (
          <p className="text-sm text-muted">Loading results…</p>
        ) : resultsState.data.results === null ? (
          <EmptyState
            title="Node results not captured"
            hint="This run has no results snapshot — it may still be running, or it finished before results capture was enabled."
          />
        ) : resultsState.data.results.length === 0 ? (
          <EmptyState
            title="No node results"
            hint="This run recorded no dbt nodes."
          />
        ) : (
          <DataTable
            caption="Node results"
            columns={RESULT_COLUMNS}
            rows={resultsState.data.results}
            rowKey={(entry) => entry.unique_id}
          />
        )}
        {resultsState.data?.logs && Object.keys(resultsState.data.logs).length > 0 ? (
          <StepLogs logs={resultsState.data.logs} />
        ) : null}
      </section>

      <section className="space-y-2">
        <h2 className="text-sm font-semibold uppercase tracking-wide text-muted">Artifacts</h2>
        <div className="flex flex-wrap gap-4 text-sm">
          <a
            href={`/api/runs/${runId}/artifacts/manifest.json`}
            download
            className="text-accent underline"
          >
            manifest.json
          </a>
          <a
            href={`/api/runs/${runId}/artifacts/run_results.json`}
            download
            className="text-accent underline"
          >
            run_results.json
          </a>
        </div>
      </section>
    </div>
  );
}
