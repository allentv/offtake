/**
 * Run-field formatting shared by the run history and run detail screens
 * (run-monitoring spec: trigger cause, start time, duration columns).
 */

const EM_DASH = "—";

/** 300 → "5m 00s", 65 → "1m 05s", null → "—" */
export function formatDuration(seconds: number | null): string {
  if (seconds === null) return EM_DASH;
  const total = Math.floor(seconds);
  const minutes = Math.floor(total / 60);
  const remainder = total % 60;
  return `${minutes}m ${String(remainder).padStart(2, "0")}s`;
}

/** "manual" → "Manual", "scheduled" → "Scheduled", null → "—" */
export function formatTrigger(trigger: string | null): string {
  if (!trigger) return EM_DASH;
  return trigger.charAt(0).toUpperCase() + trigger.slice(1);
}

/** ISO timestamp → locale datetime; null → "—" */
export function formatTimestamp(value: string | null): string {
  if (!value) return EM_DASH;
  return new Date(value).toLocaleString();
}

/**
 * Short display slug for an Airflow run id: the `<hhmmssffffff>` time part
 * after `T` (unique in practice), which strips the job-name and date a list
 * row already shows. Ids without that shape display unchanged; links and
 * API calls keep the full id.
 */
export function runSlug(runId: string): string {
  const timePart = /T(\d{12})$/.exec(runId);
  return timePart ? timePart[1] : runId;
}
