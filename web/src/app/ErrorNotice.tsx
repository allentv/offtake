/** Backend-unreachable or error notice with an explicit retry action. */
export function ErrorNotice({ message, onRetry }: { message: string; onRetry: () => void }) {
  return (
    <div
      role="alert"
      className="flex items-center justify-between gap-4 rounded-lg border border-red-300 bg-red-50 px-4 py-3 text-sm text-red-800"
    >
      <p>Couldn’t load data: {message}</p>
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
