/** Lineage payload types (add-lineage-blast-radius, design D2). */

/** One node of the stripped graph — exactly the fields the API serves. */
export interface LineageNode {
  id: string;
  /** model | test | source | exposure (others tolerated with a fallback badge). */
  resource_type: string;
  name: string;
  path: string;
  materialization: string | null;
  description: string;
}

/** Parent → child edge as unique ids. */
export type LineageEdge = [string, string];

export interface LineageGraph {
  nodes: LineageNode[];
  edges: LineageEdge[];
}

/** `GET /api/runs/{run_id}/blast-radius`: dbt's persisted state diff. */
export interface BlastRadius {
  /** Unique ids dbt's `state:modified` selected. */
  modified: string[];
  /** Their closure over the manifest's child relations (modified excluded). */
  downstream: string[];
}