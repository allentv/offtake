import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { stubFetch } from "../../test/helpers";
import RunsList, { type RunRow } from "./RunsList";

afterEach(() => {
  vi.unstubAllGlobals();
});

const JOBS = {
  jobs: [{ name: "nightly", environment: "Production" }],
};

const RUNS: RunRow[] = [
  {
    run_id: "nightly__1",
    job: "nightly",
    state: "failed",
    status: "Error",
    trigger: "scheduled",
    start_date: "2026-12-29T03:00:00+00:00",
    end_date: "2026-12-29T03:02:00+00:00",
    duration_seconds: 120,
  },
  {
    run_id: "nightly__2",
    job: "nightly",
    state: "success",
    status: "Success",
    trigger: "manual",
    start_date: "2026-12-29T04:00:00+00:00",
    end_date: "2026-12-29T04:05:00+00:00",
    duration_seconds: 300,
  },
  {
    run_id: "on-demand__3",
    job: "on-demand",
    state: "running",
    status: "Running",
    trigger: "manual",
    start_date: "2026-12-29T05:00:00+00:00",
    end_date: null,
    duration_seconds: null,
  },
];

/** Render the list under a router (URL state needs one); returns the router
 *  so tests can assert the mirrored query string. */
function renderRuns(initialEntry = "/runs") {
  const router = createMemoryRouter([{ path: "/runs", element: <RunsList /> }], {
    initialEntries: [initialEntry],
  });
  render(<RouterProvider router={router} />);
  return router;
}

function tableRows() {
  const table = screen.getByRole("table");
  const [, ...rows] = within(table).getAllByRole("row");
  return { table, rows };
}

function cellIn(row: HTMLElement, header: string): HTMLElement {
  const headers = within(row.closest("table") as HTMLElement).getAllByRole("columnheader");
  const index = headers.findIndex((th) => th.textContent === header);
  return within(row).getAllByRole("cell")[index];
}

function searchBox(): HTMLInputElement {
  return screen.getByRole("searchbox", { name: "Search runs" });
}

describe("RunsList", () => {
  it("shows an empty run history before any run, headed Runs", async () => {
    stubFetch({ "/api/runs": { runs: [] }, "/api/jobs": JOBS });
    renderRuns();

    expect(await screen.findByText("No runs yet")).toBeInTheDocument();
    expect(
      screen.getByText("Runs appear here after a job is triggered or its schedule fires."),
    ).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1, name: "Runs" })).toBeInTheDocument();
  });

  it("renders a failed scheduled run with Error chip, trigger, environment, and timing", async () => {
    stubFetch({ "/api/runs": { runs: RUNS }, "/api/jobs": JOBS });
    renderRuns();

    const chip = await screen.findByText("Error", { selector: "span[data-status]" });
    expect(chip).toHaveAttribute("data-status", "Error");
    const row = chip.closest("tr") as HTMLElement;
    expect(
      within(row).getByRole("link", { name: "nightly__1" }),
    ).toHaveAttribute("href", "/runs/nightly__1");
    expect(within(row).getByRole("link", { name: "nightly" })).toHaveAttribute(
      "href",
      "/jobs/nightly",
    );
    expect(within(row).getByText("Scheduled")).toBeInTheDocument();
    expect(within(row).getByText("Production")).toBeInTheDocument();
    expect(within(row).getByText("2m 00s")).toBeInTheDocument();
    expect(within(row).getByText("2026-12-29 03:00 UTC")).toBeInTheDocument();
  });

  it("shows an em dash for a run whose job is missing from the jobs API", async () => {
    stubFetch({ "/api/runs": { runs: RUNS }, "/api/jobs": JOBS });
    renderRuns();

    await screen.findByRole("table");
    const { rows } = tableRows();
    const onDemand = rows.find((row) => within(row).queryByText("on-demand"));
    expect(onDemand).toBeDefined();
    expect(cellIn(onDemand as HTMLElement, "Environment")).toHaveTextContent("—");
  });

  it("narrows rows by status chip, shows the count, and restores on removal", async () => {
    const user = userEvent.setup();
    stubFetch({ "/api/runs": { runs: RUNS }, "/api/jobs": JOBS });
    renderRuns();
    await screen.findByRole("table");

    await user.click(screen.getByRole("button", { name: "Error" }));
    expect(within(tableRows().table).getAllByText("nightly")).toHaveLength(1);
    expect(within(tableRows().table).queryByText("on-demand")).not.toBeInTheDocument();
    expect(screen.getByTestId("filter-count")).toHaveTextContent("1 of 3 runs");

    await user.click(screen.getByRole("button", { name: "Error" }));
    expect(within(tableRows().table).getAllByText("nightly")).toHaveLength(2);
    expect(screen.getByTestId("filter-count")).toHaveTextContent("3 of 3 runs");
  });

  it("narrows by job chip and combines job + status filters with AND semantics", async () => {
    const user = userEvent.setup();
    stubFetch({ "/api/runs": { runs: RUNS }, "/api/jobs": JOBS });
    renderRuns();
    await screen.findByRole("table");

    await user.click(screen.getByRole("button", { name: "nightly" }));
    expect(tableRows().rows).toHaveLength(2);
    expect(within(tableRows().table).queryByText("on-demand")).not.toBeInTheDocument();
    expect(screen.getByTestId("filter-count")).toHaveTextContent("2 of 3 runs");

    // Adding a status narrows further: only the failed nightly run matches.
    await user.click(screen.getByRole("button", { name: "Error" }));
    expect(tableRows().rows).toHaveLength(1);
    expect(screen.getByTestId("filter-count")).toHaveTextContent("1 of 3 runs");

    await user.click(screen.getByRole("button", { name: "nightly" }));
    await user.click(screen.getByRole("button", { name: "Error" }));
    expect(tableRows().rows).toHaveLength(3);
    expect(screen.getByTestId("filter-count")).toHaveTextContent("3 of 3 runs");
  });

  it("offers only the status chips present in the data", async () => {
    stubFetch({ "/api/runs": { runs: RUNS }, "/api/jobs": JOBS });
    renderRuns();
    await screen.findByRole("table");

    expect(screen.getByRole("button", { name: "Running" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Success" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Error" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Queued" })).not.toBeInTheDocument();
  });

  it("explains when filters match no runs", async () => {
    const user = userEvent.setup();
    stubFetch({ "/api/runs": { runs: RUNS }, "/api/jobs": JOBS });
    renderRuns();
    await screen.findByRole("table");

    // The only Running run belongs to on-demand, so Running + nightly is empty.
    await user.click(screen.getByRole("button", { name: "Running" }));
    await user.click(screen.getByRole("button", { name: "nightly" }));
    expect(screen.getByText("No runs match these filters")).toBeInTheDocument();
    expect(screen.getByTestId("filter-count")).toHaveTextContent("0 of 3 runs");
  });

  it("deep link restores status, job and search filters from the URL", async () => {
    stubFetch({ "/api/runs": { runs: RUNS }, "/api/jobs": JOBS });
    renderRuns("/runs?status=Error&job=nightly&q=n");

    const table = await screen.findByRole("table");
    expect(within(table).getAllByRole("row")).toHaveLength(2); // header + one run
    expect(within(table).getByText("nightly__1")).toBeInTheDocument();
    expect(within(table).queryByText("nightly__2")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Error" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(screen.getByRole("button", { name: "nightly" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(searchBox()).toHaveValue("n");
    expect(screen.getByTestId("filter-count")).toHaveTextContent("1 of 3 runs");
  });

  it("mirrors filter chips and search text into the URL", async () => {
    const user = userEvent.setup();
    stubFetch({ "/api/runs": { runs: RUNS }, "/api/jobs": JOBS });
    const router = renderRuns();
    await screen.findByRole("table");

    await user.click(screen.getByRole("button", { name: "Error" }));
    expect(router.state.location.search).toContain("status=Error");

    await user.click(screen.getByRole("button", { name: "nightly" }));
    expect(router.state.location.search).toContain("job=nightly");

    await user.type(searchBox(), "nightly__1");
    expect(router.state.location.search).toContain("q=nightly__1");

    // Clearing the chips and search empties the query string.
    await user.click(screen.getByRole("button", { name: "Clear filters" }));
    expect(router.state.location.search).toBe("");
    expect(tableRows().rows).toHaveLength(3);
  });

  it("narrows rows by search text over run id and job name", async () => {
    const user = userEvent.setup();
    stubFetch({ "/api/runs": { runs: RUNS }, "/api/jobs": JOBS });
    renderRuns();
    await screen.findByRole("table");

    await user.type(searchBox(), "on-demand");
    expect(tableRows().rows).toHaveLength(1);
    expect(screen.getByTestId("filter-count")).toHaveTextContent("1 of 3 runs");

    await user.clear(searchBox());
    await user.type(searchBox(), "__2");
    expect(tableRows().rows).toHaveLength(1);
    expect(within(tableRows().table).getByText("nightly__2")).toBeInTheDocument();
    expect(screen.getByTestId("filter-count")).toHaveTextContent("1 of 3 runs");
  });

  it("formats durations and renders em dashes for null timings and trigger", async () => {
    const runs: RunRow[] = [
      {
        run_id: "r1",
        job: "nightly",
        state: "success",
        status: "Success",
        trigger: "manual",
        start_date: "2026-12-29T04:00:00+00:00",
        end_date: null,
        duration_seconds: 300,
      },
      {
        run_id: "r2",
        job: "nightly",
        state: "success",
        status: "Success",
        trigger: null,
        start_date: null,
        end_date: null,
        duration_seconds: 65,
      },
      {
        run_id: "r3",
        job: "nightly",
        state: "queued",
        status: "Queued",
        trigger: null,
        start_date: null,
        end_date: null,
        duration_seconds: null,
      },
    ];
    stubFetch({ "/api/runs": { runs }, "/api/jobs": JOBS });
    renderRuns();
    await screen.findByRole("table");
    const { rows } = tableRows();

    expect(cellIn(rows[0], "Duration")).toHaveTextContent("5m 00s");
    expect(cellIn(rows[0], "Trigger")).toHaveTextContent("Manual");
    expect(cellIn(rows[0], "Start")).toHaveTextContent("2026-12-29 04:00 UTC");

    expect(cellIn(rows[1], "Duration")).toHaveTextContent("1m 05s");
    expect(cellIn(rows[1], "Trigger")).toHaveTextContent("—");
    expect(cellIn(rows[1], "Start")).toHaveTextContent("—");

    expect(cellIn(rows[2], "Duration")).toHaveTextContent("—");
    expect(cellIn(rows[2], "Start")).toHaveTextContent("—");
  });

  it("renders em dashes in the environment column when the jobs request fails", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      if (String(input) === "/api/jobs") throw new TypeError("jobs unavailable");
      return { ok: true, status: 200, json: async () => ({ runs: RUNS }) } as Response;
    });
    vi.stubGlobal("fetch", fetchMock);
    renderRuns();

    await screen.findByRole("table");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    const { rows } = tableRows();
    expect(rows).toHaveLength(3);
    for (const row of rows) {
      expect(cellIn(row, "Environment")).toHaveTextContent("—");
    }
    expect(screen.queryByText("Production")).not.toBeInTheDocument();
  });

  it("shows an error notice with retry when the API is unreachable", async () => {
    const user = userEvent.setup();
    let runFetches = 0;
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/runs" && runFetches++ === 0) throw new TypeError("network down");
      if (url === "/api/runs")
        return { ok: true, status: 200, json: async () => ({ runs: RUNS }) } as Response;
      return { ok: true, status: 200, json: async () => JOBS } as Response;
    });
    vi.stubGlobal("fetch", fetchMock);
    renderRuns();

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("network down");
    await user.click(within(alert).getByRole("button", { name: "Retry" }));

    expect(await screen.findByRole("table")).toBeInTheDocument();
    expect(within(screen.getByRole("table")).getByText("on-demand")).toBeInTheDocument();
    // initial /api/runs (failed) + /api/jobs + retried /api/runs
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });
  it("shortens real Airflow run ids to a time slug, keeping the full id as the link target", async () => {
    const full = "nightly__20261229T053905019293";
    stubFetch({
      "/api/runs": { runs: [{ ...RUNS[0], run_id: full }] },
      "/api/jobs": JOBS,
    });
    renderRuns();

    const link = await screen.findByRole("link", { name: full });
    expect(link).toHaveTextContent("053905019293");
    expect(link).toHaveAttribute("href", `/runs/${full}`);
    expect(link).toHaveAttribute("title", full);
  });

  it("paginates runs with a page-size selector, defaulting to 20", async () => {
    const user = userEvent.setup();
    const many: RunRow[] = Array.from({ length: 25 }, (_, index) => ({
      run_id: `nightly__${index + 1}`,
      job: "nightly",
      state: "success",
      status: "Success",
      trigger: "scheduled",
      start_date: "2026-12-29T03:00:00+00:00",
      end_date: "2026-12-29T03:02:00+00:00",
      duration_seconds: 120,
    }));
    stubFetch({ "/api/runs": { runs: many }, "/api/jobs": JOBS });
    const router = renderRuns();

    await screen.findByRole("table");
    const sizeSelect = screen.getByRole("combobox", { name: /rows per page/i });
    expect(sizeSelect).toHaveValue("20"); // default
    expect(tableRows().rows).toHaveLength(20);
    expect(screen.getByText("1–20 of 25 runs")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Previous" })).toBeDisabled();

    await user.click(screen.getByRole("button", { name: "Next" }));
    expect(tableRows().rows).toHaveLength(5);
    expect(screen.getByText("21–25 of 25 runs")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
    expect(router.state.location.search).toContain("page=2");

    // Shrinking the page size returns to the first page.
    await user.selectOptions(sizeSelect, "10");
    expect(tableRows().rows).toHaveLength(10);
    expect(screen.getByText("1–10 of 25 runs")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Previous" })).toBeDisabled();
    expect(router.state.location.search).toContain("pageSize=10");
    expect(router.state.location.search).not.toContain("page=");

    // One page big enough for everything disables Next.
    await user.selectOptions(sizeSelect, "100");
    expect(tableRows().rows).toHaveLength(25);
    expect(screen.getByText("1–25 of 25 runs")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
  });

  it("restores page and page size from the URL", async () => {
    const many: RunRow[] = Array.from({ length: 25 }, (_, index) => ({
      run_id: `nightly__${index + 1}`,
      job: "nightly",
      state: "success",
      status: "Success",
      trigger: "scheduled",
      start_date: "2026-12-29T03:00:00+00:00",
      end_date: "2026-12-29T03:02:00+00:00",
      duration_seconds: 120,
    }));
    stubFetch({ "/api/runs": { runs: many }, "/api/jobs": JOBS });
    renderRuns("/runs?page=2&pageSize=10");

    await screen.findByRole("table");
    expect(tableRows().rows).toHaveLength(10);
    expect(screen.getByText("11–20 of 25 runs")).toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: /rows per page/i })).toHaveValue("10");
  });

  it("sorts across the whole filtered set before paginating", async () => {
    const user = userEvent.setup();
    // Durations descend in API order, so an ascending sort can only put 0s
    // first if it applies to the full filtered set — a sort scoped to the
    // visible page would start at 4s.
    const many: RunRow[] = Array.from({ length: 25 }, (_, index) => ({
      run_id: `nightly__${index + 1}`,
      job: "nightly",
      state: "success",
      status: "Success",
      trigger: "scheduled",
      start_date: "2026-12-29T03:00:00+00:00",
      end_date: "2026-12-29T03:02:00+00:00",
      duration_seconds: 24 - index,
    }));
    stubFetch({ "/api/runs": { runs: many }, "/api/jobs": JOBS });
    renderRuns();

    await screen.findByRole("table");
    expect(cellIn(tableRows().rows[0], "Duration")).toHaveTextContent("24s");

    await user.click(screen.getByRole("button", { name: "Duration" }));
    expect(screen.getByRole("columnheader", { name: "Duration" })).toHaveAttribute(
      "aria-sort",
      "ascending",
    );
    // Page 1 holds the globally shortest durations (0–19 of 25).
    expect(tableRows().rows).toHaveLength(20);
    expect(cellIn(tableRows().rows[0], "Duration")).toHaveTextContent("0s");
    expect(cellIn(tableRows().rows[19], "Duration")).toHaveTextContent("19s");
    expect(screen.getByText("1–20 of 25 runs")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Next" }));
    expect(cellIn(tableRows().rows[0], "Duration")).toHaveTextContent("20s");
    expect(screen.getByText("21–25 of 25 runs")).toBeInTheDocument();
  });
});
