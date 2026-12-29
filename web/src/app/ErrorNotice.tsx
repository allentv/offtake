/**
 * Backend-unreachable or error notice with an explicit retry action.
 * `title` names the action that failed so the copy diagnoses the real
 * problem ("Couldn't load data:" for GETs, "Couldn't trigger run:" for
 * POSTs, …); it defaults to the load-failure wording.
 */
export function ErrorNotice({
  message,
  onRetry,
  title = "Couldn’t load data:",
}: {
  message: string;
  onRetry: () => void;
  title?: string;
}) {
  return (
    <div
      role="alert"
      className="flex items-center justify-between gap-4 rounded-lg border border-red-300 bg-red-50 px-4 py-3 text-sm text-red-800"
    >
      <p>
        {title} {message}
      </p>
      <button
        type="button"
        onClick={onRetry}
        className="shrink-0 rounded border border-red-300 bg-surface px-3 py-1 font-medium hover:bg-red-100"
      >
        Retry
      </button>
    </div>
  );
}
