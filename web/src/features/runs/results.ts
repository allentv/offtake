export interface NodeResult {
  unique_id: string;
  /** dbt-oss run_results carry only unique_id; standard dbt adds name. */
  name?: string;
  status: string;
  message?: string | null;
}

export interface RunResultsResponse {
  run_id: string;
  results: NodeResult[] | null;
  logs: Record<string, string> | null;
}

export type Outcome = "Success" | "Failure" | "Warning" | "Skipped";

/** dbt run_results status → node-results facet (unknown status → Failure). */
const OUTCOME_BY_STATUS: Record<string, Outcome> = {
  success: "Success",
  pass: "Success",
  fail: "Failure",
  error: "Failure",
  warn: "Warning",
  skipped: "Skipped",
};

export const OUTCOME_CLASSES: Record<Outcome, string> = {
  Success: "bg-green-100 text-green-700 ring-green-300",
  Failure: "bg-red-100 text-red-700 ring-red-300",
  Warning: "bg-amber-100 text-amber-700 ring-amber-300",
  Skipped: "bg-zinc-100 text-zinc-600 ring-zinc-300",
};

/** The same outcome palette for SVG, which cannot use `bg-*` (fill only).
 *  Owned here so the outcome vocabulary and colors have exactly one home —
 *  the lineage screen's run overlay imports it. */
export const OUTCOME_SVG: Record<Outcome, { pill: string; text: string }> = {
  Success: { pill: "fill-green-100", text: "fill-green-700" },
  Failure: { pill: "fill-red-100", text: "fill-red-700" },
  Warning: { pill: "fill-amber-100", text: "fill-amber-700" },
  Skipped: { pill: "fill-zinc-100", text: "fill-zinc-600" },
};

/** Status → facet, with the unknown-status → Failure fallback in one place. */
export function nodeOutcome(entry: NodeResult): Outcome {
  return OUTCOME_BY_STATUS[entry.status.toLowerCase()] ?? "Failure";
}

/** Human label for a node: dbt-oss run_results omit `name`. */
export function nodeLabel(entry: NodeResult): string {
  if (entry.name) return entry.name;
  const parts = entry.unique_id.split(".");
  // dbt test ids end in a hash (`test.<pkg>.<name>.<hash>`) — the name is
  // the segment before it.
  if (parts[0] === "test" && parts.length >= 4) return parts[parts.length - 2];
  return parts.at(-1) || entry.unique_id;
}