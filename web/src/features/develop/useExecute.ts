import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, apiPost } from "../../app/api";

/**
 * Execution state for one develop action (add-develop-screen spec, "does
 * not storm the bounded executor"): `pending` while a request is in flight,
 * the 200 payload as `result` (ok true OR false — dbt failures are data),
 * an envelope as `error`.
 */
export interface ExecState<T> {
  pending: boolean;
  result: T | null;
  error: ApiError | null;
}

/**
 * One action's execution with latest-wins supersede (design D3): starting a
 * new run aborts the in-flight request of this action (at most one flies at
 * a time) AND bumps the sequence, so a stale response — even one the stub
 * or a race delivered past the abort — can never write over a newer result.
 * `retry` re-issues the last body once (spec: the notice's Retry performs
 * exactly one new execution).
 */
export function useExecute<T>(path: string): ExecState<T> & {
  run: (body: unknown) => void;
  retry: () => void;
} {
  const [state, setState] = useState<ExecState<T>>({
    pending: false,
    result: null,
    error: null,
  });
  const ctrlRef = useRef<AbortController | null>(null);
  const seqRef = useRef(0);
  const bodyRef = useRef<unknown>(undefined);

  const run = useCallback(
    (body: unknown) => {
      ctrlRef.current?.abort();
      const ctrl = new AbortController();
      ctrlRef.current = ctrl;
      const seq = ++seqRef.current;
      bodyRef.current = body;
      setState({ pending: true, result: null, error: null });
      apiPost<T>(path, body, { signal: ctrl.signal })
        .then((data) => {
          if (seq === seqRef.current)
            setState({ pending: false, result: data, error: null });
        })
        .catch((caught: unknown) => {
          if (seq !== seqRef.current) return;
          if (caught instanceof DOMException && caught.name === "AbortError") return;
          const error =
            caught instanceof ApiError
              ? caught
              : new ApiError(0, "unknown_error", caught instanceof Error ? caught.message : String(caught));
          setState({ pending: false, result: null, error });
        });
    },
    [path],
  );

  const retry = useCallback(() => {
    run(bodyRef.current);
  }, [run]);

  // Superseded requests are aborted on the next run; the unmount pass
  // releases any still in flight.
  useEffect(() => () => ctrlRef.current?.abort(), []);

  return { ...state, run, retry };
}
