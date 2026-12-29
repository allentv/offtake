import type { ReactElement } from "react";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import {
  createMemoryRouter,
  RouterProvider,
  useParams,
  type RouteObject,
} from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { stubFetch } from "../../test/helpers";
import JobsList from "./JobsList";
import type { JobRow, JobRun } from "./types";

afterEach(() => {
  vi.unstubAllGlobals();
});

const NIGHTLY: JobRow = {
  name: "nightly",
  schedule: "0 3 * * *",
  dbt_args: ["--target", "dev"],
  freshness: true,
  docs_refresh: true,
  apply: false,
  environment: "Dev/CI",
};

const WEEKLY: JobRow = {
  name: "weekly",
  schedule: "0 6 * * 1",
  dbt_args: [],
  freshness: false,
  docs_refresh: false,
  apply: true,
  environment: "Production",
};

const ON_DEMAND: JobRow = {
  name: "on-demand",
  schedule: null,
  dbt_args: ["--select", "staging"],
  freshness: false,
  docs_refresh: false,
  apply: false,
  environment: "Production",
};

function runFor(job: string, state: string, runId: string): JobRun {
  return {
    run_id: runId,
    job,
    state,
    status: state,
    trigger: "scheduled",
    start_date: "2026-12-28T03:00:00Z",
    end_date: "2026-12-28T03:02:05Z",
    duration_seconds: 125,
  };
}

function RunTarget() {
  const { runId } = useParams();
  return <p>Viewing run {runId}</p>;
}

const LIST_ROUTE: RouteObject[] = [{ path: "/jobs", element: <JobsList /> }];
const RUN_TARGET_ROUTES: RouteObject[] = [
  ...LIST_ROUTE,
  { path: "/runs/:runId", element: <RunTarget /> },
];

function renderJobs(ui: ReactElement, routes: RouteObject[]) {
  const router = createMemoryRouter(routes, { initialEntries: ["/jobs"] });
  return render(<RouterProvider router={router} />);
}

async function rowFor(text: string): Promise<HTMLElement> {
  const cell = await screen.findByText(text);
  const row = cell.closest("tr");
  expect(row).not.toBeNull();
  return row as HTMLElement;
}

function postCalls(calls: unknown[][]) {
  return calls.filter((call) => (call[1] as RequestInit | undefined)?.method === "POST");
}

describe("JobsList", () => {
  it("renders each job with its environment", async () => {
    stubFetch({ "/api/jobs": { jobs: [NIGHTLY] }, "/api/runs": { runs: [] } });
    renderJobs(<JobsList />, LIST_ROUTE);

    const row = await rowFor("nightly");
    expect(within(row).getByText("Dev/CI")).toBeInTheDocument();
  });

  it("shows the cron schedule and next run, and labels unscheduled jobs Manual only", async () => {
    stubFetch({ "/api/jobs": { jobs: [NIGHTLY, ON_DEMAND] }, "/api/runs": { runs: [] } });
    renderJobs(<JobsList />, LIST_ROUTE);

    const scheduledRow = await rowFor("nightly");
    const manualRow = await rowFor("on-demand");

    expect(within(scheduledRow).getByText("0 3 * * *")).toBeInTheDocument();
    const nextRunText = within(scheduledRow).getAllByRole("cell")[2].textContent ?? "";
    expect(nextRunText).toMatch(/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$/);
    expect(new Date(nextRunText.replace(" ", "T")).getTime()).toBeGreaterThan(
      Date.now() - 60_000,
    );

    expect(within(manualRow).getByText("Manual only")).toBeInTheDocument();
    expect(within(manualRow).getAllByRole("cell")[2]).toBeEmptyDOMElement();
  });

  it("shows an Error chip for a job whose last run failed", async () => {
    stubFetch({
      "/api/jobs": { jobs: [NIGHTLY] },
      "/api/runs": { runs: [runFor("nightly", "failed", "r1")] },
    });
    renderJobs(<JobsList />, LIST_ROUTE);

    const row = await rowFor("nightly");
    const chip = within(row).getByText("Error");
    expect(chip).toHaveAttribute("data-status", "Error");
  });

  it("narrows rows by last-run status and restores them on chip removal", async () => {
    stubFetch({
      "/api/jobs": { jobs: [NIGHTLY, WEEKLY] },
      "/api/runs": {
        runs: [runFor("weekly", "success", "r2"), runFor("nightly", "failed", "r1")],
      },
    });
    renderJobs(<JobsList />, LIST_ROUTE);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Error" }));
    expect(screen.queryByText("weekly")).not.toBeInTheDocument();
    expect(screen.getByText("nightly")).toBeInTheDocument();
    expect(screen.getByTestId("filter-count")).toHaveTextContent("1 of 2 jobs");

    await user.click(screen.getByRole("button", { name: "Error" }));
    expect(screen.getByText("weekly")).toBeInTheDocument();
    expect(screen.getByTestId("filter-count")).toHaveTextContent("2 of 2 jobs");
  });

  it("narrows rows by environment", async () => {
    stubFetch({ "/api/jobs": { jobs: [NIGHTLY, ON_DEMAND] }, "/api/runs": { runs: [] } });
    renderJobs(<JobsList />, LIST_ROUTE);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Production" }));
    expect(screen.queryByText("nightly")).not.toBeInTheDocument();
    expect(screen.getByText("on-demand")).toBeInTheDocument();
    expect(screen.getByTestId("filter-count")).toHaveTextContent("1 of 2 jobs");
  });

  it("combines status and environment filters with AND semantics", async () => {
    stubFetch({
      "/api/jobs": { jobs: [NIGHTLY, WEEKLY, ON_DEMAND] },
      "/api/runs": {
        runs: [
          runFor("nightly", "failed", "r1"),
          runFor("weekly", "success", "r2"),
          runFor("on-demand", "failed", "r3"),
        ],
      },
    });
    renderJobs(<JobsList />, LIST_ROUTE);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Error" }));
    await user.click(screen.getByRole("button", { name: "Production" }));
    expect(screen.queryByText("nightly")).not.toBeInTheDocument();
    expect(screen.queryByText("weekly")).not.toBeInTheDocument();
    expect(screen.getByText("on-demand")).toBeInTheDocument();
    expect(screen.getByTestId("filter-count")).toHaveTextContent("1 of 3 jobs");
  });

  it("cancels run-now without a request and confirms it to POST and navigate", async () => {
    const fetchMock = stubFetch({
      "/api/jobs": { jobs: [NIGHTLY] },
      "/api/runs": { runs: [] },
      "/api/jobs/nightly/run": { run_id: "run-42" },
    });
    renderJobs(<JobsList />, RUN_TARGET_ROUTES);
    const user = userEvent.setup();
    const row = await rowFor("nightly");

    await user.click(within(row).getByRole("button", { name: "Run now" }));
    expect(screen.getByText("Run nightly now?")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByText("Run nightly now?")).not.toBeInTheDocument();
    expect(within(row).getByRole("button", { name: "Run now" })).toBeInTheDocument();
    expect(postCalls(fetchMock.mock.calls as unknown[][])).toHaveLength(0);

    await user.click(within(row).getByRole("button", { name: "Run now" }));
    await user.click(screen.getByRole("button", { name: "Confirm" }));
    expect(await screen.findByText("Viewing run run-42")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/jobs/nightly/run",
      expect.objectContaining({ method: "POST" }),
    );
  });

  it("shows an error notice for a failed run-now and retries the trigger", async () => {
    const responses: Record<string, unknown> = {
      "/api/jobs": { jobs: [NIGHTLY] },
      "/api/runs": { runs: [] },
    };
    let posts = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        if (init?.method === "POST") {
          posts += 1;
          if (posts === 1)
            return {
              ok: false,
              status: 500,
              json: async () => ({
                error: { code: "trigger_failed", message: "airflow rejected the trigger" },
              }),
            } as Response;
          return { ok: true, status: 200, json: async () => ({ run_id: "run-42" }) } as Response;
        }
        return {
          ok: true,
          status: 200,
          json: async () => responses[String(input)] ?? {},
        } as Response;
      }),
    );
    renderJobs(<JobsList />, RUN_TARGET_ROUTES);
    const user = userEvent.setup();
    const row = await rowFor("nightly");

    await user.click(within(row).getByRole("button", { name: "Run now" }));
    await user.click(screen.getByRole("button", { name: "Confirm" }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("airflow rejected the trigger");
    await user.click(within(alert).getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("Viewing run run-42")).toBeInTheDocument();
  });

  it("shows an empty state when no jobs are defined", async () => {
    stubFetch({ "/api/jobs": { jobs: [] }, "/api/runs": { runs: [] } });
    renderJobs(<JobsList />, LIST_ROUTE);

    expect(await screen.findByText("No jobs yet")).toBeInTheDocument();
    expect(
      screen.getByText("Jobs appear here once offtake.jobs.yml defines them."),
    ).toBeInTheDocument();
  });

  it("shows an error notice with retry when the API is unreachable", async () => {
    const user = userEvent.setup();
    const fetchMock = vi
      .fn()
      .mockRejectedValueOnce(new TypeError("network down"))
      .mockResolvedValueOnce({ ok: true, status: 200, json: async () => ({ runs: [] }) })
      .mockResolvedValue({ ok: true, status: 200, json: async () => ({ jobs: [NIGHTLY] }) });
    vi.stubGlobal("fetch", fetchMock);
    renderJobs(<JobsList />, LIST_ROUTE);

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("network down");
    await user.click(within(alert).getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("nightly")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(4);
  });
});
