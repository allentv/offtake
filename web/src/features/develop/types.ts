/** Response shapes of the three /api/develop/* endpoints (develop spec:
 *  compile/preview/freshness). dbt-reported failures are 200 payloads with
 *  `ok: false` + `errors` — only transport/validation/auth/timeout failures
 *  arrive as error envelopes, which ApiError carries. */

export interface DbtError {
  node: string;
  message: string;
}

interface BaseResult {
  ok: boolean;
  select: string;
  duration_seconds: number;
  errors?: DbtError[];
}

export interface CompileResult extends BaseResult {
  environment?: string;
  compiled_sql?: string;
}

export interface PreviewResult extends BaseResult {
  environment?: string;
  rows?: Record<string, unknown>[];
  row_count?: number;
  limit?: number;
  truncated?: boolean;
}

/** Freshness statuses arrive lowercase (pass/warn/error). */
export type FreshnessStatusRaw = "pass" | "warn" | "error";

export interface FreshnessResult {
  ok: boolean;
  duration_seconds: number;
  results?: { source: string; status: FreshnessStatusRaw }[];
  errors?: DbtError[];
}
