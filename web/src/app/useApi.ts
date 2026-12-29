import { useCallback, useEffect, useState } from "react";
import { ApiError, apiGet } from "./api";

/**
 * Shared auto-refresh cadence for the run list, so every screen that polls
 * run data polls at the same pace.
 */
export const RUN_REFRESH_MS = 10_000;

export interface UseApiOptions {
  /**
   * Refetch this often while mounted; omit for a single fetch. Background
   * refreshes swap data in place — they never drop back to `loading`, so
   * the screen doesn't flicker between refreshes.
   */
  refreshMs?: number;
}

export interface ApiState<T> {
  data: T | null;
  error: string | null;
  /** HTTP status of the failed request (an ApiError); null without a failure
   *  or for a non-HTTP failure — lets a screen tell "not there yet" (404 →
   *  empty state) apart from "broken" (→ ErrorNotice + retry). */
  errorStatus: number | null;
  loading: boolean;
  /** Epoch ms of the last successful fetch; null until one succeeds. */
  updatedAt: number | null;
}

/**
 * Fetch a GET endpoint. Errors carry the backend's envelope message so the
 * UI can show a real notice with a working retry (app-shell spec: no
 * silent failure). `reload()` re-fetches immediately; with `refreshMs`
 * the endpoint also re-fetches on that interval until unmounted.
 */
export function useApi<T>(
  path: string,
  options?: UseApiOptions,
): ApiState<T> & { reload: () => void } {
  const refreshMs = options?.refreshMs;
  const [state, setState] = useState<ApiState<T>>({
    data: null,
    error: null,
    errorStatus: null,
    loading: true,
    updatedAt: null,
  });
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let active = true;
    const load = (background: boolean) => {
      if (!background) {
        setState((current) => ({ ...current, loading: true, error: null }));
      }
      apiGet<T>(path)
        .then((data) => {
          if (active)
            setState({
              data,
              error: null,
              errorStatus: null,
              loading: false,
              updatedAt: Date.now(),
            });
        })
        .catch((error: unknown) => {
          if (active) {
            setState((current) => ({
              // A failed background refresh keeps the last good data on
              // screen (with the error surfaced); a failed first load has
              // nothing to keep.
              data: background ? current.data : null,
              error: error instanceof Error ? error.message : String(error),
              errorStatus: error instanceof ApiError ? error.status : null,
              loading: false,
              updatedAt: current.updatedAt,
            }));
          }
        });
    };
    load(false);
    const timer =
      refreshMs !== undefined && refreshMs > 0
        ? setInterval(() => load(true), refreshMs)
        : undefined;
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, [path, attempt, refreshMs]);

  const reload = useCallback(() => setAttempt((n) => n + 1), []);
  return { ...state, reload };
}
