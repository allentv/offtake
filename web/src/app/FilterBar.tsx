import type { ReactNode } from "react";

export interface FilterOption {
  value: string;
  label: string;
  /**
   * Facet this value belongs to ("Status", "Job", "Environment", …).
   * Consecutive options sharing a group render as one cluster under a small
   * muted label; options without a group render as a plain cluster. Omit
   * the field for an unlabeled bar.
   */
  group?: string;
}

/**
 * Filter-chip toolbar: toggle chips narrow the table, active values render
 * as filled chips visually distinct from available options (toggling again
 * removes them), each facet carries a muted label so chips aren't a wall of
 * peers, "Clear filters" resets every active chip in one click, and the
 * result count stays visible — announced politely to screen readers
 * (WCAG 4.1.3). `children` is a leading slot for screen-level controls
 * (e.g. a search input). Values are opaque strings — kind-splitting and
 * AND semantics live in the screen that owns `active`.
 */
export function FilterBar({
  options,
  active,
  onToggle,
  onClear,
  shown,
  total,
  noun,
  children,
}: {
  options: FilterOption[];
  active: readonly string[];
  onToggle: (value: string) => void;
  /** Reset all active values in one click; when omitted, Clear filters
   *  toggles each active value off instead. */
  onClear?: () => void;
  shown: number;
  total: number;
  noun: string;
  children?: ReactNode;
}) {
  // Cluster consecutive options by facet so each cluster can carry a label.
  const clusters: { label?: string; options: FilterOption[] }[] = [];
  for (const option of options) {
    const last = clusters[clusters.length - 1];
    if (last && last.label === option.group) {
      last.options.push(option);
    } else {
      clusters.push({ label: option.group, options: [option] });
    }
  }

  const clearAll = () => {
    if (onClear) {
      onClear();
      return;
    }
    for (const value of active) onToggle(value);
  };

  return (
    <div
      role="group"
      aria-label="Filters"
      className="flex flex-wrap items-center gap-x-4 gap-y-2 text-sm"
    >
      {children}
      {clusters.map((cluster, index) => (
        <div key={index} className="flex flex-wrap items-center gap-1.5">
          {cluster.label ? (
            <span className="text-xs font-semibold uppercase tracking-wide text-muted">
              {cluster.label}
            </span>
          ) : null}
          {cluster.options.map((option) => {
            const isActive = active.includes(option.value);
            return (
              <button
                key={option.value}
                type="button"
                aria-pressed={isActive}
                onClick={() => onToggle(option.value)}
                className={
                  isActive
                    ? "inline-flex items-center gap-1 rounded-full bg-accent px-2.5 py-1 text-xs font-medium text-white hover:bg-accent-strong"
                    : "inline-flex items-center gap-1 rounded-full border border-border bg-surface px-2.5 py-1 text-xs font-medium text-fg hover:bg-surface-alt"
                }
              >
                {option.label}
                {isActive ? <span aria-hidden="true">×</span> : null}
              </button>
            );
          })}
        </div>
      ))}
      {active.length > 0 ? (
        <button
          type="button"
          onClick={clearAll}
          className="text-xs font-medium text-accent hover:underline"
        >
          Clear filters
        </button>
      ) : null}
      <span
        aria-live="polite"
        aria-atomic="true"
        className="ml-auto text-xs text-muted"
        data-testid="filter-count"
      >
        {shown} of {total} {noun}
      </span>
    </div>
  );
}
