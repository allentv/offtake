import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Navigate, RouterProvider, createMemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../../app/App";
import { stubFetch } from "../../test/helpers";
import type { RunResultsResponse, StepRow } from "./RunDetail";
import type { RunRow } from "./RunsList";
import { runDetailRoutes } from "./routes";

afterEach(() => {
  vi.unstubAllGlobals();
});

const START = "2026-12-29T03:00:00+00:00";
const END = "2026-12-29T03:02:00+00:00";

const RUN: RunRow = {
  run_id: "nightly__7",
  job: "nightly",
  state: "failed",
  status: "Error",
  trigger: "scheduled",
  start_date: START,
  end_date: END,
  duration_seconds: 120,
};

const STEPS: StepRow[] = [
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

const RESULTS: RunResultsResponse = {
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

function renderRun(initialEntry: string) {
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
}

describe("RunDetail", () => {
  it("deep-links a run and shows the breadcrumb plus the status header", async () => {
    stubFetch({
      "/api/runs/nightly__7": { run: RUN, steps: STEPS },
      "/api/runs/nightly__7/results": RESULTS,
    });
    renderRun("/runs/nightly__7");

    expect(
      await screen.findByRole("heading", { level: 1, name: "nightly__7" }),
    ).toBeInTheDocument();

    const breadcrumb = screen.getByRole("navigation", { name: "Breadcrumb" });
    expect(within(breadcrumb).getByText("Orchestration")).toBeInTheDocument();
    expect(within(breadcrumb).getByText("Runs")).toBeInTheDocument();
    expect(within(breadcrumb).getByText("nightly__7")).toBeInTheDocument();

    expect(screen.getByText("nightly")).toBeInTheDocument();
    const detailHeader = screen
      .getByRole("heading", { level: 1, name: "nightly__7" })
      .closest("header") as HTMLElement;
    expect(
      within(detailHeader).getByText("Error", { selector: "span[data-status]" }),
    ).toBeInTheDocument();
    expect(within(detailHeader).getByText("Scheduled")).toBeInTheDocument();
    expect(
      within(detailHeader).getByText(new Date(START).toLocaleString()),
    ).toBeInTheDocument();
    expect(
      within(detailHeader).getByText(new Date(END).toLocaleString()),
    ).toBeInTheDocument();
    expect(within(detailHeader).getByText("2m 00s")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Rerun" })).toBeInTheDocument();
  });

  it("shows the ordered step timeline with per-step state and duration", async () => {
    stubFetch({
      "/api/runs/nightly__7": { run: RUN, steps: STEPS },
      "/api/runs/nightly__7/results": RESULTS,
    });
    renderRun("/runs/nightly__7");

    await screen.findByRole("heading", { level: 1, name: "nightly__7" });
    const table = screen.getByRole("table", { name: "Run steps" });
    const rows = within(table).getAllByRole("row").slice(1);

    expect(rows).toHaveLength(4);
    // API order preserved: earliest start first, never-started last.
    expect(rows[0]).toHaveTextContent("build");
    expect(rows[0]).toHaveTextContent("0m 40s");
    expect(rows[1]).toHaveTextContent("freshness");
    expect(rows[1]).toHaveTextContent("0m 02s");
    expect(rows[2]).toHaveTextContent("docs_refresh");
    expect(rows[2]).toHaveTextContent("—");
    expect(rows[3]).toHaveTextContent("snapshot_run");

    // The failed step reads as Error in the dbt Cloud vocabulary (spec).
    const failedChip = within(table).getByText("Error", {
      selector: "span[data-status]",
    });
    expect(failedChip).toHaveAttribute("data-status", "Error");
    expect(
      within(table).getAllByText("Success", { selector: "span[data-status]" }),
    ).toHaveLength(1);
  });

  it("lists node results with outcome facets and the failure reason", async () => {
    stubFetch({
      "/api/runs/nightly__7": { run: RUN, steps: STEPS },
      "/api/runs/nightly__7/results": RESULTS,
    });
    renderRun("/runs/nightly__7");

    const failure = await screen.findByText("Failure", { selector: "span[data-outcome]" });
    expect(failure).toHaveAttribute("data-outcome", "Failure");
    const row = failure.closest("tr") as HTMLElement;
    expect(within(row).getByText("not_null_users_id")).toBeInTheDocument();
    expect(within(row).getByText("Expected 0 rows, got 3")).toBeInTheDocument();

    expect(screen.getByText("Success", { selector: "span[data-outcome]" })).toBeInTheDocument();
    expect(screen.getByText("Warning", { selector: "span[data-outcome]" })).toBeInTheDocument();
    expect(screen.getByText("Skipped", { selector: "span[data-outcome]" })).toBeInTheDocument();
    // Success/failure-reason columns keep non-failures readable
    expect(
      within(row.closest("table") as HTMLElement).getAllByText("—").length,
    ).toBeGreaterThan(0);
  });

  it("explains a missing results snapshot as an empty state, not an error", async () => {
    stubFetch({
      "/api/runs/nightly__7": { run: RUN, steps: STEPS },
      "/api/runs/nightly__7/results": {
        run_id: "nightly__7",
        results: null,
        logs: null,
      },
    });
    renderRun("/runs/nightly__7");

    expect(await screen.findByText("Node results not captured")).toBeInTheDocument();
    expect(
      screen.getByText(
        "This run has no results snapshot — it may still be running, or it finished before results capture was enabled.",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    // logs: null → no log section at all
    expect(screen.queryByText("Step logs")).not.toBeInTheDocument();
    expect(screen.queryByTestId("step-log")).not.toBeInTheDocument();
  });

  it("switches the log viewer between steps", async () => {
    const user = userEvent.setup();
    stubFetch({
      "/api/runs/nightly__7": { run: RUN, steps: STEPS },
      "/api/runs/nightly__7/results": RESULTS,
    });
    renderRun("/runs/nightly__7");

    const log = await screen.findByTestId("step-log");
    expect(log).toHaveTextContent("Running dbt run");
    expect(screen.getByRole("button", { name: "run_dbt" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );

    await user.click(screen.getByRole("button", { name: "load_manifest" }));

    expect(screen.getByTestId("step-log")).toHaveTextContent("Fetching manifest");
    expect(screen.queryByText("Running dbt run")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "load_manifest" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });

  it("defaults to a level+message log and toggles to the full raw log", async () => {
    const user = userEvent.setup();
    const raw =
      "[2026-12-29T03:00:00+0000] {taskinstance.py:9} INFO - building\n" +
      "\n" +
      "[2026-12-29T03:00:01+0000] {taskinstance.py:9} WARNING - deprecated flag\n" +
      "[2026-12-29T03:00:02+0000] {taskinstance.py:9} ERROR - dbt build failed\n" +
      "Succeeded model main.customers";
    stubFetch({
      "/api/runs/nightly__7": { run: RUN, steps: STEPS },
      "/api/runs/nightly__7/results": {
        ...RESULTS,
        logs: { run_dbt: raw, load_manifest: "Fetching manifest" },
      },
    });
    renderRun("/runs/nightly__7");

    const log = await screen.findByTestId("step-log");
    // Compact default: one level column + the message, envelope hidden.
    expect(within(log).getByText("ERROR")).toHaveClass("text-red-600");
    expect(within(log).getByText("INFO")).toHaveClass("text-sky-700");
    // Levels stay short in the column: WARNING reads WARN.
    expect(within(log).getByText("WARN")).toHaveClass("text-amber-700");
    // Non-blank lines carry their 1-based number; the blank line (2) doesn't.
    for (const n of [1, 3, 4, 5]) {
      expect(within(log).getByText(String(n))).toBeInTheDocument();
    }
    expect(within(log).queryByText("2")).not.toBeInTheDocument();
    expect(log.textContent).not.toContain("WARNING");
    expect(log).toHaveTextContent("dbt build failed");
    expect(within(log).getByText("Succeeded")).toHaveClass("text-green-700");
    expect(log.textContent).not.toContain("taskinstance.py");
    expect(log.textContent).not.toContain("2026-12-29T03:00:00");
    // The envelope isn't lost: it rides on the row's hover title.
    expect(within(log).getByText("ERROR").parentElement).toHaveAttribute(
      "title",
      "2026-12-29T03:00:02+0000 · taskinstance.py:9",
    );

    // Full mode restores the raw log, still highlighted, verbatim.
    await user.click(screen.getByRole("button", { name: "Full" }));
    expect(within(log).getByText("[2026-12-29T03:00:00+0000]")).toHaveClass("text-muted");
    expect(log.textContent).toBe(raw);

    // …and back to compact.
    await user.click(screen.getByRole("button", { name: "Compact" }));
    expect(log.textContent).not.toContain("taskinstance.py");
  });

  it("truncates a log beyond 10000 characters and states the omitted count", async () => {
    const longLog = "a".repeat(12_000);
    stubFetch({
      "/api/runs/nightly__7": { run: RUN, steps: STEPS },
      "/api/runs/nightly__7/results": {
        run_id: "nightly__7",
        results: RESULTS.results,
        logs: { run_dbt: longLog, load_manifest: "Fetching manifest" },
      },
    });
    renderRun("/runs/nightly__7");

    const log = await screen.findByTestId("step-log");
    // One line → the gutter contributes exactly its line number ("1").
    expect(log.textContent).toHaveLength(10_001);
    expect(
      screen.getByText("Showing the first 10,000 characters of this log; 2000 characters omitted."),
    ).toBeInTheDocument();

    // The banner disappears on a short step log.
    await userEvent.setup().click(screen.getByRole("button", { name: "load_manifest" }));
    expect(
      screen.queryByText(
        "Showing the first 10,000 characters of this log; 2000 characters omitted.",
      ),
    ).not.toBeInTheDocument();
  });

  it("links both snapshot artifacts for download", async () => {
    stubFetch({
      "/api/runs/nightly__7": { run: RUN, steps: STEPS },
      "/api/runs/nightly__7/results": RESULTS,
    });
    renderRun("/runs/nightly__7");

    const manifest = await screen.findByRole("link", { name: "manifest.json" });
    expect(manifest).toHaveAttribute(
      "href",
      "/api/runs/nightly__7/artifacts/manifest.json",
    );
    expect(manifest).toHaveAttribute("download");

    const runResults = screen.getByRole("link", { name: "run_results.json" });
    expect(runResults).toHaveAttribute(
      "href",
      "/api/runs/nightly__7/artifacts/run_results.json",
    );
    expect(runResults).toHaveAttribute("download");
  });

  it("confirms a rerun, POSTs it, and links to the new run id", async () => {
    const user = userEvent.setup();
    const fetchMock = stubFetch({
      "/api/runs/nightly__7": { run: RUN, steps: STEPS },
      "/api/runs/nightly__7/results": RESULTS,
      "/api/runs/nightly__7/rerun": { run_id: "nightly__8" },
    });
    renderRun("/runs/nightly__7");
    await screen.findByRole("heading", { level: 1, name: "nightly__7" });

    await user.click(screen.getByRole("button", { name: "Rerun" }));
    expect(screen.getByText("Start a new run of this job?")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Confirm rerun" }));

    const link = await screen.findByRole("link", { name: "nightly__8" });
    expect(link).toHaveAttribute("href", "/runs/nightly__8");
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/runs/nightly__7/rerun",
      expect.objectContaining({ method: "POST" }),
    );
  });

  it("shows an error notice when the rerun POST fails", async () => {
    const user = userEvent.setup();
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/rerun")) {
        return {
          ok: false,
          status: 500,
          json: async () => ({
            error: { code: "trigger_failed", message: "Orchestrator rejected the rerun" },
          }),
        } as Response;
      }
      if (url.endsWith("/results")) {
        return { ok: true, status: 200, json: async () => RESULTS } as Response;
      }
      return {
        ok: true,
        status: 200,
        json: async () => ({ run: RUN, steps: STEPS }),
      } as Response;
    });
    vi.stubGlobal("fetch", fetchMock);
    renderRun("/runs/nightly__7");
    await screen.findByRole("heading", { level: 1, name: "nightly__7" });

    await user.click(screen.getByRole("button", { name: "Rerun" }));
    await user.click(screen.getByRole("button", { name: "Confirm rerun" }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Orchestrator rejected the rerun");
  });

  it("shows the 404 envelope message for an unknown run id", async () => {
    const fetchMock = vi.fn(async () =>
      ({
        ok: false,
        status: 404,
        json: async () => ({
          error: { code: "not_found", message: "Run nightly__9 not found" },
        }),
      }) as Response,
    );
    vi.stubGlobal("fetch", fetchMock);
    renderRun("/runs/nightly__9");

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Run nightly__9 not found");
  });
});
