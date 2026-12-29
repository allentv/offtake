import type { ReactNode } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { DataTable, type Column } from "../../app/DataTable";
import { EmptyState } from "../../app/EmptyState";
import { ErrorNotice } from "../../app/ErrorNotice";
import { FilterBar } from "../../app/FilterBar";
import { useApi } from "../../app/useApi";
import {
  columnRows,
  relationRows,
  type CatalogResponse,
  type ColumnRow,
  type RelationRow,
} from "./types";

const CATALOG_API = "/api/catalog";

/** Spec: before any catalog exists the screen explains that a build
 *  produces it (API 404 → this state, never a blank or loading screen). */
const NO_CATALOG = {
  title: "No catalog yet",
  hint: "The catalog is dbt's warehouse-metadata artifact — every build writes target/catalog.json and persists it with the run's artifacts. Run a build and its relations and columns appear here.",
};

const LIST_COLUMNS: Column<RelationRow>[] = [
  {
    key: "name",
    header: "Name",
    sortable: true,
    sortValue: (row) => row.name,
    render: (row) => (
      <Link
        to={`/catalog/${encodeURIComponent(row.uniqueId)}`}
        className="text-accent hover:underline"
      >
        {row.name}
      </Link>
    ),
  },
  {
    key: "schema",
    header: "Schema",
    sortable: true,
    sortValue: (row) => row.schema,
    render: (row) => row.schema,
  },
  { key: "type", header: "Type", render: (row) => row.type },
];

const COLUMN_COLUMNS: Column<ColumnRow>[] = [
  {
    key: "name",
    header: "Name",
    sortable: true,
    sortValue: (row) => row.name,
    render: (row) => row.name,
  },
  { key: "type", header: "Data type", render: (row) => row.type },
  { key: "comment", header: "Comment", render: (row) => row.comment },
  {
    key: "ordinal",
    header: "Ordinal",
    sortable: true,
    sortValue: (row) => row.ordinal,
    render: (row) => row.ordinal ?? "—",
  },
];

/** List screen (task 4.1): every cataloged relation with name/schema/type,
 *  text-filtered through the URL (?q=) so refresh/back/share restore it. */
export function CatalogList() {
  const { data, error, errorStatus, loading, reload } = useApi<CatalogResponse>(CATALOG_API);
  const [searchParams, setSearchParams] = useSearchParams();

  const q = searchParams.get("q") ?? "";
  const rows = data ? relationRows(data.nodes) : [];

  const setQuery = (value: string) => {
    const next = new URLSearchParams(searchParams);
    if (value) next.set("q", value);
    else next.delete("q");
    // Typing replaces the history entry (JobsList convention).
    setSearchParams(next, { replace: true });
  };

  const needle = q.trim().toLowerCase();
  const visible = rows.filter((row) => {
    if (needle === "") return true;
    return (
      row.name.toLowerCase().includes(needle) ||
      row.schema.toLowerCase().includes(needle) ||
      row.type.toLowerCase().includes(needle)
    );
  });

  let content: ReactNode;
  if (error && errorStatus === 404) content = <EmptyState {...NO_CATALOG} />;
  else if (error) content = <ErrorNotice message={error} onRetry={reload} />;
  else if (loading && !data) content = <p className="text-sm text-muted">Loading catalog…</p>;
  else if (rows.length === 0) content = <EmptyState {...NO_CATALOG} />;
  else
    content = (
      <>
        <FilterBar
          options={[]}
          active={[]}
          onToggle={() => {}}
          shown={visible.length}
          total={rows.length}
          noun="relations"
        >
          <input
            type="search"
            value={q}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Search relations"
            aria-label="Search relations"
            className="w-48 rounded border border-border bg-surface px-2.5 py-1 text-sm text-fg placeholder:text-muted"
          />
        </FilterBar>
        {visible.length === 0 ? (
          <EmptyState
            title="No relations match this search"
            hint="Clear the search to see every relation in the catalog."
          />
        ) : (
          <DataTable
            caption="Catalog relations"
            columns={LIST_COLUMNS}
            rows={visible}
            rowKey={(row) => row.uniqueId}
          />
        )}
      </>
    );

  return (
    <div className="space-y-3">
      <h1 className="text-xl font-semibold">Catalog</h1>
      {content}
    </div>
  );
}

/** Detail screen (task 4.2): one relation's warehouse columns plus its
 *  metadata; loads from the same catalog payload, so a direct URL to
 *  /catalog/{unique_id} renders the same as navigating from the list. */
export function CatalogDetail() {
  const { uniqueId } = useParams();
  const { data, error, errorStatus, loading, reload } = useApi<CatalogResponse>(CATALOG_API);

  const relation = data && uniqueId !== undefined ? data.nodes[uniqueId] : undefined;

  let content: ReactNode;
  if (error && errorStatus === 404) content = <EmptyState {...NO_CATALOG} />;
  else if (error) content = <ErrorNotice message={error} onRetry={reload} />;
  else if (loading && !data) content = <p className="text-sm text-muted">Loading catalog…</p>;
  else if (!relation)
    content = (
      <EmptyState
        title="Relation not in the catalog"
        hint={`${uniqueId ?? "That relation"} is not in the catalog — it may have been removed since the last build, or the link may be stale.`}
      />
    );
  else
    content = (
      <div className="space-y-3">
        <dl className="flex flex-wrap gap-x-6 gap-y-2 text-sm">
          <div className="flex gap-1.5">
            <dt className="text-muted">Schema</dt>
            <dd>{relation.metadata.schema}</dd>
          </div>
          <div className="flex gap-1.5">
            <dt className="text-muted">Type</dt>
            <dd>{relation.metadata.type}</dd>
          </div>
          {relation.metadata.database ? (
            <div className="flex gap-1.5">
              <dt className="text-muted">Database</dt>
              <dd>{relation.metadata.database}</dd>
            </div>
          ) : null}
        </dl>
        {relation.metadata.comment ? (
          <p className="text-sm text-muted">{relation.metadata.comment}</p>
        ) : null}
        <p className="text-xs text-muted">{uniqueId}</p>
        <DataTable
          caption="Columns"
          columns={COLUMN_COLUMNS}
          rows={columnRows(relation.columns)}
          rowKey={(row) => row.key}
        />
      </div>
    );

  return (
    <div className="space-y-3">
      <h1 className="text-xl font-semibold">
        {relation?.metadata.name ?? uniqueId ?? "Catalog relation"}
      </h1>
      {content}
    </div>
  );
}
