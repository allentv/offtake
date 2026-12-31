import { useState } from "react";
import { LogView, type LogMode } from "./LogView";

const LOG_MODES: { mode: LogMode; label: string }[] = [
  { mode: "compact", label: "Compact" },
  { mode: "full", label: "Full" },
];

export function StepLogs({
  logs,
  selected,
  onSelect,
}: {
  logs: Record<string, string>;
  selected: string;
  onSelect: (step: string) => void;
}) {
  const steps = Object.keys(logs);
  const [mode, setMode] = useState<LogMode>("compact");

  return (
    <section className="space-y-2">
      <div className="flex items-center justify-between gap-2">
        <h2 className="text-sm font-semibold uppercase tracking-wide text-muted">Step logs</h2>
        <div className="flex gap-1" role="group" aria-label="Log detail">
          {LOG_MODES.map(({ mode: value, label }) => (
            <button
              key={value}
              type="button"
              aria-pressed={mode === value}
              title={
                value === "compact"
                  ? "Level column and message only"
                  : "Raw log with timestamps and logger names"
              }
              onClick={() => setMode(value)}
              className={
                mode === value
                  ? "rounded-full bg-accent px-2.5 py-1 text-xs font-medium text-white"
                  : "rounded-full border border-border px-2.5 py-1 text-xs font-medium hover:bg-surface-alt"
              }
            >
              {label}
            </button>
          ))}
        </div>
      </div>
      <div className="flex flex-wrap gap-2" role="group" aria-label="Steps">
        {steps.map((step) => (
          <button
            key={step}
            type="button"
            aria-pressed={selected === step}
            onClick={() => onSelect(step)}
            className={
              selected === step
                ? "rounded-full bg-accent px-2.5 py-1 text-xs font-medium text-white"
                : "rounded-full border border-border px-2.5 py-1 text-xs font-medium hover:bg-surface-alt"
            }
          >
            {step}
          </button>
        ))}
      </div>
      <div
        data-testid="step-log"
        className={`max-h-80 overflow-auto rounded-lg border border-border bg-surface-alt p-3 font-mono text-xs leading-5 ${
          mode === "full" ? "whitespace-pre" : ""
        }`}
      >
        <LogView text={logs[selected]} mode={mode} />
      </div>
    </section>
  );
}