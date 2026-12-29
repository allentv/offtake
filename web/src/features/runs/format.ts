/**
 * Run-field formatting shared by the run history and run detail screens
 * (run-monitoring spec: trigger cause, start time, duration columns).
 * This module is the app's ONE time formatter and ONE duration formatter —
 * screens import these instead of rolling their own.
 */

const EM_DASH = "—";

/** 3930 → "1h 05m", 300 → "5m 00s", 65 → "1m 05s", 42 → "42s", null → "—" */
export function formatDuration(seconds: number | null): string {
  if (seconds === null) return EM_DASH;
  const total = Math.floor(seconds);
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const rest = total % 60;
  if (hours > 0) return `${hours}h ${String(minutes).padStart(2, "0")}m`;
  if (minutes > 0) return `${minutes}m ${String(rest).padStart(2, "0")}s`;
  return `${rest}s`;
}

/** "manual" → "Manual", "scheduled" → "Scheduled", null → "—" */
export function formatTrigger(trigger: string | null): string {
  if (!trigger) return EM_DASH;
  return trigger.charAt(0).toUpperCase() + trigger.slice(1);
}

/**
 * The app's single display format for API timestamps: UTC at minute
 * precision with an explicit zone marker — e.g. "2026-12-29 16:47 UTC".
 * One format for every screen (never toLocaleString) so the timezone is
 * always stated and output never depends on the viewer's machine locale.
 * null → "—".
 */
export function formatTimestamp(value: string | null): string {
  if (!value) return EM_DASH;
  const date = new Date(value);
  const pad = (part: number) => String(part).padStart(2, "0");
  const datePart = `${date.getUTCFullYear()}-${pad(date.getUTCMonth() + 1)}-${pad(date.getUTCDate())}`;
  const timePart = `${pad(date.getUTCHours())}:${pad(date.getUTCMinutes())}`;
  return `${datePart} ${timePart} UTC`;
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
