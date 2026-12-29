import { useMemo, type ReactNode } from "react";

/**
 * Step-log rendering for the run detail: a compact two-column view (level |
 * message) that hides Airflow's per-line envelope — timestamp and logger
 * reference — so the message reads in one glance, plus a full view that
 * restores the raw, token-highlighted log. One parse per distinct log and
 * mode (memoized); no deps.
 */

const TOKEN =
  /(\[\d{4}-\d{2}-\d{2}[^\]]*\])|(\{[\w./-]+:\d+\})|\b(TRACE|DEBUG|INFO|NOTICE|WARNING|WARN|ERROR|CRITICAL|FATAL)\b|\b(Succeeded|succeeded|Success|success|Passed|passed|Completed|completed|Successfully|successfully)\b|\b(Failed|failed|Failure|failure|FAILURE|Errors?|errors?|Error|error)\b|\b(Warning|warning)\b/g;

/**
 * Per-group classes: timestamp, logger, success, failure, warning prose.
 * Every color below is chosen against the log's `bg-surface-alt`
 * (#f4f4f5) at ≥4.5:1: muted-strong 5.26, sky-700 5.40, amber-700 4.57,
 * red-700 5.89, green-700 4.56 — plain text-muted (4.40) and red-600
 * (4.39) fail AA there and are not used on this surface.
 */
const GROUP_CLASSES = [
  "text-muted-strong",
  "text-muted-strong",
  null,
  "text-green-700",
  "text-red-700",
  "text-amber-700",
];

/** Severity classes — stock palette, same vocabulary as the status chips. */
const LEVEL_CLASSES: Record<string, string> = {
  TRACE: "text-muted-strong",
  DEBUG: "text-sky-700",
  INFO: "text-sky-700",
  NOTICE: "text-sky-700",
  WARN: "text-amber-700",
  WARNING: "text-amber-700",
  ERROR: "text-red-700 font-medium",
  CRITICAL: "text-red-700 font-medium",
  FATAL: "text-red-700 font-medium",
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
  /** Displayed level — compact labels shorten (WARNING → WARN). */
  label: string;
  message: string;
  /** Timestamp + logger, surfaced as the row's hover title in compact view. */
  meta?: string;
}

function parseLine(line: string): LineParts {
  const match = ENVELOPE.exec(line);
  if (!match) return { level: "", label: "", message: line };
  const level = match[3];
  return {
    level,
    label: level === "WARNING" ? "WARN" : level,
    message: match[4],
    meta: `${match[1]} · ${match[2]}`,
  };
}

export type LogMode = "compact" | "full";

/** Compact two-column rows (level | message) for one log, in one pass. */
function compactRows(text: string): ReactNode[] {
  const lines = text.split("\n");
  const parsed = lines.map(parseLine);
  // Content-fit columns (border-box): each holds exactly this log's widest
  // entry plus a half-character breath — no fixed slack for short logs.
  const gutterStyle = {
    width: `${String(lines.length).length + 0.5}ch`,
    paddingRight: "0.5ch",
  };
  const levelChars = parsed.reduce((widest, part) => Math.max(widest, part.label.length), 0);
  const levelStyle = { width: `${levelChars + 0.5}ch`, paddingRight: "0.5ch" };
  return lines.map((line, index) => {
    const { level, label, message, meta } = parsed[index];
    return (
      <div key={index} className="flex min-h-5 gap-0.5" title={meta}>
        <span
          aria-hidden="true"
          style={gutterStyle}
          className="shrink-0 select-none text-right text-muted-strong tabular-nums"
        >
          {line.trim() ? index + 1 : ""}
        </span>
        <span
          style={levelStyle}
          className={`shrink-0 ${LEVEL_CLASSES[level] ?? "text-muted-strong"}`}
        >
          {label}
        </span>
        <span className="min-w-0 flex-1 whitespace-pre-wrap break-words">
          {tokenize(message)}
        </span>
      </div>
    );
  });
}

/**
 * Highlighted log body; render inside a scrollable mono container. The
 * full log renders complete — no truncation. Nodes are memoized per
 * (text, mode), so poll refreshes and parent re-renders don't re-parse a
 * possibly huge log.
 */
export function LogView({ text, mode }: { text: string; mode: LogMode }) {
  const body = useMemo(
    () => (mode === "full" ? tokenize(text) : compactRows(text)),
    [text, mode],
  );
  return <>{body}</>;
}
