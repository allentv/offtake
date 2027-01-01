import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { ApiError, apiGet } from "../../app/api";
import { EmptyState } from "../../app/EmptyState";
import { ErrorNotice } from "../../app/ErrorNotice";
import { RUN_REFRESH_MS } from "../../app/useApi";
import { LogView, type LogMode } from "./LogView";

/** 200 body of `GET /api/runs/{run_id}/logs/{step}`: a tail window of the
 *  step's log plus the absolute end offset to hand back on the next poll. */
interface StepLogResponse {
  content: string;
  next_offset: number;
  truncated: boolean;
}

/** What the pane shows: the accumulated window and whether its head was
 *  omitted by the server's 512 KiB cap. */
interface LogWindow {
  buffer: string;
  truncated: boolean;
}

const EMPTY_WINDOW: LogWindow = { buffer: "", truncated: false };

const LOG_MODES: { mode: LogMode; label: string }[] = [
  { mode: "compact", label: "Compact" },
  { mode: "full", label: "Full" },
];

/**
 * The run detail's step-log pane (design D4): one buffer per selected step,
 * loaded from the logs endpoint and re-requested with `offset=next_offset`
 * on the shared run cadence while the run is live — terminal runs load once.
 * A `truncated` response replaces the buffer and discloses the omission;
 * 404 reads as an empty state (per `errorStatus` convention), any other
 * failure as an `ErrorNotice` with retry.
 */
export function StepLogPane({
  runId,
  steps,
  selected,
  runLive,
  onSelect,
}: {
  runId: string;
  steps: string[];
  selected: string;
  runLive: boolean;
  onSelect: (step: string) => void;
}) {
  const [mode, setMode] = useState<LogMode>("compact");
  const [log, setLog] = useState<LogWindow>(EMPTY_WINDOW);
  const [error, setError] = useState<string | null>(null);
  const [errorStatus, setErrorStatus] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  // Absolute end of the served window; null before the first response, so
  // the first request goes out without an offset (server default 0).
  const offsetRef = useRef<number | null>(null);
  // Loads superseded by a step/run change check this and drop their result.
  const generation = useRef(0);

  const load = useCallback(() => {
    const startedFor = generation.current;
    const offset = offsetRef.current;
    const base = `/api/runs/${encodeURIComponent(runId)}/logs/${encodeURIComponent(selected)}`;
    apiGet<StepLogResponse>(offset ? `${base}?offset=${offset}` : base)
      .then((payload) => {
        if (startedFor !== generation.current) return;
        const content = payload.content ?? "";
        offsetRef.current = payload.next_offset ?? offset;
        setLog((previous) =>
          payload.truncated
            ? { buffer: content, truncated: true }
            : content === ""
              ? previous
              : { buffer: previous.buffer + content, truncated: previous.truncated },
        );
        setError(null);
        setErrorStatus(null);
        setLoading(false);
      })
      .catch((err: unknown) => {
        if (startedFor !== generation.current) return;
        setError(err instanceof Error ? err.message : String(err));
        setErrorStatus(err instanceof ApiError ? err.status : null);
        setLoading(false);
      });
  }, [runId, selected]);

  // Step or run change: reset the window and load it from scratch.
  useEffect(() => {
    offsetRef.current = null;
    setLog(EMPTY_WINDOW);
    setError(null);
    setErrorStatus(null);
    setLoading(true);
    load();
    return () => {
      generation.current += 1;
    };
  }, [load]);

  // Live runs poll on the shared cadence with the last offset; terminal
  // runs stay on the single load above.
  useEffect(() => {
    if (!runLive) return undefined;
    const timer = setInterval(load, RUN_REFRESH_MS);
    return () => clearInterval(timer);
  }, [runLive, load]);

  let body: ReactNode;
  if (error !== null && errorStatus !== 404) {
    body = <ErrorNotice message={error} onRetry={load} />;
  } else if (errorStatus === 404) {
    body = (
      <EmptyState
        title="Step log not available"
        hint="The orchestrator has no log for this step — it may sit outside the retained history window."
      />
    );
  } else if (loading) {
    body = <p className="text-sm text-muted">Loading log…</p>;
  } else if (log.buffer === "") {
    body = (
      <EmptyState
        title="No log output yet"
        hint="This step has produced no output — new lines appear here as soon as it writes them."
      />
    );
  } else {
    body = (
      <>
        {log.truncated ? (
          <p className="text-xs font-medium text-amber-700">
            Earlier lines were omitted — only the last 512&nbsp;KiB of this log are shown.
          </p>
        ) : null}
        <div
          data-testid="step-log"
          className={`max-h-80 overflow-auto rounded-lg border border-border bg-surface-alt p-3 font-mono text-xs leading-5 ${
            mode === "full" ? "whitespace-pre" : ""
          }`}
        >
          <LogView text={log.buffer} mode={mode} />
        </div>
      </>
    );
  }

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
      {body}
    </section>
  );
}
