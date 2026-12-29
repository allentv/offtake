/**
 * Ranked SVG layout + viewport math for the Lineage screen (design D3/D4).
 *
 * Hand-rolled on purpose (D3): longest-path ranking, one barycenter pass
 * each way to reduce crossings, cubic-bezier edges, and fit-to-bbox view
 * math — deterministic, dependency-free, testable in jsdom.
 */

import type { LineageEdge, LineageNode } from "./types";

export const NODE_WIDTH = 160;
export const NODE_HEIGHT = 44;
const COLUMN_GAP = 72;
const ROW_GAP = 14;

/**
 * Content viewBox: the SVG shows all of it at default zoom (the default
 * `preserveAspectRatio` fits the whole viewBox), so "inside the viewBox"
 * is exactly "visible without panning".
 */
export const VIEW = { width: 1200, height: 720 } as const;

export interface LayoutNode extends LineageNode {
  x: number;
  y: number;
}

export interface LayoutEdge {
  from: string;
  to: string;
  /** SVG path: source right-center → target left-center. */
  path: string;
}

export interface GraphLayout {
  nodes: LayoutNode[];
  edges: LayoutEdge[];
  /** Content bounds: rightmost column, tallest column. */
  width: number;
  height: number;
}

export interface BBox {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface ViewTransform {
  scale: number;
  tx: number;
  ty: number;
}

/** The default viewport: 1:1, no pan. */
export const IDENTITY: ViewTransform = { scale: 1, tx: 0, ty: 0 };

/** Max/min zoom clamps for the wheel handler. */
const MAX_SCALE = 4;
const MIN_SCALE = 0.05;

/**
 * Everything downstream of `startId` over the edge list — the highlight set
 * when a node is selected: the node itself plus its transitive children
 * (a leaf's closure is just itself).
 */
export function downstreamClosure(startId: string, edges: LineageEdge[]): Set<string> {
  const children = new Map<string, string[]>();
  for (const [from, to] of edges) {
    const bucket = children.get(from);
    if (bucket) bucket.push(to);
    else children.set(from, [to]);
  }
  const seen = new Set<string>([startId]);
  const queue: string[] = [startId];
  while (queue.length > 0) {
    for (const child of children.get(queue.shift()!) ?? []) {
      if (!seen.has(child)) {
        seen.add(child);
        queue.push(child);
      }
    }
  }
  return seen;
}

/**
 * Rank nodes by longest path from the roots (topological columns), order
 * each column by barycenter of its parents/children to reduce crossings,
 * then place columns left → right. Unknown edge endpoints are ignored;
 * a cycle (impossible in dbt manifests) parks its members after the last
 * rank instead of looping.
 */
export function layoutGraph(nodes: LineageNode[], edges: LineageEdge[]): GraphLayout {
  const known = new Map<string, LineageNode>();
  for (const node of nodes) if (!known.has(node.id)) known.set(node.id, node);

  const parents = new Map<string, string[]>();
  const children = new Map<string, string[]>();
  const indegree = new Map<string, number>();
  for (const id of known.keys()) {
    parents.set(id, []);
    children.set(id, []);
    indegree.set(id, 0);
  }
  const uniqueEdges = new Set<string>();
  const validEdges: LineageEdge[] = [];
  for (const [from, to] of edges) {
    if (!known.has(from) || !known.has(to) || from === to) continue;
    const key = `${from}\u0000${to}`;
    if (uniqueEdges.has(key)) continue;
    uniqueEdges.add(key);
    validEdges.push([from, to]);
    children.get(from)!.push(to);
    parents.get(to)!.push(from);
    indegree.set(to, indegree.get(to)! + 1);
  }

  // Kahn's algorithm with longest-path ranks.
  const rank = new Map<string, number>();
  const queue: string[] = [];
  for (const [id, degree] of indegree) {
    if (degree === 0) {
      rank.set(id, 0);
      queue.push(id);
    }
  }
  let processed = 0;
  let maxRank = 0;
  while (queue.length > 0) {
    const id = queue.shift()!;
    processed += 1;
    const current = rank.get(id)!;
    maxRank = Math.max(maxRank, current);
    for (const child of children.get(id)!) {
      rank.set(child, Math.max(rank.get(child) ?? 0, current + 1));
      const remaining = indegree.get(child)! - 1;
      indegree.set(child, remaining);
      if (remaining === 0) queue.push(child);
    }
  }
  if (processed < known.size) {
    for (const id of known.keys()) {
      if (!rank.has(id)) rank.set(id, maxRank + 1);
    }
  }

  // Bucket each rank's members in manifest order (the stable tie-break).
  const columns = new Map<number, string[]>();
  for (const id of known.keys()) {
    const at = rank.get(id)!;
    const column = columns.get(at);
    if (column) column.push(id);
    else columns.set(at, [id]);
  }
  const ranks = [...columns.keys()].sort((a, b) => a - b);

  const orderPass = (
    orderedRanks: number[],
    neighborOf: (id: string) => string[],
    neighborColumn: (rank: number) => string[],
  ) => {
    for (const at of orderedRanks) {
      const column = columns.get(at);
      const neighbors = neighborColumn(at);
      if (!column || neighbors.length === 0) continue;
      const index = new Map(neighbors.map((id, i) => [id, i]));
      const keyed = column.map((id, i) => {
        const present = neighborOf(id).filter((n) => index.has(n));
        const bary =
          present.length > 0
            ? present.reduce((sum, n) => sum + index.get(n)!, 0) / present.length
            : i;
        return { id, key: bary };
      });
      keyed.sort((a, b) => a.key - b.key); // stable: ties keep manifest order
      columns.set(at, keyed.map((entry) => entry.id));
    }
  };
  orderPass(
    ranks.slice(1),
    (id) => parents.get(id)!,
    (at) => columns.get(at - 1) ?? [],
  );
  orderPass(
    ranks.slice(0, -1).reverse(),
    (id) => children.get(id)!,
    (at) => columns.get(at + 1) ?? [],
  );

  const positioned = new Map<string, { x: number; y: number }>();
  let tallest = 0;
  for (const at of ranks) {
    const column = columns.get(at)!;
    tallest = Math.max(tallest, column.length);
    const x = at * (NODE_WIDTH + COLUMN_GAP);
    column.forEach((id, row) => positioned.set(id, { x, y: row * (NODE_HEIGHT + ROW_GAP) }));
  }

  const layoutNodes: LayoutNode[] = [];
  for (const [id, node] of known) {
    const at = positioned.get(id)!;
    layoutNodes.push({ ...node, x: at.x, y: at.y });
  }
  const layoutEdges: LayoutEdge[] = validEdges.map(([from, to]) => {
    const source = positioned.get(from)!;
    const target = positioned.get(to)!;
    const sx = source.x + NODE_WIDTH;
    const sy = source.y + NODE_HEIGHT / 2;
    const tx = target.x;
    const ty = target.y + NODE_HEIGHT / 2;
    const dx = Math.max((tx - sx) / 2, COLUMN_GAP / 2);
    return {
      from,
      to,
      path: `M ${sx} ${sy} C ${sx + dx} ${sy}, ${tx - dx} ${ty}, ${tx} ${ty}`,
    };
  });

  return {
    nodes: layoutNodes,
    edges: layoutEdges,
    width: Math.max(0, ranks.length * (NODE_WIDTH + COLUMN_GAP) - COLUMN_GAP),
    height: Math.max(0, tallest * (NODE_HEIGHT + ROW_GAP) - ROW_GAP),
  };
}

/** Union of the rects of `ids`, or null when nothing of the set is on the graph. */
export function nodeBBox(nodes: LayoutNode[], ids: ReadonlySet<string>): BBox | null {
  let minX = Infinity;
  let minY = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  for (const node of nodes) {
    if (!ids.has(node.id)) continue;
    minX = Math.min(minX, node.x);
    minY = Math.min(minY, node.y);
    maxX = Math.max(maxX, node.x + NODE_WIDTH);
    maxY = Math.max(maxY, node.y + NODE_HEIGHT);
  }
  if (!Number.isFinite(minX)) return null;
  return { x: minX, y: minY, width: maxX - minX, height: maxY - minY };
}

/**
 * Transform that fits `bbox` centered in `view` with a margin, never zooming
 * past `maxScale` (a small highlight stays at default zoom, just centered).
 * Null bbox (empty highlight) → null: the caller keeps its viewport (D4).
 */
export function fitToBBox(
  bbox: BBox | null,
  view: { width: number; height: number },
  options?: { margin?: number; maxScale?: number },
): ViewTransform | null {
  if (bbox === null) return null;
  const margin = options?.margin ?? 24;
  const width = bbox.width + margin * 2;
  const height = bbox.height + margin * 2;
  if (!(width > 0) || !(height > 0) || !(view.width > 0) || !(view.height > 0)) return null;
  const scale = Math.min(view.width / width, view.height / height, options?.maxScale ?? 1);
  return {
    scale,
    tx: view.width / 2 - scale * (bbox.x + bbox.width / 2),
    ty: view.height / 2 - scale * (bbox.y + bbox.height / 2),
  };
}

/** Wheel zoom that keeps the view center fixed, clamped to the zoom range. */
export function zoomAroundCenter(
  transform: ViewTransform,
  factor: number,
  view: { width: number; height: number },
): ViewTransform {
  const scale = Math.min(MAX_SCALE, Math.max(MIN_SCALE, transform.scale * factor));
  const ratio = scale / transform.scale;
  const cx = view.width / 2;
  const cy = view.height / 2;
  return { scale, tx: cx - ratio * (cx - transform.tx), ty: cy - ratio * (cy - transform.ty) };
}