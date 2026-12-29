import { describe, expect, it } from "vitest";
import {
  NODE_HEIGHT,
  NODE_WIDTH,
  VIEW,
  downstreamClosure,
  fitToBBox,
  layoutGraph,
  nodeBBox,
  zoomAroundCenter,
  type GraphLayout,
  type LayoutNode,
} from "./graph";
import type { LineageEdge, LineageNode } from "./types";

function node(id: string, resource_type = "model"): LineageNode {
  const leaf = id.split(".").at(-1) ?? id;
  return {
    id,
    resource_type,
    name: leaf,
    path: `models/${leaf}.sql`,
    materialization: resource_type === "model" ? "table" : null,
    description: "",
  };
}

/** source → a → {b, c} → d: four ranks, a crossing-reducible diamond. */
const DIAMOND_NODES = [
  node("source.proj.raw", "source"),
  node("model.proj.a"),
  node("model.proj.b"),
  node("model.proj.c"),
  node("model.proj.d"),
];
const DIAMOND_EDGES: LineageEdge[] = [
  ["source.proj.raw", "model.proj.a"],
  ["model.proj.a", "model.proj.b"],
  ["model.proj.a", "model.proj.c"],
  ["model.proj.b", "model.proj.d"],
  ["model.proj.c", "model.proj.d"],
];

const COLUMN = NODE_WIDTH + 72;
const ROW = NODE_HEIGHT + 14;

function positionOf(layout: GraphLayout, id: string): LayoutNode {
  const found = layout.nodes.find((entry) => entry.id === id);
  if (!found) throw new Error(`node ${id} missing from layout`);
  return found;
}

describe("layoutGraph", () => {
  it("ranks by longest path from the roots and orders columns by barycenter", () => {
    const layout = layoutGraph(DIAMOND_NODES, DIAMOND_EDGES);

    // Columns: raw @0, a @1, b/c @2, d @3 — longest path, not DFS depth.
    expect(positionOf(layout, "source.proj.raw").x).toBe(0);
    expect(positionOf(layout, "model.proj.a").x).toBe(COLUMN);
    expect(positionOf(layout, "model.proj.b").x).toBe(2 * COLUMN);
    expect(positionOf(layout, "model.proj.c").x).toBe(2 * COLUMN);
    expect(positionOf(layout, "model.proj.d").x).toBe(3 * COLUMN);
    // Tied barycenters keep manifest order within the column.
    expect(positionOf(layout, "model.proj.b").y).toBe(0);
    expect(positionOf(layout, "model.proj.c").y).toBe(ROW);
    expect(positionOf(layout, "model.proj.d").y).toBe(0);
    expect(layout.width).toBe(3 * COLUMN + NODE_WIDTH);
    expect(layout.height).toBe(2 * ROW - 14); // two rows: (height + gap) + height
  });

  it("draws edges parent → child with source-right to target-left endpoints", () => {
    const layout = layoutGraph(DIAMOND_NODES, DIAMOND_EDGES);
    const edge = layout.edges.find((entry) => entry.from === "source.proj.raw");
    expect(edge?.to).toBe("model.proj.a");
    expect(edge?.path.startsWith(`M ${NODE_WIDTH} ${NODE_HEIGHT / 2}`)).toBe(true);
    expect(edge?.path.endsWith(`${COLUMN} ${NODE_HEIGHT / 2}`)).toBe(true);
    // Never the reverse direction.
    expect(layout.edges.some((entry) => entry.from === "model.proj.a" && entry.to === "source.proj.raw")).toBe(false);
  });

  it("ignores edges to unknown ids, duplicates, and self loops", () => {
    const layout = layoutGraph(
      [node("model.proj.a"), node("model.proj.b")],
      [
        ["model.proj.a", "model.proj.b"],
        ["model.proj.a", "model.proj.b"],
        ["model.proj.ghost", "model.proj.a"],
        ["model.proj.a", "model.proj.a"],
      ],
    );
    expect(layout.edges).toHaveLength(1);
    expect(layout.nodes).toHaveLength(2);
  });

  it("terminates on a cyclic input (impossible in dbt) instead of looping", () => {
    const layout = layoutGraph(
      [node("model.proj.a"), node("model.proj.b")],
      [
        ["model.proj.a", "model.proj.b"],
        ["model.proj.b", "model.proj.a"],
      ],
    );
    expect(layout.nodes).toHaveLength(2);
    expect(layout.nodes.every((entry) => Number.isFinite(entry.x) && Number.isFinite(entry.y))).toBe(true);
  });
});

describe("downstreamClosure", () => {
  it("covers the diamond below the start node", () => {
    const closure = downstreamClosure("model.proj.a", DIAMOND_EDGES);
    expect([...closure].sort()).toEqual(
      ["model.proj.a", "model.proj.b", "model.proj.c", "model.proj.d"].sort(),
    );
  });

  it("returns only the node itself for a leaf", () => {
    expect([...downstreamClosure("model.proj.d", DIAMOND_EDGES)]).toEqual(["model.proj.d"]);
  });
});

describe("fitToBBox / nodeBBox", () => {
  it("keeps the viewport on an empty highlight (no-op)", () => {
    const layout = layoutGraph(DIAMOND_NODES, DIAMOND_EDGES);
    expect(nodeBBox(layout.nodes, new Set())).toBeNull();
    expect(fitToBBox(null, VIEW)).toBeNull();
  });

  it("centers a single node inside the viewport", () => {
    const layout = layoutGraph(DIAMOND_NODES, DIAMOND_EDGES);
    const fit = fitToBBox(nodeBBox(layout.nodes, new Set(["model.proj.d"])), VIEW);
    expect(fit).not.toBeNull();
    const nodeAt = positionOf(layout, "model.proj.d");
    const x0 = fit!.tx + fit!.scale * nodeAt.x;
    const y0 = fit!.ty + fit!.scale * nodeAt.y;
    expect(x0).toBeGreaterThanOrEqual(0);
    expect(y0).toBeGreaterThanOrEqual(0);
    expect(x0 + fit!.scale * NODE_WIDTH).toBeLessThanOrEqual(VIEW.width);
    expect(y0 + fit!.scale * NODE_HEIGHT).toBeLessThanOrEqual(VIEW.height);
  });

  it("fits a 50-node blast radius of a 1,000-node graph without panning (scale check)", () => {
    const nodes: LineageNode[] = [];
    const edges: LineageEdge[] = [];
    const id = (col: number, row: number) => `model.proj.c${col}_r${row}`;
    for (let col = 0; col < 10; col++) {
      for (let row = 0; row < 100; row++) {
        nodes.push(node(id(col, row)));
        if (col > 0) edges.push([id(col - 1, row), id(col, row)]);
      }
    }
    const layout = layoutGraph(nodes, edges);
    expect(layout.nodes).toHaveLength(1000);

    const blast = new Set([id(0, 0), ...Array.from({ length: 49 }, (_, row) => id(1, row))]);
    expect(blast.size).toBe(50);
    const fit = fitToBBox(nodeBBox(layout.nodes, blast), VIEW);
    expect(fit).not.toBeNull();

    const epsilon = 1e-6;
    for (const entry of layout.nodes.filter((entry) => blast.has(entry.id))) {
      const x0 = fit!.tx + fit!.scale * entry.x;
      const y0 = fit!.ty + fit!.scale * entry.y;
      expect(x0).toBeGreaterThanOrEqual(-epsilon);
      expect(y0).toBeGreaterThanOrEqual(-epsilon);
      expect(x0 + fit!.scale * NODE_WIDTH).toBeLessThanOrEqual(VIEW.width + epsilon);
      expect(y0 + fit!.scale * NODE_HEIGHT).toBeLessThanOrEqual(VIEW.height + epsilon);
    }
  });
});

describe("zoomAroundCenter", () => {
  it("keeps the view center fixed and clamps the zoom range", () => {
    const start = { scale: 1, tx: 100, ty: 50 };
    const zoomed = zoomAroundCenter(start, 1.5, VIEW);
    const cx = VIEW.width / 2;
    const cy = VIEW.height / 2;
    const userX = (cx - start.tx) / start.scale;
    const userY = (cy - start.ty) / start.scale;
    expect(zoomed.scale * userX + zoomed.tx).toBeCloseTo(cx);
    expect(zoomed.scale * userY + zoomed.ty).toBeCloseTo(cy);

    const clamped = zoomAroundCenter({ scale: 0.05, tx: 0, ty: 0 }, 0.01, VIEW);
    expect(clamped.scale).toBe(0.05);
    const maxed = zoomAroundCenter({ scale: 4, tx: 0, ty: 0 }, 100, VIEW);
    expect(maxed.scale).toBe(4);
  });
});