/** Control-plane API client (add-control-plane-ui, design D1/D3). */

/** One entry of the envelope's ordered problem list (reconcile-validation-reporting):
 *  a validation failure and the path of the field that caused it. */
export interface Problem {
  message: string;
  field?: string;
}

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  /** Extended error-envelope context (add-job-scaffold): the offending field
   *  path for job-spec rule violations (e.g. `jobs[0].target`), the 1-based
   *  line/column for YAML syntax errors. Absent on the base envelope. */
  readonly field?: string;
  readonly line?: number;
  readonly column?: number;
  /** Every violation found, in document order. `field`/`message` above stay
   *  on the first one, so envelopes without the list behave as before. */
  readonly problems?: Problem[];

  constructor(
    status: number,
    code: string,
    message: string,
    context?: { field?: string; line?: number; column?: number; problems?: Problem[] },
  ) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.field = context?.field;
    this.line = context?.line;
    this.column = context?.column;
    this.problems = context?.problems;
  }
}

interface ErrorEnvelope {
  error?: {
    code?: string;
    message?: string;
    field?: string;
    line?: number;
    column?: number;
    problems?: Problem[];
  };
}

async function send<T>(
  method: "GET" | "POST",
  path: string,
  body?: unknown,
  init?: { signal?: AbortSignal },
): Promise<T> {
  const response = await fetch(path, {
    method,
    signal: init?.signal,
    headers:
      body === undefined
        ? { Accept: "application/json" }
        : { Accept: "application/json", "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let payload: unknown = null;
  try {
    payload = await response.json();
  } catch {
    payload = null;
  }
  if (!response.ok) {
    const envelope = (payload ?? {}) as ErrorEnvelope;
    throw new ApiError(
      response.status,
      envelope.error?.code ?? "unknown_error",
      envelope.error?.message ?? `request failed with status ${response.status}`,
      {
        field: envelope.error?.field,
        line: envelope.error?.line,
        column: envelope.error?.column,
        problems: envelope.error?.problems,
      },
    );
  }
  return payload as T;
}

export function apiGet<T>(path: string): Promise<T> {
  return send("GET", path);
}

/** Trigger endpoints take no request body — POST alone identifies the action;
 *  mutation endpoints with JSON input (login, job-spec validation) pass it.
 *  `init.signal` lets a caller supersede its own in-flight request (the
 *  develop screen aborts a stale execution so only the latest lands). */
export function apiPost<T>(path: string, body?: unknown, init?: { signal?: AbortSignal }): Promise<T> {
  return send("POST", path, body, init);
}

/**
 * Lineage endpoints (add-lineage-blast-radius, design D2): the one place
 * holding these paths — including run-id encoding — for the lineage screen
 * and the run-detail blast-radius probe.
 */
export const lineageApi = {
  graph: "/api/lineage",
  blastRadius: (runId: string) => `/api/runs/${encodeURIComponent(runId)}/blast-radius`,
  results: (runId: string) => `/api/runs/${encodeURIComponent(runId)}/results`,
} as const;
