import { render } from "@testing-library/react";
import { Navigate, RouterProvider, createMemoryRouter } from "react-router-dom";
import { vi } from "vitest";
import App from "../../app/App";
import type { RunResultsResponse } from "./results";
import type { StepRow } from "./StepsSection";
import type { RunRow } from "./RunsList";
import { runDetailRoutes } from "./routes";

export const START = "2026-12-29T03:00:00+00:00";
export const END = "2026-12-29T03:02:00+00:00";

export const RUN: RunRow = {
  run_id: "nightly__7",
  job: "nightly",
  state: "failed",
  status: "Error",
  trigger: "scheduled",
  start_date: START,
  end_date: END,
  duration_seconds: 120,
};

/** The same run while still non-terminal — the log pane's polling fixture. */
export const LIVE_RUN: RunRow = {
  ...RUN,
  state: "queued",
  status: "Queued",
  end_date: null,
  duration_seconds: null,
};

/** The same job's next run after a rerun: still queued (F25 destination). */
export const QUEUED_RUN: RunRow = {
  ...RUN,
  run_id: "nightly__8",
  state: "queued",
  status: "Queued",
  end_date: null,
  duration_seconds: null,
};

export const STEPS: StepRow[] = [
  { task: "build", state: "failed", status: "Error", duration_seconds: 40, start_date: START },
  {
    task: "freshness",
    state: "success",
    status: "Success",
    duration_seconds: 2.5,
    start_date: "2026-12-29T03:02:00+00:00",
  },
  { task: "docs_refresh", state: null, status: "Queued", duration_seconds: null, start_date: null },
  {
    task: "snapshot_run",
    state: "skipped",
    status: "Cancelled",
    duration_seconds: null,
    start_date: null,
  },
];

export const RESULTS: RunResultsResponse = {
  run_id: "nightly__7",
  results: [
    {
      // dbt-oss shape: unique_id only — the label comes from its last segment.
      unique_id: "model.offtake.customers",
      status: "success",
      message: null,
    },
    {
      // dbt-oss test id: name sits before the trailing hash, `name` absent.
      unique_id: "test.offtake.not_null_users_id.5fb22c2710",
      status: "fail",
      message: "Expected 0 rows, got 3",
    },
    {
      unique_id: "source.offtake.raw_orders",
      name: "raw_orders",
      status: "warn",
      message: null,
    },
    {
      unique_id: "model.offtake.orders",
      name: "orders",
      status: "skipped",
      message: null,
    },
  ],
  logs: {
    run_dbt: "Running dbt run\nAll models compiled",
    load_manifest: "Fetching manifest",
  },
};

/** One canned response for the logs endpoint (status defaults to 200). */
export interface LogStub {
  status?: number;
  body: unknown;
}

/** A 200 logs-endpoint body: tail-window content plus the next offset. */
export const logBody = (content: string, nextOffset: number, truncated = false): LogStub => ({
  body: { content, next_offset: nextOffset, truncated },
});

/**
 * fetch stub for run detail: static JSON per plain endpoint URL, plus a
 * queue of responses for `.../logs/{step}` — shifted per call, the last one
 * repeating. Returns the mock and the log-request URLs it has served, in
 * order (with their `?offset=` suffix), for offset/lifecycle assertions.
 */
export function stubRunFetch(
  responses: Record<string, unknown>,
  logResponses: LogStub[] = [{ body: { content: "", next_offset: 0, truncated: false } }],
) {
  const logCalls: string[] = [];
  const mock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.includes("/logs/")) {
      logCalls.push(url);
      const next = logResponses.length > 1 ? logResponses.shift()! : logResponses[0];
      const status = next.status ?? 200;
      return {
        ok: status < 400,
        status,
        json: async () => next.body,
      } as Response;
    }
    return {
      ok: true,
      status: 200,
      json: async () => responses[url] ?? {},
    } as Response;
  });
  vi.stubGlobal("fetch", mock);
  return { mock, logCalls };
}

export function renderRun(initialEntry: string) {
  const router = createMemoryRouter(
    [
      {
        path: "/",
        element: <App />,
        children: [
          { index: true, element: <Navigate to="/runs" replace /> },
          {
            id: "orchestration",
            handle: { crumb: "Orchestration" },
            children: [
              { path: "/runs", handle: { crumb: "Runs" } },
              ...runDetailRoutes,
            ],
          },
        ],
      },
    ],
    { initialEntries: [initialEntry] },
  );
  render(<RouterProvider router={router} />);
  return router;
}