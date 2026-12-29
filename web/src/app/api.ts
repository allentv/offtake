/** Control-plane API client (add-control-plane-ui, design D1/D3). */

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;

  constructor(status: number, code: string, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

interface ErrorEnvelope {
  error?: { code?: string; message?: string };
}

async function send<T>(method: "GET" | "POST", path: string): Promise<T> {
  const response = await fetch(path, {
    method,
    headers: { Accept: "application/json" },
  });
  let body: unknown = null;
  try {
    body = await response.json();
  } catch {
    body = null;
  }
  if (!response.ok) {
    const envelope = (body ?? {}) as ErrorEnvelope;
    throw new ApiError(
      response.status,
      envelope.error?.code ?? "unknown_error",
      envelope.error?.message ?? `request failed with status ${response.status}`,
    );
  }
  return body as T;
}

export function apiGet<T>(path: string): Promise<T> {
  return send("GET", path);
}

/** Trigger endpoints take no request body — POST alone identifies the action. */
export function apiPost<T>(path: string): Promise<T> {
  return send("POST", path);
}
