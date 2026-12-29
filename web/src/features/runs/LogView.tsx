import type { ReactNode } from "react";

/**
 * Step-log rendering for the run detail: a compact two-column view (level |
 * message) that hides Airflow's per-line envelope — timestamp and logger
 * reference — so the message reads in one glance, plus a full view that
 * restores the raw, token-highlighted log. One pass per render; no deps.
 */

const TOKEN =
  /(\[\d{4}-\d{2}-\d{2}[^\]]*\])|(\{[\w./-]+:\d+\})|\b(TRACE|DEBUG|INFO|NOTICE|WARNING|WARN|ERROR|CRITICAL|FATAL)\b|\b(Succeeded|succeeded|Success|success|Passed|passed|Completed|completed|Successfully|successfully)\b|\b(Failed|failed|Failure|failure|FAILURE|Errors?|errors?|Error|error)\b|\b(Warning|warning)\b/g;

/** Per-group classes: timestamp, logger, success, failure, warning prose. */
const GROUP_CLASSES = [
  "text-muted",
  "text-muted",
  null,
  "text-green-700",
  "text-red-600",
  "text-amber-700",
];

/** Severity classes — stock palette, same vocabulary as the status chips. */
const LEVEL_CLASSES: Record<string, string> = {
  TRACE: "text-muted",
  DEBUG: "text-sky-700",
  INFO: "text-sky-700",
  NOTICE: "text-sky-700",
  WARN: "text-amber-700",
  WARNING: "text-amber-700",
  ERROR: "text-red-600 font-medium",
  CRITICAL: "text-red-600 font-medium",
  FATAL: "text-red-600 font-medium",
};

function tokenize(text: string): ReactNode[] {
  const nodes: ReactNode[] = [];
  let cursor = 0;
  for (const match of text.matchAll(TOKEN)) {
    const index = match.index ?? 0;
    if (index > cursor) nodes.push(text.slice(cursor, index));
    const groups = match.slice(1);
    const gi = groups.findIndex((group) => group !== undefined);
    const className =
      gi === 2 ? LEVEL_CLASSES[groups[gi] ?? ""] ?? "" : GROUP_CLASSES[gi] ?? "";
    nodes.push(
      <span key={index} className={className}>
        {match[0]}
      </span>,
    );
    cursor = index + match[0].length;
  }
  if (cursor < text.length) nodes.push(text.slice(cursor));
  return nodes;
}

/** Airflow line envelope: `[{timestamp}] {file:line} LEVEL - message`. */
const ENVELOPE = /^\[([^\]]+)\] \{([^}]+)\} ([A-Z]+) - (.*)$/;

interface LineParts {
  level: string;
  message: string;
  /** Timestamp + logger, surfaced as the row's hover title in compact view. */
  meta?: string;
}

function parseLine(line: string): LineParts {
  const match = ENVELOPE.exec(line);
  if (!match) return { level: "", message: line };
  return { level: match[3], message: match[4], meta: `${match[1]} · ${match[2]}` };
}

export type LogMode = "compact" | "full";

/** Highlighted log body; render inside a scrollable mono container. */
export function LogView({ text, mode }: { text: string; mode: LogMode }) {
  if (mode === "full") return <>{tokenize(text)}</>;
  return (
    <>
      {text.split("\n").map((line, index) => {
        const { level, message, meta } = parseLine(line);
        return (
          <div key={index} className="flex min-h-5 gap-0.5" title={meta}>
            <span
              aria-hidden="true"
              className="w-12 shrink-0 select-none pr-2 text-right text-muted tabular-nums"
            >
              {index + 1}
            </span>
            <span className={`w-16 shrink-0 ${LEVEL_CLASSES[level] ?? "text-muted"}`}>
              {level === "WARNING" ? "WARN" : level}
            </span>
            <span className="min-w-0 flex-1 whitespace-pre-wrap break-words">
              {tokenize(message)}
            </span>
          </div>
        );
      })}
    </>
  );
}
