/**
 * dbt `catalog.json` shapes (add-catalog-support, D4): the API serves the
 * parsed artifact as-is, so these types mirror dbt's own structure —
 * relation identity under `nodes[unique_id].metadata`, warehouse column
 * types under `nodes[unique_id].columns`.
 */

export interface CatalogColumn {
  /** Warehouse data type, e.g. "DECIMAL(10,2)". */
  type: string;
  /** 1-based ordinal position within the relation; null when unknown. */
  index: number | null;
  name: string;
  comment: string | null;
}

export interface CatalogRelation {
  metadata: {
    /** Relation kind as the warehouse reports it (e.g. "TABLE", "VIEW"). */
    type: string;
    schema: string;
    name: string;
    comment: string | null;
    database: string | null;
  };
  columns: Record<string, CatalogColumn>;
}

export interface CatalogResponse {
  nodes: Record<string, CatalogRelation>;
}

/** List row derived from `nodes[unique_id].metadata` (spec: name/schema/type). */
export interface RelationRow {
  uniqueId: string;
  name: string;
  schema: string;
  type: string;
}

export function relationRows(nodes: CatalogResponse["nodes"]): RelationRow[] {
  return Object.entries(nodes).map(([uniqueId, node]) => ({
    uniqueId,
    name: node.metadata.name,
    schema: node.metadata.schema,
    type: node.metadata.type,
  }));
}

/** Detail row for one relation column, ordered by warehouse ordinal. */
export interface ColumnRow {
  /** The column's map key — the stable row identity. */
  key: string;
  name: string;
  type: string;
  comment: string;
  ordinal: number | null;
}

export function columnRows(columns: CatalogRelation["columns"]): ColumnRow[] {
  const rows = Object.entries(columns).map(([key, column]) => ({
    key,
    name: column.name,
    type: column.type,
    comment: column.comment ?? "—",
    ordinal: column.index,
  }));
  // dbt's index is the warehouse ordinal; columns missing one sort last.
  rows.sort((a, b) => (a.ordinal ?? Number.MAX_SAFE_INTEGER) - (b.ordinal ?? Number.MAX_SAFE_INTEGER));
  return rows;
}
