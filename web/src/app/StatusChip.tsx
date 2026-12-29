/**
 * dbt Cloud status vocabulary and the run-state mapping
 * (app-shell spec; mirrors the D5 mapping in offtake.webapi).
 */

export const RUN_STATUSES = [
  "Queued",
  "Starting",
  "Running",
  "Success",
  "Error",
  "Cancelled",
] as const;

export type RunStatus = (typeof RUN_STATUSES)[number];

const STATE_TO_STATUS: Record<string, RunStatus> = {
  queued: "Queued",
  starting: "Starting",
  running: "Running",
  success: "Success",
  failed: "Error",
  cancelled: "Cancelled",
};

/**
 * Map a reported orchestrator state onto dbt Cloud's vocabulary
 * (queued → Queued, running → Running, success → Success, failed → Error).
 * A state outside the vocabulary reads as Error — visible, never a silent
 * success; Starting/Cancelled appear only when the orchestrator reports a
 * distinguishable state.
 */
export function statusForState(state: string | null | undefined): RunStatus {
  return STATE_TO_STATUS[String(state)] ?? "Error";
}

const STATUS_CLASSES: Record<RunStatus, string> = {
  Queued: "bg-zinc-100 text-zinc-700 ring-zinc-300",
  Starting: "bg-sky-50 text-sky-700 ring-sky-300",
  Running: "bg-blue-100 text-blue-700 ring-blue-300",
  Success: "bg-green-100 text-green-700 ring-green-300",
  Error: "bg-red-100 text-red-700 ring-red-300",
  // zinc-500 on zinc-100 measures 4.40:1 (below AA); zinc-600 is 7.03:1.
  Cancelled: "bg-zinc-100 text-zinc-600 ring-zinc-300 line-through",
};

export function StatusChip({
  state,
  status,
}: {
  state?: string | null;
  /** Pre-mapped chip label (e.g. DAG-step status from the API). */
  status?: RunStatus;
}) {
  const label = status ?? statusForState(state);
  return (
    <span
      className={`inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium ring-1 ring-inset ${STATUS_CLASSES[label]}`}
      data-status={label}
    >
      {label}
    </span>
  );
}
