import { useMemo, type ReactNode } from "react";
import { DataTable, type Column } from "../../app/DataTable";
import { EmptyState } from "../../app/EmptyState";
import { FreshnessChip, type FreshnessStatus } from "../freshness/FreshnessScreen";
import { SqlBlock } from "./SqlBlock";
import type {
  CompileResult,
  DbtError,
  FreshnessResult,
  FreshnessStatusRaw,
  PreviewResult,
} from "./types";

/** Duration as the endpoint reported it, in seconds. */
function Duration({ seconds }: { seconds: number | undefined }) {
  if (seconds === undefined) return null;
  return <span className="text-xs text-muted">{seconds}s</span>;
}

/** A dbt-reported failure rendered as the action's result (spec: failures
 *  are data — node + message per entry, never an error-envelope notice, so
 *  the items are plain content: no alert role, no Retry). */
export function DbtErrors({ label, errors }: { label: string; errors: DbtError[] }) {
  return (
    <section aria-label={`${label} errors`} className="space-y-2">
      <h2 className="text-sm font-semibold">dbt reported errors</h2>
      <ul className="space-y-1">
        {errors.map((entry, index) => (
          <li key={`${entry.node}-${index}`} className="rounded border border-red-300 bg-red-50 px-3 py-2 text-sm text-red-800">
            <span className="font-medium">{entry.node}</span>
            <span className="mx-1.5" aria-hidden="true">
              —
            </span>
            <span>{entry.message}</span>
          </li>
        ))}
      </ul>
    </section>
  );
}

function dbtErrorsOr(
  label: string,
  result: { ok: boolean; errors?: DbtError[] },
  body: () => ReactNode,
) {
  if (!result.ok) return <DbtErrors label={label} errors={result.errors ?? []} />;
  return body();
}

export function CompilePanel({ result }: { result: CompileResult }) {
  return dbtErrorsOr("compile", result, () => (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-3 text-sm">
        <span className="text-muted">Environment</span>
        <span className="font-medium">{result.environment ?? "—"}</span>
        <Duration seconds={result.duration_seconds} />
      </div>
      <SqlBlock sql={result.compiled_sql ?? ""} />
    </div>
  ));
}

/** A preview row with its positional identity — rows are arbitrary query
 *  results with no id column, so the table keys them by position. */
interface KeyedRow {
  row: Record<string, unknown>;
  index: number;
}

/** Preview rows have node-dependent columns: union of the keys in order of
 *  first appearance, values stringified (objects JSON). */
function useRowColumns(rows: Record<string, unknown>[]): Column<KeyedRow>[] {
  return useMemo(() => {
    const keys: string[] = [];
    for (const row of rows) for (const key of Object.keys(row)) if (!keys.includes(key)) keys.push(key);
    return keys.map((key) => ({
      key,
      header: key,
      render: (entry: KeyedRow) => {
        const value = entry.row[key];
        if (value === null || value === undefined) return "—";
        if (typeof value === "object") return JSON.stringify(value);
        return String(value);
      },
    }));
  }, [rows]);
}

export function PreviewPanel({ result }: { result: PreviewResult }) {
  // Hooks run unconditionally: the columns hook is called whether or not
  // dbt failed (rows are simply empty then).
  const rows = result.ok ? (result.rows ?? []) : [];
  const columns = useRowColumns(rows);
  return dbtErrorsOr("preview", result, () => {
    return (
      <div className="space-y-2">
        <div className="flex flex-wrap items-center gap-3 text-sm">
          <span className="text-muted">
            {result.row_count ?? 0} row{(result.row_count ?? 0) === 1 ? "" : "s"}
          </span>
          {result.truncated ? (
            <span
              role="status"
              className="rounded-full bg-amber-100 px-2 py-0.5 text-xs font-medium text-amber-700 ring-1 ring-inset ring-amber-300"
            >
              Truncated to the response limit
            </span>
          ) : null}
          <Duration seconds={result.duration_seconds} />
        </div>
        {rows.length === 0 ? (
          <EmptyState
            title="No rows returned"
            hint="The query ran successfully and matched no rows in the dev workspace."
          />
        ) : (
          <DataTable
            caption="Preview rows"
            columns={columns}
            rows={rows.map((row, index) => ({ row, index }))}
            rowKey={(entry) => String(entry.index)}
          />
        )}
      </div>
    );
  });
}

const FRESHNESS_LABEL: Record<FreshnessStatusRaw, FreshnessStatus> = {
  pass: "Pass",
  warn: "Warn",
  error: "Error",
};

export function FreshnessPanel({ result }: { result: FreshnessResult }) {
  return dbtErrorsOr("freshness", result, () => {
    const results = result.results ?? [];
    const columns: Column<(typeof results)[number]>[] = [
      { key: "source", header: "Source", render: (entry) => entry.source },
      {
        key: "status",
        header: "Status",
        render: (entry) => <FreshnessChip status={FRESHNESS_LABEL[entry.status] ?? "Error"} />,
      },
    ];
    return (
      <div className="space-y-2">
        <div className="flex flex-wrap items-center gap-3 text-sm">
          <span className="text-muted">
            {results.length} source{results.length === 1 ? "" : "s"}
          </span>
          <Duration seconds={result.duration_seconds} />
        </div>
        {results.length === 0 ? (
          <EmptyState
            title="No sources found"
            hint="Freshness ran successfully but the project declares no sources to check."
          />
        ) : (
          <DataTable caption="Freshness results" columns={columns} rows={results} rowKey={(entry) => entry.source} />
        )}
      </div>
    );
  });
}
