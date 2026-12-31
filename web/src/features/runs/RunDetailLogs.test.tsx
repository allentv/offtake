import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { stubFetch } from "../../test/helpers";
import { RESULTS, RUN, STEPS, renderRun } from "./RunDetail.test.helpers";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("RunDetail step logs", () => {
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
});