import { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { DataTable, type Column } from "../../app/DataTable";
import { EmptyState } from "../../app/EmptyState";
import { ErrorNotice } from "../../app/ErrorNotice";
import { StatusChip, type RunStatus } from "../../app/StatusChip";
import { apiGet, apiPost, lineageApi } from "../../app/api";
import { RUN_REFRESH_MS, useApi } from "../../app/useApi";
import type { BlastRadius } from "../lineage/types";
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

export type Outcome = "Success" | "Failure" | "Warning" | "Skipped";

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

/** The same outcome palette for SVG, which cannot use `bg-*` (fill only).
 *  Owned here so the outcome vocabulary and colors have exactly one home —
 *  the lineage screen's run overlay imports it. */
export const OUTCOME_SVG: Record<Outcome, { pill: string; text: string }> = {
  Success: { pill: "fill-green-100", text: "fill-green-700" },
  Failure: { pill: "fill-red-100", text: "fill-red-700" },
  Warning: { pill: "fill-amber-100", text: "fill-amber-700" },
  Skipped: { pill: "fill-zinc-100", text: "fill-zinc-600" },
};

/** Run states worth polling (F5); terminal runs load once and stay quiet. */
const LIVE_RUN_STATES: Record<string, true> = {
  queued: true,
  starting: true,
  running: true,
};

/** Region id for an expanded node-result message (F22), targeted by the
 *  row toggle's aria-controls. */
const NODE_MESSAGE_PANEL = "node-result-message";

/** Roughly three clamped lines at the message cell's max-w-xl: longer
 *  messages get a row toggle to read the full text (F22). */
const LONG_MESSAGE = 240;

/** Step column without the task cell — built per render so the task cell
 *  can link its step to the selected log. */
const STEP_COLUMNS: Column<StepRow>[] = [
  { key: "status", header: "State", render: (step) => <StatusChip status={step.status} /> },
  { key: "start", header: "Started", render: (step) => formatTimestamp(step.start_date) },
  { key: "duration", header: "Duration", render: (step) => formatDuration(step.duration_seconds) },
];

/** Status → facet, with the unknown-status → Failure fallback in one place. */
export function nodeOutcome(entry: NodeResult): Outcome {
  return OUTCOME_BY_STATUS[entry.status.toLowerCase()] ?? "Failure";
}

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
      const outcome = nodeOutcome(entry);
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
    header: "Message",
    // Long messages clamp to three lines; the Details column adds the
    // toggle that reveals them in full (F22).
    clamp: true,
    render: (entry) => (entry.message?.trim() ? entry.message : "—"),
  },
];

const LOG_MODES: { mode: LogMode; label: string }[] = [
  { mode: "compact", label: "Compact" },
  { mode: "full", label: "Full" },
];

function StepLogs({
  logs,
  selected,
  onSelect,
}: {
  logs: Record<string, string>;
  selected: string;
  onSelect: (step: string) => void;
}) {
  const steps = Object.keys(logs);
  const [mode, setMode] = useState<LogMode>("compact");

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
            onClick={() => onSelect(step)}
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
      <div
        data-testid="step-log"
        className={`max-h-80 overflow-auto rounded-lg border border-border bg-surface-alt p-3 font-mono text-xs leading-5 ${
          mode === "full" ? "whitespace-pre" : ""
        }`}
      >
        <LogView text={logs[selected]} mode={mode} />
      </div>
    </section>
  );
}

export default function RunDetail() {
  const { runId } = useParams();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  // Poll both run endpoints only while the run is live (F5): enabled once
  // the first load reports a non-terminal state, off again the moment it
  // reaches one, so finished pages stay quiet.
  const [poll, setPoll] = useState(false);
  const runState = useApi<{ run: RunRow; steps: StepRow[] }>(`/api/runs/${runId}`, {
    refreshMs: poll ? RUN_REFRESH_MS : undefined,
  });
  const runLive =
    runState.data !== null &&
    runState.data.run.state !== null &&
    LIVE_RUN_STATES[runState.data.run.state] === true;
  const resultsState = useApi<RunResultsResponse>(`/api/runs/${runId}/results`, {
    refreshMs: runLive ? RUN_REFRESH_MS : undefined,
  });
  const [confirming, setConfirming] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [rerunError, setRerunError] = useState<string | null>(null);
  const [expandedResult, setExpandedResult] = useState<string | null>(null);
  // One probe per run: 200 → the run recorded a state selection and earns
  // the blast-radius entry point; 404 (or any failure) hides it — no third
  // endpoint (run-monitoring spec: runs without a selection show none).
  const [hasBlastRadius, setHasBlastRadius] = useState(false);
  useEffect(() => {
    let active = true;
    setHasBlastRadius(false);
    if (!runId) return;
    apiGet<BlastRadius>(lineageApi.blastRadius(runId))
      .then(() => {
        if (active) setHasBlastRadius(true);
      })
      .catch(() => {
        // Not found (no selection) or unreachable: no action to show.
      });
    return () => {
      active = false;
    };
  }, [runId]);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const cancelRef = useRef<HTMLButtonElement>(null);
  // Focus Cancel when the confirm opens and return focus to the Rerun
  // trigger when it closes — never on initial mount (F11/F12).
  const wasConfirming = useRef(false);

  useEffect(() => {
    if (confirming) {
      cancelRef.current?.focus();
      wasConfirming.current = true;
    } else if (wasConfirming.current) {
      wasConfirming.current = false;
      triggerRef.current?.focus();
    }
  }, [confirming]);

  if (runLive !== poll) setPoll(runLive);

  const confirmRerun = async () => {
    if (submitting) return;
    setSubmitting(true);
    setRerunError(null);
    try {
      const { run_id } = await apiPost<{ run_id: string }>(`/api/runs/${runId}/rerun`);
      // Landing on the new run's detail page shows its identifier and
      // state directly (F25).
      navigate(`/runs/${run_id}`);
    } catch (err) {
      setRerunError(err instanceof Error ? err.message : String(err));
    } finally {
      setSubmitting(false);
      setConfirming(false);
    }
  };

  // Step-log selection lives in the URL (F27), so ?step= deep-links work.
  const selectStep = (step: string) => {
    setSearchParams((current) => {
      const next = new URLSearchParams(current);
      next.set("step", step);
      return next;
    });
  };

  if (runState.error) return <ErrorNotice message={runState.error} onRetry={runState.reload} />;
  if (runState.data === null)
    return <p className="text-sm text-muted">Loading run…</p>;
  const { run, steps } = runState.data;
  const nodeResults = resultsState.data?.results ?? null;
  const logs = resultsState.data?.logs ?? null;
  // Failed/errored nodes lead the table — stable within each group — so a
  // failed run's causes read first instead of hiding behind green rows (F19).
  const orderedResults =
    nodeResults === null
      ? null
      : [...nodeResults].sort(
          (a, b) =>
            Number(nodeOutcome(a) !== "Failure") -
            Number(nodeOutcome(b) !== "Failure"),
        );
  // All-green nodes on a failed run means the break was at the step level;
  // say so instead of leaving the screen self-contradicting (F19).
  const showStepLevelHint =
    run.state === "failed" &&
    orderedResults !== null &&
    orderedResults.length > 0 &&
    !orderedResults.some((entry) => nodeOutcome(entry) === "Failure");
  const stepParam = searchParams.get("step");
  const activeStep =
    logs !== null
      ? stepParam !== null && Object.hasOwn(logs, stepParam)
        ? stepParam
        : Object.keys(logs)[0]
      : null;
  const stepColumns: Column<StepRow>[] = [
    {
      key: "task",
      header: "Step",
      // A step with captured logs is a button that selects its log viewer
      // and sets ?step= (F27); steps without logs stay plain text.
      render: (step) =>
        logs !== null && Object.hasOwn(logs, step.task) ? (
          <button
            type="button"
            onClick={() => selectStep(step.task)}
            aria-current={activeStep === step.task ? "step" : undefined}
            className={`-mx-1 w-full rounded px-1 py-0.5 text-left ${
              activeStep === step.task
                ? "font-medium text-accent"
                : "font-medium hover:text-accent hover:underline"
            }`}
          >
            {step.task}
          </button>
        ) : (
          step.task
        ),
    },
    ...STEP_COLUMNS,
  ];
  const resultColumns: Column<NodeResult>[] = [
    ...RESULT_COLUMNS,
    {
      key: "details",
      header: "Details",
      render: (entry) => {
        const message = entry.message?.trim() ?? "";
        if (message.length <= LONG_MESSAGE) return null;
        const expanded = expandedResult === entry.unique_id;
        return (
          <button
            type="button"
            aria-expanded={expanded}
            aria-controls={expanded ? NODE_MESSAGE_PANEL : undefined}
            onClick={() => setExpandedResult(expanded ? null : entry.unique_id)}
            className="rounded border border-border px-2 py-0.5 text-xs font-medium hover:bg-surface-alt"
          >
            {expanded ? "Hide full message" : "Show full message"}
          </button>
        );
      },
    },
  ];
  const expandedEntry =
    resultsState.data?.results?.find((entry) => entry.unique_id === expandedResult) ?? null;
  const expandedMessage = expandedEntry?.message?.trim() ?? null;

  return (
    <div className="space-y-6">
      <header className="space-y-3">
        <div className="flex flex-wrap items-center gap-3">
          <h1 className="text-lg font-semibold" title={run.run_id}>
            {runSlug(run.run_id)}
          </h1>
          <StatusChip state={run.state} status={run.status} />
        </div>
        <dl className="grid grid-cols-2 gap-x-6 gap-y-1 text-sm sm:grid-cols-5">
          <div>
            <dt className="text-muted">Job</dt>
            <dd>
              <Link
                to={`/jobs/${encodeURIComponent(run.job)}`}
                className="text-accent underline"
              >
                {run.job}
              </Link>
            </dd>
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
        <div className="flex flex-wrap items-center gap-3">
          {confirming ? (
            <div
              className="flex flex-wrap items-center gap-3 text-sm"
              onKeyDown={(event) => {
                if (event.key === "Escape") setConfirming(false);
              }}
            >
              <span>Start a new run of this job?</span>
              <button
                type="button"
                onClick={() => void confirmRerun()}
                disabled={submitting}
                className="rounded bg-accent px-3 py-1 font-medium text-white hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-40"
              >
                {submitting ? "Rerunning…" : "Confirm rerun"}
              </button>
              <button
                ref={cancelRef}
                type="button"
                onClick={() => setConfirming(false)}
                className="rounded border border-border px-3 py-1 font-medium hover:bg-surface-alt"
              >
                Cancel
              </button>
            </div>
          ) : (
            <button
              ref={triggerRef}
              type="button"
              onClick={() => {
                setRerunError(null);
                setConfirming(true);
              }}
              disabled={submitting}
              className="rounded border border-border px-3 py-1 text-sm font-medium hover:bg-surface-alt disabled:cursor-not-allowed disabled:opacity-40"
            >
              {submitting ? "Rerunning…" : "Rerun"}
            </button>
          )}
          {hasBlastRadius && runId ? (
            <Link
              to={`/lineage?run=${encodeURIComponent(runId)}`}
              className="rounded border border-border px-3 py-1 text-sm font-medium hover:bg-surface-alt"
            >
              Blast radius
            </Link>
          ) : null}
          {rerunError ? (
            <ErrorNotice
              title="Couldn’t rerun:"
              message={rerunError}
              onRetry={() => void confirmRerun()}
            />
          ) : null}
        </div>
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
            columns={stepColumns}
            rows={steps}
            rowKey={(step) => step.task}
          />
        )}
      </section>

      <section className="space-y-3">
        <h2 className="text-sm font-semibold uppercase tracking-wide text-muted">Node results</h2>
        {showStepLevelHint ? (
          <p className="text-sm text-muted">
            All nodes passed — the failure occurred at the step level. Check the step logs above.
          </p>
        ) : null}
        {resultsState.error ? (
          <ErrorNotice message={resultsState.error} onRetry={resultsState.reload} />
        ) : resultsState.data === null ? (
          <p className="text-sm text-muted">Loading results…</p>
        ) : orderedResults === null ? (
          <EmptyState
            title="Node results not captured"
            hint="This run has no results snapshot — it may still be running, or it finished before results capture was enabled."
          />
        ) : orderedResults.length === 0 ? (
          <EmptyState
            title="No node results"
            hint="This run recorded no dbt nodes."
          />
        ) : (
          <DataTable
            caption="Node results"
            columns={resultColumns}
            rows={orderedResults}
            rowKey={(entry) => entry.unique_id}
          />
        )}
        {expandedEntry !== null && expandedMessage !== null ? (
          <div
            id={NODE_MESSAGE_PANEL}
            className="rounded-lg border border-border bg-surface-alt p-3 text-sm"
          >
            <p className="text-xs font-semibold uppercase tracking-wide text-muted-strong">
              Full message — {nodeLabel(expandedEntry)}
            </p>
            <p className="mt-1 whitespace-pre-wrap break-words">{expandedMessage}</p>
          </div>
        ) : null}
        {logs !== null && Object.keys(logs).length > 0 && activeStep !== null ? (
          <StepLogs logs={logs} selected={activeStep} onSelect={selectStep} />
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
