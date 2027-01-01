import { type ReactNode, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { ErrorNotice } from "../../app/ErrorNotice";
import { FreshnessPanel, CompilePanel, PreviewPanel } from "./panels";
import type { CompileResult, FreshnessResult, PreviewResult } from "./types";
import { useExecute } from "./useExecute";

const inputClass =
  "w-full rounded border border-border bg-surface px-2.5 py-1 text-sm text-fg placeholder:text-muted";
const buttonClass =
  "rounded border border-border bg-surface px-3 py-1.5 text-sm font-medium hover:bg-surface-alt disabled:cursor-not-allowed disabled:opacity-50";

/** Server bounds for the preview limit (develop spec): default 100. */
const DEFAULT_LIMIT = 100;

interface ActionBlockProps {
  label: string;
  /** The bound the server enforces, surfaced while a request is pending. */
  boundSeconds: number;
  pending: boolean;
  error: { message: string } | null;
  onRetry: () => void;
  children?: ReactNode;
}

/** One action's outcome: pending status → envelope error (with Retry) →
 *  the result panel (whose own sections treat dbt failures as data). The
 *  labelled region wraps only an actual result — an envelope error renders
 *  on its own, never inside a "result" region. */
function ActionBlock({ label, boundSeconds, pending, error, onRetry, children }: ActionBlockProps) {
  if (!pending && !error && !children) return null;
  return (
    <div className="space-y-2">
      {pending ? (
        <p role="status" className="text-sm text-muted">
          Running {label}… bounded to {boundSeconds}s server-side.
        </p>
      ) : null}
      {error ? (
        <ErrorNotice title={`Couldn’t run ${label}:`} message={error.message} onRetry={onRetry} />
      ) : null}
      {children ? <section aria-label={`${label} result`}>{children}</section> : null}
    </div>
  );
}

/**
 * Develop screen (add-develop-screen): exact-name compile / preview /
 * freshness against the ratified /api/develop/* contracts. Explicit actions
 * only — editing inputs never executes; one request per action at a time
 * (supersede + abort); dbt failures render as data, envelopes through
 * ErrorNotice with Retry. Read-only: no build or run control exists here.
 */
export default function DevelopScreen() {
  const [params] = useSearchParams();
  const [node, setNode] = useState(() => params.get("node") ?? "");
  const [limitText, setLimitText] = useState(String(DEFAULT_LIMIT));
  const [source, setSource] = useState("");

  const compile = useExecute<CompileResult>("/api/develop/compile");
  const preview = useExecute<PreviewResult>("/api/develop/preview");
  const freshness = useExecute<FreshnessResult>("/api/develop/freshness");

  const hasNode = node.trim().length > 0;
  // Blank limit falls back to the documented default; a set value goes to
  // the server as typed — its bound (invalid_limit envelope) is the one
  // validation authority.
  const limit = limitText.trim() === "" ? DEFAULT_LIMIT : Number(limitText);

  const runCompile = () => {
    compile.run({ select: node.trim() });
  };
  const runPreview = () => {
    preview.run({ select: node.trim(), limit });
  };
  const runFreshness = () => {
    const trimmed = source.trim();
    freshness.run(trimmed === "" ? {} : { select: trimmed });
  };

  return (
    <div className="space-y-4">
      <h1 className="text-xl font-semibold">Develop</h1>
      <form className="max-w-2xl space-y-3">
        <div>
          <label htmlFor="develop-node" className="mb-1 block text-sm font-medium">
            Node name
          </label>
          <input
            id="develop-node"
            type="text"
            value={node}
            onChange={(event) => setNode(event.target.value)}
            placeholder="Exact manifest name (e.g. my_model)"
            className={inputClass}
          />
          <p className="mt-1 text-xs text-muted">
            An exact node name — selection expressions and SQL are rejected by the server.
          </p>
        </div>
        <div className="flex flex-wrap gap-4">
          <div>
            <label htmlFor="develop-limit" className="mb-1 block text-sm font-medium">
              Preview limit
            </label>
            <input
              id="develop-limit"
              type="number"
              min={1}
              max={1000}
              value={limitText}
              onChange={(event) => setLimitText(event.target.value)}
              className={`${inputClass} w-28`}
            />
          </div>
          <div className="min-w-56 flex-1">
            <label htmlFor="develop-source" className="mb-1 block text-sm font-medium">
              Source (freshness)
            </label>
            <input
              id="develop-source"
              type="text"
              value={source}
              onChange={(event) => setSource(event.target.value)}
              placeholder="Optional — blank checks all sources"
              className={inputClass}
            />
          </div>
        </div>
        <div className="flex flex-wrap gap-2">
          <button type="button" className={buttonClass} onClick={runCompile} disabled={!hasNode}>
            Compile
          </button>
          <button type="button" className={buttonClass} onClick={runPreview} disabled={!hasNode}>
            Preview
          </button>
          <button type="button" className={buttonClass} onClick={runFreshness}>
            Freshness
          </button>
        </div>
      </form>

      <ActionBlock
        label="compile"
        boundSeconds={60}
        pending={compile.pending}
        error={compile.error}
        onRetry={compile.retry}
      >
        {compile.result ? <CompilePanel result={compile.result} /> : null}
      </ActionBlock>
      <ActionBlock
        label="preview"
        boundSeconds={120}
        pending={preview.pending}
        error={preview.error}
        onRetry={preview.retry}
      >
        {preview.result ? <PreviewPanel result={preview.result} /> : null}
      </ActionBlock>
      <ActionBlock
        label="freshness"
        boundSeconds={120}
        pending={freshness.pending}
        error={freshness.error}
        onRetry={freshness.retry}
      >
        {freshness.result ? <FreshnessPanel result={freshness.result} /> : null}
      </ActionBlock>
    </div>
  );
}
