import { useState, type ReactNode } from "react";

/**
 * A sortable cell value: numbers compare numerically, ISO strings and plain
 * text compare as text; null/undefined/"" sort last in both directions.
 */
export type SortValue = string | number | null | undefined;

interface ColumnBase<T> {
  key: string;
  header: string;
  render: (row: T) => ReactNode;
  /** Clamp this cell to three lines with word breaks — for long,
   *  multi-line message cells (contents beyond line 3 stay scrollable? no:
   *  they're hidden; link or title them from the screen if they matter). */
  clamp?: boolean;
}

/**
 * Column definition. `sortable` requires a `sortValue` accessor (the
 * rendered output is React, so sorting needs an explicit comparable value);
 * tables without sortable columns render exactly as before.
 */
export type Column<T> = ColumnBase<T> &
  (
    | { sortable: true; sortValue: (row: T) => SortValue }
    | { sortable?: false; sortValue?: (row: T) => SortValue }
  );

export type SortDir = "asc" | "desc";

/** Current sort: a column key with a direction, or null when unsorted. */
export type SortState = { key: string; dir: SortDir } | null;

function compareValues(a: SortValue, b: SortValue): number {
  if (typeof a === "number" && typeof b === "number") return a - b;
  // numeric-aware so "item 9" < "item 10"; case/punctuation-insensitive;
  // ISO-8601 strings still order chronologically.
  return String(a).localeCompare(String(b), undefined, {
    numeric: true,
    sensitivity: "base",
  });
}

/** Stable client-side sort — the one comparator the table and its callers
 *  share (exported so a screen can sort the full filtered set before
 *  paginating, then hand each page to the table with the `sort` prop).
 *  Equal keys keep their input order, missing values sort last regardless
 *  of direction; a null sort leaves rows untouched. */
export function sortRows<T>(rows: T[], columns: Column<T>[], sort: SortState): T[] {
  if (!sort) return rows;
  const column = columns.find((entry) => entry.key === sort.key);
  if (!column?.sortable) return rows;
  const sortValue = column.sortValue;
  const factor = sort.dir === "asc" ? 1 : -1;
  const indexed = rows.map((row, index) => ({ row, index, value: sortValue(row) }));
  indexed.sort((a, b) => {
    const aMissing = a.value === null || a.value === undefined || a.value === "";
    const bMissing = b.value === null || b.value === undefined || b.value === "";
    if (aMissing || bMissing) {
      if (aMissing && bMissing) return a.index - b.index;
      return aMissing ? 1 : -1;
    }
    return factor * compareValues(a.value, b.value) || a.index - b.index;
  });
  return indexed.map((entry) => entry.row);
}

/** Sort-direction glyph for a sortable header: neutral pair when unsorted,
 *  single chevron once sorted. Decorative — state is on the header's
 *  aria-sort. */
function SortIcon({ dir }: { dir: SortDir | "none" }) {
  const stroke = {
    width: "10",
    height: "10",
    viewBox: "0 0 10 10",
    fill: "none",
    stroke: "currentColor",
    strokeWidth: "1.5",
    strokeLinecap: "round",
    strokeLinejoin: "round",
    "aria-hidden": true,
  } as const;
  if (dir === "asc") {
    return (
      <svg {...stroke}>
        <path d="M2 6.5 5 3.5l3 3" />
      </svg>
    );
  }
  if (dir === "desc") {
    return (
      <svg {...stroke}>
        <path d="M2 3.5 5 6.5l3-3" />
      </svg>
    );
  }
  return (
    <svg {...stroke}>
      <path d="M2.5 4 5 1.5 7.5 4M2.5 6 5 8.5 7.5 6" />
    </svg>
  );
}

/** Dense data table primitive shared by every list screen. */
export function DataTable<T>({
  columns,
  rows,
  rowKey,
  caption,
  sort: controlledSort,
  onSortChange,
}: {
  columns: Column<T>[];
  rows: T[];
  rowKey: (row: T) => string;
  caption: string;
  /**
   * Controlled sort: pass BOTH `sort` and `onSortChange` to own the sort
   * state outside the table (sort the full filtered set with the exported
   * `sortRows`, paginate, then pass the current page as `rows`); pass
   * NEITHER for the table's built-in state. Header clicks emit the next
   * state (`null` → asc → desc → asc) and never mutate hidden state.
   */
  sort?: SortState;
  onSortChange?: (sort: SortState) => void;
}) {
  const [internalSort, setInternalSort] = useState<SortState>(null);
  const sort =
    controlledSort !== undefined && onSortChange !== undefined ? controlledSort : internalSort;

  const requestSort = (key: string) => {
    const next: SortState =
      sort?.key === key
        ? { key, dir: sort.dir === "asc" ? "desc" : "asc" }
        : { key, dir: "asc" };
    if (controlledSort !== undefined && onSortChange !== undefined) onSortChange(next);
    else setInternalSort(next);
  };

  const sortedRows = sort ? sortRows(rows, columns, sort) : rows;

  return (
    <div className="overflow-x-auto rounded-lg border border-border">
      <table className="w-full border-collapse text-sm">
        <caption className="sr-only">{caption}</caption>
        <thead>
          <tr className="border-b border-border bg-surface-alt text-left text-xs uppercase tracking-wide text-muted-strong">
            {columns.map((column) => {
              const dir: SortDir | "none" =
                sort && sort.key === column.key ? sort.dir : "none";
              const ariaSort = !column.sortable
                ? undefined
                : dir === "asc"
                  ? "ascending"
                  : dir === "desc"
                    ? "descending"
                    : "none";
              return (
                <th
                  key={column.key}
                  scope="col"
                  aria-sort={ariaSort}
                  className="px-3 py-2 font-semibold"
                >
                  {column.sortable ? (
                    <button
                      type="button"
                      onClick={() => requestSort(column.key)}
                      className={`-mx-1 inline-flex items-center gap-1 rounded px-1 hover:text-fg ${
                        dir !== "none" ? "text-fg" : ""
                      }`}
                    >
                      {column.header}
                      <SortIcon dir={dir} />
                    </button>
                  ) : (
                    column.header
                  )}
                </th>
              );
            })}
          </tr>
        </thead>
        <tbody>
          {sortedRows.map((row) => (
            <tr key={rowKey(row)} className="border-b border-border last:border-0">
              {columns.map((column) => (
                <td key={column.key} className="px-3 py-1.5">
                  {column.clamp ? (
                    <div className="max-w-xl line-clamp-3 break-words">
                      {column.render(row)}
                    </div>
                  ) : (
                    column.render(row)
                  )}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
