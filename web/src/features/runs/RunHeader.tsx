import { useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { ErrorNotice } from "../../app/ErrorNotice";
import { StatusChip } from "../../app/StatusChip";
import { apiPost } from "../../app/api";
import { formatDuration, formatTimestamp, formatTrigger, runSlug } from "./format";
import type { RunRow } from "./RunsList";

export function RunHeader({
  run,
  runId,
  hasBlastRadius,
}: {
  run: RunRow;
  runId: string | undefined;
  hasBlastRadius: boolean;
}) {
  const navigate = useNavigate();
  const [confirming, setConfirming] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [rerunError, setRerunError] = useState<string | null>(null);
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

  return (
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
        {/* The one escape hatch off the control plane (design D5): the
            scheduler's own grid view of this run, as plain external
            navigation — every diagnostic stays here. */}
        <a
          href={`/airflow/dags/${encodeURIComponent(run.job)}/grid?dag_run_id=${encodeURIComponent(
            run.run_id,
          )}`}
          target="_blank"
          rel="noreferrer"
          className="rounded border border-border px-3 py-1 text-sm font-medium hover:bg-surface-alt"
        >
          Advanced scheduler view
        </a>
        {rerunError ? (
          <ErrorNotice
            title="Couldn’t rerun:"
            message={rerunError}
            onRetry={() => void confirmRerun()}
          />
        ) : null}
      </div>
    </header>
  );
}