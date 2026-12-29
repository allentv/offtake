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
