import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { apiPost } from "../../app/api";
import { ErrorNotice } from "../../app/ErrorNotice";

/**
 * Run-now action with an inline confirmation: confirm → POST
 * /api/jobs/{name}/run → navigate to the new run (run-monitoring spec).
 * Keyboard flow (F11/F12): opening the confirm moves focus to Cancel —
 * never Confirm — and Escape or Cancel closes it and returns focus to the
 * trigger. While the POST is in flight (F13) the visible button is
 * disabled and reads "Triggering…", so repeat clicks are ignored. A
 * failure keeps the trigger in place with a contextual error beside it
 * (F4) instead of replacing the row's content.
 */
export function RunNowButton({ jobName }: { jobName: string }) {
  const navigate = useNavigate();
  const [confirming, setConfirming] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const cancelRef = useRef<HTMLButtonElement>(null);
  // Tracks whether the confirm flow was open, so focus is restored to the
  // trigger only after it closes — never on initial mount.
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

  const trigger = async () => {
    if (submitting) return;
    setSubmitting(true);
    try {
      const { run_id } = await apiPost<{ run_id: string }>(
        `/api/jobs/${encodeURIComponent(jobName)}/run`,
      );
      navigate(`/runs/${run_id}`);
    } catch (caught: unknown) {
      setError(caught instanceof Error ? caught.message : String(caught));
      setConfirming(false);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <span
      className="inline-flex flex-wrap items-center gap-2 text-sm"
      onKeyDown={(event) => {
        if (event.key === "Escape") setConfirming(false);
      }}
    >
      {confirming ? (
        <>
          <span>Run {jobName} now?</span>
          <button
            type="button"
            onClick={() => void trigger()}
            disabled={submitting}
            className="rounded bg-accent px-2 py-1 text-xs font-medium text-white disabled:cursor-not-allowed disabled:opacity-40"
          >
            {submitting ? "Triggering…" : "Confirm"}
          </button>
          <button
            ref={cancelRef}
            type="button"
            onClick={() => setConfirming(false)}
            className="rounded border border-border px-2 py-1 text-xs font-medium hover:bg-surface-alt"
          >
            Cancel
          </button>
        </>
      ) : (
        <button
          ref={triggerRef}
          type="button"
          onClick={() => {
            setError(null);
            setConfirming(true);
          }}
          disabled={submitting}
          className="rounded border border-border px-2 py-1 text-xs font-medium hover:bg-surface-alt disabled:cursor-not-allowed disabled:opacity-40"
        >
          {submitting ? "Triggering…" : "Run now"}
        </button>
      )}
      {error !== null ? (
        <ErrorNotice
          title="Couldn’t trigger run:"
          message={error}
          onRetry={() => void trigger()}
        />
      ) : null}
    </span>
  );
}
