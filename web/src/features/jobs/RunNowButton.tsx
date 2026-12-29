import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { apiPost } from "../../app/api";
import { ErrorNotice } from "../../app/ErrorNotice";

/**
 * Run-now action with an inline confirmation: confirm → POST
 * /api/jobs/{name}/run → navigate to the new run; failure surfaces the
 * ErrorNotice and retry re-attempts the trigger (run-monitoring spec).
 */
export function RunNowButton({ jobName }: { jobName: string }) {
  const navigate = useNavigate();
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const trigger = async () => {
    try {
      const { run_id } = await apiPost<{ run_id: string }>(
        `/api/jobs/${encodeURIComponent(jobName)}/run`,
      );
      setConfirming(false);
      setError(null);
      navigate(`/runs/${run_id}`);
    } catch (caught: unknown) {
      setError(caught instanceof Error ? caught.message : String(caught));
    }
  };

  if (error !== null) {
    return <ErrorNotice message={error} onRetry={() => void trigger()} />;
  }
  if (!confirming) {
    return (
      <button
        type="button"
        onClick={() => setConfirming(true)}
        className="rounded border border-border px-2 py-1 text-xs font-medium hover:bg-surface-alt"
      >
        Run now
      </button>
    );
  }
  return (
    <span className="inline-flex items-center gap-2 text-sm">
      <span>Run {jobName} now?</span>
      <button
        type="button"
        onClick={() => void trigger()}
        className="rounded bg-accent px-2 py-1 text-xs font-medium text-white"
      >
        Confirm
      </button>
      <button
        type="button"
        onClick={() => setConfirming(false)}
        className="rounded border border-border px-2 py-1 text-xs font-medium hover:bg-surface-alt"
      >
        Cancel
      </button>
    </span>
  );
}
