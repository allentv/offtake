import { CronExpressionParser } from "cron-parser";

/** Next occurrence of a cron schedule after now (cron-parser v5 API). */
export function nextRunAt(schedule: string): Date {
  return CronExpressionParser.parse(schedule, { currentDate: new Date() }).next().toDate();
}

/** Local-time `YYYY-MM-DD HH:MM` label — locale- and zone-stable. */
export function formatDateTime(date: Date): string {
  const pad = (value: number) => String(value).padStart(2, "0");
  return (
    `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ` +
    `${pad(date.getHours())}:${pad(date.getMinutes())}`
  );
}
