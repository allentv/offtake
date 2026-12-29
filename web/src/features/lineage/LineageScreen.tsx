import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useSearchParams } from "react-router-dom";
import { EmptyState } from "../../app/EmptyState";
import { ErrorNotice } from "../../app/ErrorNotice";
import { apiGet, lineageApi } from "../../app/api";
import { useApi } from "../../app/useApi";
import {
  IDENTITY,
  NODE_HEIGHT,
  NODE_WIDTH,
  VIEW,
  downstreamClosure,
  fitToBBox,
  layoutGraph,
  nodeBBox,
  zoomAroundCenter,
  type ViewTransform,
} from "./graph";
import type { BlastRadius, LineageGraph } from "./types";
import {
  OUTCOME_SVG,
  nodeOutcome,
  type Outcome,
  type RunResultsResponse,
} from "../runs/RunDetail";

/** Per-resource-type node treatment: badge letter + palette (spec: distinct
 *  visual treatment per type, with a legend). */
const TYPE_BADGE: Record<string, { letter: string; box: string; letterFill: string; stripe: string; stroke: string }> = {
  model: { letter: "M", box: "fill-blue-50", letterFill: "fill-blue-700", stripe: "fill-blue-500", stroke: "stroke-blue-300" },
  test: { letter: "T", box: "fill-amber-50", letterFill: "fill-amber-700", stripe: "fill-amber-500", stroke: "stroke-amber-300" },
  source: { letter: "S", box: "fill-emerald-50", letterFill: "fill-emerald-700", stripe: "fill-emerald-500", stroke: "stroke-emerald-300" },
  exposure: { letter: "E", box: "fill-violet-50", letterFill: "fill-violet-700", stripe: "fill-violet-500", stroke: "stroke-violet-300" },
};
const FALLBACK_BADGE = { letter: "?", box: "fill-zinc-50", letterFill: "fill-zinc-600", stripe: "fill-zinc-400", stroke: "stroke-zinc-300" };

/** Legend/count ordering: the four spec'd types first, the rest alphabetical. */
const TYPE_ORDER = ["model", "test", "source", "exposure"];

/** Run-overlay context: one fetch per endpoint when ?run= is present; a
 *  failed blast radius (404 = no selection) simply means no run highlight. */
interface RunContext {
  blast: BlastRadius | null;
  outcomes: Record<string, Outcome>;
}

function truncate(label: string): string {
  return label.length > 18 ? `${label.slice(0, 17)}…` : label;
}

function typeRank(type: string): number {
  const at = TYPE_ORDER.indexOf(type);
  return at === -1 ? TYPE_ORDER.length : at;
}

export default function LineageScreen() {
  const [searchParams, setSearchParams] = useSearchParams();
  const selectedId = searchParams.get("node");
  const runId = searchParams.get("run");
  const { data, error, errorStatus, reload } = useApi<LineageGraph>(lineageApi.graph);
  const [runContext, setRunContext] = useState<RunContext | null>(null);
  const [transform, setTransform] = useState<ViewTransform>(IDENTITY);
  const svgRef = useRef<SVGSVGElement>(null);
  const dragRef = useRef<{ x: number; y: number; transform: ViewTransform } | null>(null);
  const draggedRef = useRef(0);

  // Run context: blast radius + outcome overlay, one request each (D5).
  useEffect(() => {
    let active = true;
    if (runId === null) {
      setRunContext(null);
      return;
    }
    setRunContext(null);
    const load = async (): Promise<RunContext> => {
      const [blast, results] = await Promise.all([
        apiGet<BlastRadius>(lineageApi.blastRadius(runId)).catch(() => null),
        apiGet<RunResultsResponse>(lineageApi.results(runId)).catch(() => null),
      ]);
      const outcomes: Record<string, Outcome> = {};
      for (const entry of results?.results ?? []) outcomes[entry.unique_id] = nodeOutcome(entry);
      return { blast, outcomes };
    };
    void load().then((context) => {
      if (active) setRunContext(context);
    });
    return () => {
      active = false;
    };
  }, [runId]);

  const layout = useMemo(() => (data === null ? null : layoutGraph(data.nodes, data.edges)), [data]);

  // Selection wins; otherwise the run's blast radius (modified + downstream)
  // is the highlight; no selection and no run → no highlight, whole graph plain.
  const highlight = useMemo(() => {
    if (selectedId !== null && data !== null) return downstreamClosure(selectedId, data.edges);
    if (runContext?.blast) {
      return new Set([...runContext.blast.modified, ...runContext.blast.downstream]);
    }
    return null;
  }, [selectedId, data, runContext]);

  const modifiedIds = selectedId === null && runContext?.blast ? new Set(runContext.blast.modified) : null;

  // Auto-fit the active highlight; an empty highlight keeps the viewport (D4).
  useEffect(() => {
    if (layout === null) return;
    const target = highlight === null ? null : nodeBBox(layout.nodes, highlight);
    const fit = fitToBBox(target, VIEW);
    if (fit !== null) setTransform(fit);
  }, [layout, highlight]);

  const selectNode = useCallback(
    (id: string) => {
      setSearchParams((current) => {
        const next = new URLSearchParams(current);
        if (current.get("node") === id) next.delete("node");
        else next.set("node", id);
        return next;
      });
    },
    [setSearchParams],
  );

  const counts = useMemo(() => {
    if (highlight === null || layout === null) return null;
    const tally = new Map<string, number>();
    for (const node of layout.nodes) {
      if (highlight.has(node.id)) tally.set(node.resource_type, (tally.get(node.resource_type) ?? 0) + 1);
    }
    return [...tally.entries()]
      .sort(([a, countA], [b, countB]) => typeRank(a) - typeRank(b) || countA - countB)
      .map(([type, count]) => ({ type, count, label: count === 1 ? type : `${type}s` }));
  }, [highlight, layout]);

  const legendTypes = useMemo(() => {
    const present = new Set((data?.nodes ?? []).map((node) => node.resource_type));
    const extra = [...present].filter((type) => !TYPE_ORDER.includes(type)).sort();
    return [...TYPE_ORDER.filter((type) => present.has(type)), ...extra];
  }, [data]);

  // Memoized layers: pan/zoom re-renders only the transform attribute.
  const edgesLayer = useMemo(() => {
    if (layout === null) return null;
    return (
      <g data-testid="lineage-edges">
        {layout.edges.map((edge) => {
          const lit = highlight !== null && highlight.has(edge.from) && highlight.has(edge.to);
          return (
            <path
              key={`${edge.from}->${edge.to}`}
              d={edge.path}
              data-testid="lineage-edge"
              fill="none"
              strokeWidth={lit ? 2 : 1}
              className={lit ? "stroke-blue-400" : "stroke-border"}
              opacity={highlight !== null && !lit ? 0.25 : 1}
            />
          );
        })}
      </g>
    );
  }, [layout, highlight]);

  const nodesLayer = useMemo(() => {
    if (layout === null) return null;
    return layout.nodes.map((node) => {
      const badge = TYPE_BADGE[node.resource_type] ?? FALLBACK_BADGE;
      const lit = highlight !== null && highlight.has(node.id);
      const isModified = modifiedIds !== null && modifiedIds.has(node.id);
      const dimmed = highlight !== null && !lit;
      const outcome = runContext?.outcomes[node.id];
      const outline = isModified
        ? "stroke-amber-600 stroke-2"
        : lit
          ? "stroke-blue-600 stroke-2"
          : badge.stroke;
      return (
        <g
          key={node.id}
          data-testid="lineage-node"
          data-node-id={node.id}
          data-resource-type={node.resource_type}
          data-highlighted={lit ? "true" : "false"}
          data-modified={isModified ? "true" : "false"}
          data-outcome={outcome ?? undefined}
          transform={`translate(${node.x} ${node.y})`}
          opacity={dimmed ? 0.3 : 1}
          role="button"
          tabIndex={0}
          aria-label={`${node.name} (${node.resource_type})`}
          className="cursor-pointer focus:outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent"
          onClick={() => {
            if (draggedRef.current <= 3) selectNode(node.id);
          }}
          onKeyDown={(event) => {
            if (event.key === "Enter" || event.key === " ") {
              event.preventDefault();
              selectNode(node.id);
            }
          }}
        >
          <title>{`${node.name} — ${node.path}${node.description ? `\n${node.description}` : ""}`}</title>
          <rect
            width={NODE_WIDTH}
            height={NODE_HEIGHT}
            rx={8}
            strokeDasharray={isModified ? "5 3" : undefined}
            className={`fill-surface ${outline}`}
          />
          <rect width={4} height={NODE_HEIGHT} rx={2} className={badge.stripe} />
          <rect x={10} y={6} width={14} height={14} rx={3} className={badge.box} />
          <text x={17} y={17} textAnchor="middle" className={`${badge.letterFill} text-[9px] font-semibold`}>
            {badge.letter}
          </text>
          <text x={30} y={17} className="fill-fg text-[11px]">
            {truncate(node.name)}
          </text>
          {outcome ? (
            <g data-outcome-pill={outcome}>
              <rect x={30} y={26} width={52} height={14} rx={7} className={OUTCOME_SVG[outcome].pill} />
              <text x={56} y={36} textAnchor="middle" className={`${OUTCOME_SVG[outcome].text} text-[9px] font-medium`}>
                {outcome}
              </text>
            </g>
          ) : null}
        </g>
      );
    });
  }, [layout, highlight, modifiedIds, runContext, selectNode]);

  const userUnitsPerClientPx = (): number => {
    const rect = svgRef.current?.getBoundingClientRect();
    if (!rect || rect.width <= 0 || rect.height <= 0) return 1;
    return Math.max(VIEW.width / rect.width, VIEW.height / rect.height);
  };

  let content: ReactNode;
  if (error && errorStatus === 404) {
    content = (
      <EmptyState
        title="No lineage yet"
        hint="The lineage graph is rendered from a persisted manifest — it appears after the first run snapshot (or a published prod artifact) carries one."
      />
    );
  } else if (error) {
    content = <ErrorNotice message={error} onRetry={reload} />;
  } else if (layout === null) {
    content = <p className="text-sm text-muted">Loading lineage…</p>;
  } else {
    content = (
      <div className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <ul
            className="flex flex-wrap items-center gap-3 text-xs text-muted"
            data-testid="lineage-legend"
          >
            {legendTypes.map((type) => {
              const badge = TYPE_BADGE[type] ?? FALLBACK_BADGE;
              return (
                <li key={type} className="flex items-center gap-1.5">
                  <span
                    className={`inline-flex h-4 w-4 items-center justify-center rounded-sm text-[9px] font-semibold ring-1 ring-inset ring-border ${badge.box} ${badge.letterFill}`}
                  >
                    {badge.letter}
                  </span>
                  {`${type.charAt(0).toUpperCase()}${type.slice(1)}s`}
                </li>
              );
            })}
          </ul>
          <div className="flex flex-wrap items-center gap-2 text-sm">
            {counts !== null ? (
              <div className="flex flex-wrap items-center gap-2" data-testid="lineage-counts">
                {counts.map((entry) => (
                  <span
                    key={entry.type}
                    className="rounded-full bg-surface-alt px-2 py-0.5 text-xs font-medium ring-1 ring-border"
                  >
                    {entry.count} {entry.label}
                  </span>
                ))}
              </div>
            ) : null}
            {selectedId !== null ? (
              <button
                type="button"
                onClick={() =>
                  setSearchParams((current) => {
                    const next = new URLSearchParams(current);
                    next.delete("node");
                    return next;
                  })
                }
                className="rounded border border-border px-2 py-0.5 text-xs font-medium hover:bg-surface-alt"
              >
                Clear selection
              </button>
            ) : null}
          </div>
        </div>
        {runId !== null ? (
          <p className="text-xs text-muted" data-testid="lineage-run-context">
            Run context: {runId}
            {runContext?.blast
              ? ` — ${runContext.blast.modified.length} modified, ${runContext.blast.downstream.length} downstream`
              : ""}
          </p>
        ) : null}
        <svg
          ref={svgRef}
          viewBox={`0 0 ${VIEW.width} ${VIEW.height}`}
          aria-label="Lineage graph"
          className="h-[70vh] min-h-[400px] w-full touch-none rounded-lg border border-border bg-surface select-none"
          onWheel={(event) => {
            const factor = event.deltaY < 0 ? 1.15 : 1 / 1.15;
            setTransform((current) => zoomAroundCenter(current, factor, VIEW));
          }}
          onPointerDown={(event) => {
            if (event.button !== 0) return;
            draggedRef.current = 0;
            dragRef.current = { x: event.clientX, y: event.clientY, transform };
          }}
          onPointerMove={(event) => {
            const drag = dragRef.current;
            if (!drag) return;
            const units = userUnitsPerClientPx();
            draggedRef.current += Math.abs(event.movementX) + Math.abs(event.movementY);
            setTransform({
              scale: drag.transform.scale,
              tx: drag.transform.tx + (event.clientX - drag.x) * units,
              ty: drag.transform.ty + (event.clientY - drag.y) * units,
            });
          }}
          onPointerUp={() => {
            dragRef.current = null;
          }}
          onPointerLeave={() => {
            dragRef.current = null;
          }}
        >
          <g transform={`translate(${transform.tx} ${transform.ty}) scale(${transform.scale})`}>
            {edgesLayer}
            {nodesLayer}
          </g>
        </svg>
      </div>
    );
  }

  return (
    <div className="space-y-3">
      <h1 className="text-xl font-semibold">Lineage</h1>
      {content}
    </div>
  );
}