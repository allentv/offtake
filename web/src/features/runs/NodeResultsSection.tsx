import { useState } from "react";
import { DataTable, type Column } from "../../app/DataTable";
import { EmptyState } from "../../app/EmptyState";
import { ErrorNotice } from "../../app/ErrorNotice";
import { StepLogs } from "./StepLogs";
import {
  OUTCOME_CLASSES,
  nodeLabel,
  nodeOutcome,
  type NodeResult,
  type RunResultsResponse,
} from "./results";

/** Region id for an expanded node-result message (F22), targeted by the
 *  row toggle's aria-controls. */
const NODE_MESSAGE_PANEL = "node-result-message";

/** Roughly three clamped lines at the message cell's max-w-xl: longer
 *  messages get a row toggle to read the full text (F22). */
const LONG_MESSAGE = 240;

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

export function NodeResultsSection({
  runFailed,
  data,
  error,
  onRetry,
  activeStep,
  onSelectStep,
}: {
  runFailed: boolean;
  data: RunResultsResponse | null;
  error: string | null;
  onRetry: () => void;
  activeStep: string | null;
  onSelectStep: (step: string) => void;
}) {
  const [expandedResult, setExpandedResult] = useState<string | null>(null);
  const results = data?.results ?? null;
  const logs = data?.logs ?? null;
  // Failed/errored nodes lead the table — stable within each group — so a
  // failed run's causes read first instead of hiding behind green rows (F19).
  const orderedResults =
    results === null
      ? null
      : [...results].sort(
          (a, b) =>
            Number(nodeOutcome(a) !== "Failure") -
            Number(nodeOutcome(b) !== "Failure"),
        );
  // All-green nodes on a failed run means the break was at the step level;
  // say so instead of leaving the screen self-contradicting (F19).
  const showStepLevelHint =
    runFailed &&
    orderedResults !== null &&
    orderedResults.length > 0 &&
    !orderedResults.some((entry) => nodeOutcome(entry) === "Failure");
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
    results?.find((entry) => entry.unique_id === expandedResult) ?? null;
  const expandedMessage = expandedEntry?.message?.trim() ?? null;

  return (
    <section className="space-y-3">
      <h2 className="text-sm font-semibold uppercase tracking-wide text-muted">Node results</h2>
      {showStepLevelHint ? (
        <p className="text-sm text-muted">
          All nodes passed — the failure occurred at the step level. Check the step logs above.
        </p>
      ) : null}
      {error ? (
        <ErrorNotice message={error} onRetry={onRetry} />
      ) : data === null ? (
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
        <StepLogs logs={logs} selected={activeStep} onSelect={onSelectStep} />
      ) : null}
    </section>
  );
}