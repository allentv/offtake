import { useEffect, useState } from "react";
import { useParams, useSearchParams } from "react-router-dom";
import { ErrorNotice } from "../../app/ErrorNotice";
import { apiGet, lineageApi } from "../../app/api";
import { RUN_REFRESH_MS, useApi } from "../../app/useApi";
import type { BlastRadius } from "../lineage/types";
import { NodeResultsSection } from "./NodeResultsSection";
import { RunHeader } from "./RunHeader";
import { StepLogPane } from "./StepLogPane";
import { StepsSection } from "./StepsSection";
import type { RunResultsResponse } from "./results";
import type { StepRow } from "./StepsSection";
import type { RunRow } from "./RunsList";

/** Run states worth polling (F5); terminal runs load once and stay quiet. */
const LIVE_RUN_STATES: Record<string, true> = {
  queued: true,
  starting: true,
  running: true,
};

export default function RunDetail() {
  const { runId } = useParams();
  const [searchParams, setSearchParams] = useSearchParams();
  // Poll both run endpoints only while the run is live (F5): enabled once
  // the first load reports a non-terminal state, off again the moment it
  // reaches one, so finished pages stay quiet.
  const [poll, setPoll] = useState(false);
  const runState = useApi<{ run: RunRow; steps: StepRow[] }>(`/api/runs/${runId}`, {
    refreshMs: poll ? RUN_REFRESH_MS : undefined,
  });
  const runLive =
    runState.data !== null &&
    runState.data.run.state !== null &&
    LIVE_RUN_STATES[runState.data.run.state] === true;
  const resultsState = useApi<RunResultsResponse>(`/api/runs/${runId}/results`, {
    refreshMs: runLive ? RUN_REFRESH_MS : undefined,
  });
  // One probe per run: 200 → the run recorded a state selection and earns
  // the blast-radius entry point; 404 (or any failure) hides it — no third
  // endpoint (run-monitoring spec: runs without a selection show none).
  const [hasBlastRadius, setHasBlastRadius] = useState(false);
  useEffect(() => {
    let active = true;
    setHasBlastRadius(false);
    if (!runId) return;
    apiGet<BlastRadius>(lineageApi.blastRadius(runId))
      .then(() => {
        if (active) setHasBlastRadius(true);
      })
      .catch(() => {
        // Not found (no selection) or unreachable: no action to show.
      });
    return () => {
      active = false;
    };
  }, [runId]);

  if (runLive !== poll) setPoll(runLive);

  // Step-log selection lives in the URL (F27), so ?step= deep-links work.
  const selectStep = (step: string) => {
    setSearchParams((current) => {
      const next = new URLSearchParams(current);
      next.set("step", step);
      return next;
    });
  };

  if (runState.error) return <ErrorNotice message={runState.error} onRetry={runState.reload} />;
  if (runState.data === null)
    return <p className="text-sm text-muted">Loading run…</p>;
  const { run, steps } = runState.data;
  // Selection is the ?step= param, defaulting to the first step — every
  // step in the run is selectable (D4), no longer gated on the snapshot's
  // logs map; the pane sources the live logs endpoint itself.
  const activeStep = searchParams.get("step") ?? steps[0]?.task ?? null;

  return (
    <div className="space-y-6">
      <RunHeader run={run} runId={runId} hasBlastRadius={hasBlastRadius} />

      <StepsSection steps={steps} activeStep={activeStep} onSelect={selectStep} />

      {runId !== undefined && activeStep !== null ? (
        <StepLogPane
          runId={runId}
          steps={steps.map((step) => step.task)}
          selected={activeStep}
          runLive={runLive}
          onSelect={selectStep}
        />
      ) : null}

      <NodeResultsSection
        runFailed={run.state === "failed"}
        data={resultsState.data}
        error={resultsState.error}
        onRetry={resultsState.reload}
      />

      <section className="space-y-2">
        <h2 className="text-sm font-semibold uppercase tracking-wide text-muted">Artifacts</h2>
        <div className="flex flex-wrap gap-4 text-sm">
          <a
            href={`/api/runs/${runId}/artifacts/manifest.json`}
            download
            className="text-accent underline"
          >
            manifest.json
          </a>
          <a
            href={`/api/runs/${runId}/artifacts/run_results.json`}
            download
            className="text-accent underline"
          >
            run_results.json
          </a>
        </div>
      </section>
    </div>
  );
}