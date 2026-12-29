export interface FilterOption {
  value: string;
  label: string;
}

/**
 * Filter-chip toolbar: toggle chips narrow the table, active chips show a
 * removable affordance (toggling again removes them), and the result count
 * stays visible (app-shell spec).
 */
export function FilterBar({
  options,
  active,
  onToggle,
  shown,
  total,
  noun,
}: {
  options: FilterOption[];
  active: readonly string[];
  onToggle: (value: string) => void;
  shown: number;
  total: number;
  noun: string;
}) {
  return (
    <div className="flex flex-wrap items-center gap-2 text-sm">
      <span className="text-muted">Filter:</span>
      {options.map((option) => {
        const isActive = active.includes(option.value);
        return (
          <button
            key={option.value}
            type="button"
            aria-pressed={isActive}
            onClick={() => onToggle(option.value)}
            className={
              isActive
                ? "inline-flex items-center gap-1 rounded-full bg-accent px-2.5 py-1 text-xs font-medium text-white"
                : "inline-flex items-center gap-1 rounded-full border border-border px-2.5 py-1 text-xs font-medium hover:bg-surface-alt"
            }
          >
            {option.label}
            {isActive ? <span aria-hidden="true">×</span> : null}
          </button>
        );
      })}
      <span className="ml-auto text-xs text-muted" data-testid="filter-count">
        {shown} of {total} {noun}
      </span>
    </div>
  );
}
