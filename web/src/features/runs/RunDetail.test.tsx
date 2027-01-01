import { act, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { RUN_REFRESH_MS } from "../../app/useApi";
import { stubFetch } from "../../test/helpers";
import { RESULTS, RUN, STEPS, renderRun } from "./RunDetail.test.helpers";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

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

  it("offers exactly one external link: the advanced scheduler view", async () => {
    stubFetch({
      "/api/runs/nightly__7": { run: RUN, steps: STEPS },
      "/api/runs/nightly__7/results": RESULTS,
    });
    renderRun("/runs/nightly__7");
    await screen.findByRole("heading", { level: 1, name: "nightly__7" });

    // Exactly one anchor leaves the control plane (design D5)…
    const external = document.querySelectorAll('a[target="_blank"]');
    expect(external).toHaveLength(1);
    expect(document.querySelectorAll('a[href^="/airflow/"]')).toHaveLength(1);
    // …and it opens this run's grid view in the scheduler's own UI.
    const link = screen.getByRole("link", { name: "Advanced scheduler view" });
    expect(link).toHaveAttribute(
      "href",
      "/airflow/dags/nightly/grid?dag_run_id=nightly__7",
    );
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noreferrer");
  });
});