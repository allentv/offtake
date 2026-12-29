import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Navigate, RouterProvider, createMemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../../app/App";
import { routes } from "../../app/router";
import { RUN_REFRESH_MS } from "../../app/useApi";
import { stubFetch } from "../../test/helpers";
import type { RunResultsResponse, StepRow } from "./RunDetail";
import type { RunRow } from "./RunsList";
import { runDetailRoutes } from "./routes";

afterEach(() => {
  vi.useRealTimers();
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

/** The same job's next run after a rerun: still queued (F25 destination). */
const QUEUED_RUN: RunRow = {
  ...RUN,
  run_id: "nightly__8",
  state: "queued",
  status: "Queued",
  end_date: null,
  duration_seconds: null,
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
  return router;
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
    expect(within(detailHeader).getByText("2026-12-29 03:00 UTC")).toBeInTheDocument();
    expect(within(detailHeader).getByText("2026-12-29 03:02 UTC")).toBeInTheDocument();
    expect(within(detailHeader).getByText("2m 00s")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Rerun" })).toBeInTheDocument();
    // The Job value links to the job detail page (F7).
    expect(screen.getByRole("link", { name: "nightly" })).toHaveAttribute(
      "href",
      "/jobs/nightly",
    );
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
    expect(rows[0]).toHaveTextContent("40s");
    expect(rows[1]).toHaveTextContent("freshness");
    expect(rows[1]).toHaveTextContent("2s");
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

  it("lists node results with outcome facets, failures first, and a Message column", async () => {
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
    // The column names what it holds — messages, not only failures (F19).
    const table = screen.getByRole("table", { name: "Node results" });
    expect(within(table).getByRole("columnheader", { name: "Message" })).toBeInTheDocument();
    expect(
      within(table).queryByRole("columnheader", { name: "Failure reason" }),
    ).not.toBeInTheDocument();

    // Failed nodes lead the table; the rest keep their input order (F19).
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(4);
    expect(rows[0]).toHaveTextContent("not_null_users_id");
    expect(rows[1]).toHaveTextContent("customers");
    expect(rows[2]).toHaveTextContent("raw_orders");
    expect(rows[3]).toHaveTextContent("orders");

    // Non-failure messages still read as an em dash.
    expect(within(table).getAllByText("—").length).toBeGreaterThan(0);
  });

  const STEP_LEVEL_HINT =
    "All nodes passed — the failure occurred at the step level. Check the step logs above.";

  it("hints at the step level when a failed run's nodes all passed", async () => {
    stubFetch({
      "/api/runs/nightly__7": { run: RUN, steps: STEPS },
      "/api/runs/nightly__7/results": {
        run_id: "nightly__7",
        results: [
          { unique_id: "model.offtake.customers", status: "success", message: null },
          {
            unique_id: "source.offtake.raw_orders",
            name: "raw_orders",
            status: "warn",
            message: null,
          },
        ],
        logs: null,
      },
    });
    renderRun("/runs/nightly__7");

    expect(await screen.findByText(STEP_LEVEL_HINT)).toBeInTheDocument();
  });

  it("hides the step-level hint when a node itself failed", async () => {
    stubFetch({
      "/api/runs/nightly__7": { run: RUN, steps: STEPS },
      "/api/runs/nightly__7/results": RESULTS,
    });
    renderRun("/runs/nightly__7");

    await screen.findByText("Failure", { selector: "span[data-outcome]" });
    expect(screen.queryByText(STEP_LEVEL_HINT)).not.toBeInTheDocument();
  });

  it("hides the step-level hint when the run did not fail", async () => {
    stubFetch({
      "/api/runs/nightly__7": {
        run: { ...RUN, state: "success", status: "Success" },
        steps: STEPS,
      },
      "/api/runs/nightly__7/results": {
        run_id: "nightly__7",
        results: [{ unique_id: "model.offtake.customers", status: "success", message: null }],
        logs: null,
      },
    });
    renderRun("/runs/nightly__7");

    const heading = await screen.findByRole("heading", { level: 1, name: "nightly__7" });
    const detailHeader = heading.closest("header") as HTMLElement;
    expect(within(detailHeader).getByText("Success", { selector: "span[data-status]" })).toBeInTheDocument();
    expect(screen.queryByText(STEP_LEVEL_HINT)).not.toBeInTheDocument();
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
    // ERROR reads red-700 (5.89:1 on the log surface), never red-600.
    expect(within(log).getByText("ERROR")).toHaveClass("text-red-700");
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
    expect(within(log).getByText("[2026-12-29T03:00:00+0000]")).toHaveClass(
      "text-muted-strong",
    );
    expect(log.textContent).toBe(raw);

    // …and back to compact.
    await user.click(screen.getByRole("button", { name: "Compact" }));
    expect(log.textContent).not.toContain("taskinstance.py");
  });

  it("renders a log past 12000 characters in full, with no truncation banner", async () => {
    const longLog =
      Array.from({ length: 24 }, () => "x".repeat(500)).join("\n") + "\nlog tail marker";
    expect(longLog.length).toBeGreaterThan(12_000);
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
    // The tail of the log renders — the last characters are present…
    expect(within(log).getByText("log tail marker")).toBeInTheDocument();
    expect(log.textContent?.endsWith("log tail marker")).toBe(true);
    // …and there is no truncation banner anywhere on the screen.
    expect(screen.queryByText(/characters omitted/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Showing the first/)).not.toBeInTheDocument();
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

  it("confirms a rerun, POSTs it, and lands on the new run's page", async () => {
    const user = userEvent.setup();
    const fetchMock = stubFetch({
      "/api/runs/nightly__7": { run: RUN, steps: STEPS },
      "/api/runs/nightly__7/results": RESULTS,
      "/api/runs/nightly__7/rerun": { run_id: "nightly__8" },
      "/api/runs/nightly__8": { run: QUEUED_RUN, steps: [] },
      "/api/runs/nightly__8/results": { run_id: "nightly__8", results: null, logs: null },
    });
    const router = renderRun("/runs/nightly__7");
    await screen.findByRole("heading", { level: 1, name: "nightly__7" });

    await user.click(screen.getByRole("button", { name: "Rerun" }));
    expect(screen.getByText("Start a new run of this job?")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Confirm rerun" }));

    // The new run's own detail page shows its identifier and state (F25).
    expect(
      await screen.findByRole("heading", { level: 1, name: "nightly__8" }),
    ).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/runs/nightly__8");
    expect(screen.getByText("Queued", { selector: "span[data-status]" })).toBeInTheDocument();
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
    expect(alert).toHaveTextContent("Couldn’t rerun: Orchestrator rejected the rerun");
    // Inline beside the Rerun control — the failure never replaces the screen.
    expect(screen.getByRole("heading", { level: 1, name: "nightly__7" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Rerun" })).toBeInTheDocument();
  });

  it("opens rerun confirm on Cancel focus; Escape and Cancel restore focus to Rerun", async () => {
    const user = userEvent.setup();
    stubFetch({
      "/api/runs/nightly__7": { run: RUN, steps: STEPS },
      "/api/runs/nightly__7/results": RESULTS,
    });
    renderRun("/runs/nightly__7");
    await screen.findByRole("heading", { level: 1, name: "nightly__7" });

    await user.click(screen.getByRole("button", { name: "Rerun" }));
    // Focus lands on Cancel — never on Confirm.
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Cancel" }));
    expect(document.activeElement).not.toBe(
      screen.getByRole("button", { name: "Confirm rerun" }),
    );

    await user.keyboard("{Escape}");
    expect(screen.queryByText("Start a new run of this job?")).not.toBeInTheDocument();
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Rerun" }));

    await user.click(screen.getByRole("button", { name: "Rerun" }));
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByText("Start a new run of this job?")).not.toBeInTheDocument();
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Rerun" }));
  });

  it("disables the rerun confirm while the POST is in flight", async () => {
    const user = userEvent.setup();
    // This POST never settles in-test, so the control stays in its
    // in-flight state while a repeat click is attempted.
    const pendingPost = new Promise<Response>(() => {});
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/rerun")) return pendingPost;
      if (url === "/api/runs/nightly__7") {
        return {
          ok: true,
          status: 200,
          json: async () => ({ run: RUN, steps: STEPS }),
        } as Response;
      }
      if (url === "/api/runs/nightly__7/results") {
        return { ok: true, status: 200, json: async () => RESULTS } as Response;
      }
      return {
        ok: false,
        status: 404,
        json: async () => ({ error: { code: "not_found", message: `unexpected ${url}` } }),
      } as Response;
    });
    vi.stubGlobal("fetch", fetchMock);
    renderRun("/runs/nightly__7");
    await screen.findByRole("heading", { level: 1, name: "nightly__7" });

    await user.click(screen.getByRole("button", { name: "Rerun" }));
    await user.click(screen.getByRole("button", { name: "Confirm rerun" }));

    const busy = screen.getByRole("button", { name: "Rerunning…" });
    expect(busy).toBeDisabled();
    fireEvent.click(busy); // repeat click while in flight → no second request
    const rerunPosts = fetchMock.mock.calls.filter(([input]) =>
      String(input).endsWith("/rerun"),
    );
    expect(rerunPosts).toHaveLength(1);
  });

  it("selects a step's log from the steps table and writes ?step= to the URL", async () => {
    const user = userEvent.setup();
    stubFetch({
      "/api/runs/nightly__7": { run: RUN, steps: STEPS },
      "/api/runs/nightly__7/results": {
        run_id: "nightly__7",
        results: RESULTS.results,
        logs: { build: "build step log", freshness: "freshness step log" },
      },
    });
    const router = renderRun("/runs/nightly__7");
    await screen.findByRole("heading", { level: 1, name: "nightly__7" });

    const table = screen.getByRole("table", { name: "Run steps" });
    // Steps without captured logs stay plain text — nothing to select.
    expect(
      within(table).queryByRole("button", { name: "docs_refresh" }),
    ).not.toBeInTheDocument();

    await user.click(within(table).getByRole("button", { name: "build" }));
    expect(router.state.location.search).toBe("?step=build");
    expect(await screen.findByTestId("step-log")).toHaveTextContent("build step log");
    expect(within(table).getByRole("button", { name: "build" })).toHaveAttribute(
      "aria-current",
      "step",
    );

    // The log viewer's own step pills stay in sync with the URL.
    const pillGroup = screen.getByRole("group", { name: "Steps" });
    await user.click(within(pillGroup).getByRole("button", { name: "freshness" }));
    expect(router.state.location.search).toBe("?step=freshness");
    expect(screen.getByTestId("step-log")).toHaveTextContent("freshness step log");
  });

  it("deep-links ?step= to that step's log viewer", async () => {
    stubFetch({
      "/api/runs/nightly__7": { run: RUN, steps: STEPS },
      "/api/runs/nightly__7/results": {
        run_id: "nightly__7",
        results: RESULTS.results,
        logs: { build: "build step log", freshness: "freshness step log" },
      },
    });
    renderRun("/runs/nightly__7?step=freshness");
    await screen.findByRole("heading", { level: 1, name: "nightly__7" });

    const log = await screen.findByTestId("step-log");
    expect(log).toHaveTextContent("freshness step log");
    const pillGroup = screen.getByRole("group", { name: "Steps" });
    expect(within(pillGroup).getByRole("button", { name: "freshness" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });

  it("clamps a long failure message and reveals it via a row toggle", async () => {
    const user = userEvent.setup();
    // Trimmed: getByText normalizes the node's text (trim + collapse) but
    // compares it to the raw expected string.
    const longMessage = (
      "Statement refused: the row count drifted. " +
      "Expected 0 rows, got 3. ".repeat(14)
    ).trim();
    stubFetch({
      "/api/runs/nightly__7": { run: RUN, steps: STEPS },
      "/api/runs/nightly__7/results": {
        run_id: "nightly__7",
        results: [
          {
            unique_id: "test.offtake.row_count.9ab31c0d",
            name: "row_count",
            status: "fail",
            message: longMessage,
          },
          { unique_id: "model.offtake.customers", status: "success", message: null },
        ],
        logs: null,
      },
    });
    renderRun("/runs/nightly__7");

    // The message cell clamps to three lines…
    const clamped = await screen.findByText(longMessage, { selector: "div" });
    expect(clamped).toHaveClass("line-clamp-3", "max-w-xl", "break-words");

    const toggle = screen.getByRole("button", { name: "Show full message" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");

    await user.click(toggle);
    expect(screen.getByRole("button", { name: "Hide full message" })).toHaveAttribute(
      "aria-expanded",
      "true",
    );
    expect(screen.getByText("Full message — row_count")).toBeInTheDocument();
    expect(screen.getByText(longMessage, { selector: "p" })).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Hide full message" }));
    expect(screen.queryByText("Full message — row_count")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Show full message" })).toBeInTheDocument();
  });

  it("polls a live run on the shared refresh cadence", async () => {
    const fetchMock = stubFetch({
      "/api/runs/nightly__7": {
        run: { ...RUN, state: "queued", status: "Queued", end_date: null, duration_seconds: null },
        steps: STEPS,
      },
      "/api/runs/nightly__7/results": RESULTS,
    });
    vi.useFakeTimers();
    renderRun("/runs/nightly__7");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });
    expect(screen.getByRole("heading", { level: 1, name: "nightly__7" })).toBeInTheDocument();

    const before = (fetchMock.mock.calls as unknown[][]).filter(
      ([url]) => String(url) === "/api/runs/nightly__7",
    ).length;
    expect(before).toBeGreaterThanOrEqual(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(RUN_REFRESH_MS);
    });
    const after = (fetchMock.mock.calls as unknown[][]).filter(
      ([url]) => String(url) === "/api/runs/nightly__7",
    ).length;
    expect(after).toBeGreaterThan(before);
  });

  it("stays quiet once the run is in a terminal state", async () => {
    const fetchMock = stubFetch({
      "/api/runs/nightly__7": { run: RUN, steps: STEPS },
      "/api/runs/nightly__7/results": RESULTS,
    });
    vi.useFakeTimers();
    renderRun("/runs/nightly__7");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });
    expect(screen.getByRole("heading", { level: 1, name: "nightly__7" })).toBeInTheDocument();

    const before = (fetchMock.mock.calls as unknown[][]).filter(
      ([url]) => String(url) === "/api/runs/nightly__7",
    ).length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(RUN_REFRESH_MS);
    });
    const after = (fetchMock.mock.calls as unknown[][]).filter(
      ([url]) => String(url) === "/api/runs/nightly__7",
    ).length;
    expect(after).toBe(before);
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

// --- blast-radius entry point (add-lineage-blast-radius, run-monitoring) ---

const BLAST_GRAPH = {
  nodes: [
    {
      id: "model.offtake.orders",
      resource_type: "model",
      name: "orders",
      path: "models/orders.sql",
      materialization: "table",
      description: "",
    },
    {
      id: "model.offtake.customers",
      resource_type: "model",
      name: "customers",
      path: "models/customers.sql",
      materialization: "table",
      description: "",
    },
  ],
  edges: [["model.offtake.orders", "model.offtake.customers"]],
};
const BLAST = {
  modified: ["model.offtake.orders"],
  downstream: ["model.offtake.customers"],
};

describe("RunDetail blast-radius action", () => {
  it("shows the action when the run recorded a state selection (probe 200)", async () => {
    stubFetch({
      "/api/runs/nightly__7": { run: RUN, steps: STEPS },
      "/api/runs/nightly__7/results": RESULTS,
      "/api/runs/nightly__7/blast-radius": BLAST,
    });
    renderRun("/runs/nightly__7");

    const action = await screen.findByRole("link", { name: "Blast radius" });
    expect(action).toHaveAttribute("href", "/lineage?run=nightly__7");
  });

  it("hides the action when the run has no persisted selection (probe 404)", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/blast-radius")) {
        return {
          ok: false,
          status: 404,
          json: async () => ({
            error: { code: "not_found", message: "no blast radius for run" },
          }),
        } as Response;
      }
      if (url.endsWith("/results")) {
        return { ok: true, status: 200, json: async () => RESULTS } as Response;
      }
      return { ok: true, status: 200, json: async () => ({ run: RUN, steps: STEPS }) } as Response;
    });
    vi.stubGlobal("fetch", fetchMock);
    renderRun("/runs/nightly__7");
    await screen.findByRole("heading", { level: 1, name: "nightly__7" });

    await waitFor(() =>
      expect(
        fetchMock.mock.calls.filter(([url]) => String(url).endsWith("/blast-radius")),
      ).toHaveLength(1),
    );
    expect(screen.queryByRole("link", { name: "Blast radius" })).not.toBeInTheDocument();
    // The rest of the screen is unaffected by the probe.
    expect(screen.getByRole("button", { name: "Rerun" })).toBeInTheDocument();
  });

  it("opens the lineage screen with the run's blast radius highlighted", async () => {
    const user = userEvent.setup();
    const fetchMock = stubFetch({
      "/api/runs/nightly__7": { run: RUN, steps: STEPS },
      "/api/runs/nightly__7/results": RESULTS,
      "/api/runs/nightly__7/blast-radius": BLAST,
      "/api/lineage": BLAST_GRAPH,
    });
    const router = createMemoryRouter(routes, { initialEntries: ["/runs/nightly__7"] });
    render(<RouterProvider router={router} />);
    await screen.findByRole("heading", { level: 1, name: "nightly__7" });

    await user.click(await screen.findByRole("link", { name: "Blast radius" }));

    expect(router.state.location.pathname).toBe("/lineage");
    expect(router.state.location.search).toBe("?run=nightly__7");
    expect(await screen.findByRole("heading", { level: 1, name: "Lineage" })).toBeInTheDocument();
    // The lineage screen requests the blast radius itself and highlights it.
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.filter(([url]) => String(url) === "/api/runs/nightly__7/blast-radius")
          .length,
      ).toBeGreaterThanOrEqual(2), // run-detail probe + the screen's own request
    );
    await waitFor(() => {
      expect(
        document.querySelectorAll(
          '[data-node-id="model.offtake.orders"][data-highlighted="true"]',
        ),
      ).toHaveLength(1);
      expect(
        document.querySelectorAll(
          '[data-node-id="model.offtake.customers"][data-highlighted="true"]',
        ),
      ).toHaveLength(1);
    });
  });
});
