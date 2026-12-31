import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { stubFetch } from "../../test/helpers";
import { RESULTS, RUN, STEPS, renderRun } from "./RunDetail.test.helpers";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const STEP_LEVEL_HINT =
  "All nodes passed — the failure occurred at the step level. Check the step logs above.";

describe("RunDetail node results", () => {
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
});