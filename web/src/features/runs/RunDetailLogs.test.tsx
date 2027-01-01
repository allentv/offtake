import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  RESULTS,
  RUN,
  STEPS,
  logBody,
  renderRun,
  stubRunFetch,
} from "./RunDetail.test.helpers";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const STATIC = {
  "/api/runs/nightly__7": { run: RUN, steps: STEPS },
  "/api/runs/nightly__7/results": RESULTS,
};

describe("RunDetail step logs", () => {
  it("selects a step's log from the steps table and writes ?step= to the URL", async () => {
    const user = userEvent.setup();
    stubRunFetch(STATIC, [
      logBody("build step log", 13),
      logBody("freshness step log", 19),
    ]);
    const router = renderRun("/runs/nightly__7");
    await screen.findByRole("heading", { level: 1, name: "nightly__7" });

    // No ?step= → the first step is selected and its log loads from the
    // logs endpoint (not the snapshot's logs map).
    const log = await screen.findByTestId("step-log");
    expect(log).toHaveTextContent("build step log");

    const table = screen.getByRole("table", { name: "Run steps" });
    await user.click(within(table).getByRole("button", { name: "freshness" }));
    expect(router.state.location.search).toBe("?step=freshness");
    expect(await screen.findByTestId("step-log")).toHaveTextContent("freshness step log");
    expect(screen.queryByText("build step log")).not.toBeInTheDocument();
    expect(within(table).getByRole("button", { name: "freshness" })).toHaveAttribute(
      "aria-current",
      "step",
    );

    // The pane's step pills stay in sync with the URL.
    const pillGroup = screen.getByRole("group", { name: "Steps" });
    expect(within(pillGroup).getByRole("button", { name: "freshness" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });

  it("makes every step row selectable, even steps absent from the snapshot logs map", async () => {
    const user = userEvent.setup();
    // The snapshot's logs map never lists the run's own steps — selection
    // no longer depends on it (design D4).
    expect(Object.hasOwn(RESULTS.logs ?? {}, "docs_refresh")).toBe(false);
    stubRunFetch(STATIC, [
      logBody("build output", 12),
      logBody("docs output", 11),
    ]);
    const router = renderRun("/runs/nightly__7");
    await screen.findByRole("heading", { level: 1, name: "nightly__7" });
    await screen.findByTestId("step-log");

    const table = screen.getByRole("table", { name: "Run steps" });
    for (const step of STEPS) {
      expect(within(table).getByRole("button", { name: step.task })).toBeInTheDocument();
    }

    await user.click(within(table).getByRole("button", { name: "docs_refresh" }));
    expect(router.state.location.search).toBe("?step=docs_refresh");
    expect(await screen.findByTestId("step-log")).toHaveTextContent("docs output");
  });

  it("switches the log viewer between steps via the step pills", async () => {
    const user = userEvent.setup();
    stubRunFetch(STATIC, [
      logBody("Running dbt run\nAll models compiled", 36),
      logBody("Fetching manifest", 17),
    ]);
    renderRun("/runs/nightly__7");

    const log = await screen.findByTestId("step-log");
    expect(log).toHaveTextContent("Running dbt run");
    // The pills live beside the table's own row buttons — scope to the group.
    const pillGroup = screen.getByRole("group", { name: "Steps" });
    expect(within(pillGroup).getByRole("button", { name: "build" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );

    await user.click(within(pillGroup).getByRole("button", { name: "freshness" }));

    expect(screen.getByTestId("step-log")).toHaveTextContent("Fetching manifest");
    expect(screen.queryByText("Running dbt run")).not.toBeInTheDocument();
    expect(within(pillGroup).getByRole("button", { name: "freshness" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(within(pillGroup).getByRole("button", { name: "build" })).toHaveAttribute(
      "aria-pressed",
      "false",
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
    stubRunFetch(STATIC, [logBody(raw, raw.length)]);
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
    stubRunFetch(STATIC, [logBody(longLog, longLog.length)]);
    renderRun("/runs/nightly__7");

    const log = await screen.findByTestId("step-log");
    // The tail of the log renders — the last characters are present…
    expect(within(log).getByText("log tail marker")).toBeInTheDocument();
    expect(log.textContent?.endsWith("log tail marker")).toBe(true);
    // …and no truncation disclosure appears anywhere: the response was
    // complete (truncated false), and the client never clips the window.
    expect(screen.queryByText(/characters omitted/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Showing the first/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Earlier lines were omitted/)).not.toBeInTheDocument();
  });

  it("deep-links ?step= to that step's log viewer", async () => {
    // The deep-linked step loads first — no default-step request happens.
    stubRunFetch(STATIC, [logBody("freshness step log", 19)]);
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
