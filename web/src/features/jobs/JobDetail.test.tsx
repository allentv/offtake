import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import {
  createMemoryRouter,
  Navigate,
  RouterProvider,
  useParams,
  type RouteObject,
} from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../../app/App";
import { stubFetch } from "../../test/helpers";
import JobDetail from "./JobDetail";
import JobsList from "./JobsList";
import { jobDetailRoutes } from "./routes";
import type { JobRow, JobRun } from "./types";

afterEach(() => {
  vi.unstubAllGlobals();
});

const APPLY_JOB: JobRow = {
  name: "nightly",
  schedule: "0 3 * * *",
  dbt_args: ["--select", "tag:daily", "--target", "prod"],
  freshness: true,
  docs_refresh: true,
  apply: true,
  environment: "Production",
};

const MANUAL_JOB: JobRow = {
  name: "on-demand",
  schedule: null,
  dbt_args: ["--select", "staging"],
  freshness: false,
  docs_refresh: false,
  apply: false,
  environment: "Dev/CI",
};

const HISTORY: JobRun[] = [
  {
    run_id: "r2",
    job: "nightly",
    state: "failed",
    status: "Error",
    trigger: "scheduled",
    start_date: "2026-12-28T03:00:00+11:00",
    end_date: null,
    duration_seconds: 125,
  },
  {
    run_id: "r1",
    job: "nightly",
    state: "success",
    status: "Success",
    trigger: "manual",
    start_date: "2026-12-27T03:00:00+11:00",
    end_date: null,
    duration_seconds: 45,
  },
];

function RunTarget() {
  const { runId } = useParams();
  return <p>Viewing run {runId}</p>;
}

function renderDetail(initialEntry: string, routes: RouteObject[] = jobDetailRoutes) {
  const router = createMemoryRouter(routes, { initialEntries: [initialEntry] });
  return render(<RouterProvider router={router} />);
}

describe("JobDetail", () => {
  it("shows the job configuration: environment, apply label, schedule, next run, flags, dbt args", async () => {
    stubFetch({
      "/api/jobs": { jobs: [APPLY_JOB] },
      "/api/runs?job=nightly": { runs: HISTORY },
    });
    renderDetail("/jobs/nightly");

    expect(await screen.findByRole("heading", { name: "nightly" })).toBeInTheDocument();
    expect(screen.getByText("Production")).toBeInTheDocument();
    expect(screen.getByText("Apply · Production")).toBeInTheDocument();

    expect(screen.getByText("0 3 * * *")).toBeInTheDocument();
    const nextRun = screen.getByText("Next run").closest("div");
    expect(nextRun).toHaveTextContent(/\d{4}-\d{2}-\d{2} \d{2}:\d{2}/);

    expect(screen.getAllByRole("listitem").map((item) => item.textContent)).toEqual(
      APPLY_JOB.dbt_args,
    );
    expect(screen.getByText("Freshness").closest("div")).toHaveTextContent("Enabled");
    expect(screen.getByText("Docs refresh").closest("div")).toHaveTextContent("Enabled");
    expect(screen.getByText("Apply").closest("div")).toHaveTextContent(
      "Yes — applies to production",
    );
  });

  it("lists run history newest first with status, trigger, start, duration and run links", async () => {
    stubFetch({
      "/api/jobs": { jobs: [APPLY_JOB] },
      "/api/runs?job=nightly": { runs: HISTORY },
    });
    renderDetail("/jobs/nightly");

    const table = await screen.findByRole("table");
    const [, newest, older] = within(table).getAllByRole("row");

    // The Start cell carries the run link with a real accessible name; the
    // status pill stays a plain chip (not a link reading "Error" ×N to SR).
    expect(
      within(newest).getByRole("link", { name: "Run 2026-12-27 16:00 UTC, Error" }),
    ).toHaveAttribute("href", "/runs/r2");
    expect(within(newest).getByText("Error")).toBeInTheDocument();
    expect(within(newest).getByText("Scheduled")).toBeInTheDocument();
    expect(within(newest).getByText("2026-12-27 16:00 UTC")).toBeInTheDocument();
    expect(within(newest).getByText("2m 05s")).toBeInTheDocument();

    expect(
      within(older).getByRole("link", { name: "Run 2026-12-26 16:00 UTC, Success" }),
    ).toHaveAttribute("href", "/runs/r1");
    expect(within(older).getByText("Success")).toBeInTheDocument();
    expect(within(older).getByText("Manual")).toBeInTheDocument();
    expect(within(older).getByText("2026-12-26 16:00 UTC")).toBeInTheDocument();
    expect(within(older).getByText("45s")).toBeInTheDocument();

    expect(screen.getByText("1 Error")).toBeInTheDocument();
    expect(screen.getByText("1 Success")).toBeInTheDocument();
  });

  it("shows an empty state when the job has no runs", async () => {
    stubFetch({
      "/api/jobs": { jobs: [MANUAL_JOB] },
      "/api/runs?job=on-demand": { runs: [] },
    });
    renderDetail("/jobs/on-demand");

    expect(await screen.findByText("No runs for this job yet")).toBeInTheDocument();
    expect(screen.getByText("Manual only")).toBeInTheDocument();
    expect(screen.getByText("Next run").closest("div")).toHaveTextContent("—");
    expect(screen.getByText("Freshness").closest("div")).toHaveTextContent("Disabled");
  });

  it("shows a Job not found empty state for an unknown job", async () => {
    stubFetch({
      "/api/jobs": { jobs: [APPLY_JOB] },
      "/api/runs?job=weekly": { runs: [] },
    });
    renderDetail("/jobs/weekly");

    expect(await screen.findByText("Job not found")).toBeInTheDocument();
    expect(screen.getByText(/No job named "weekly"/)).toBeInTheDocument();
  });

  it("deep link renders the job with an Orchestration / Jobs / nightly breadcrumb", async () => {
    stubFetch({
      "/api/jobs": { jobs: [APPLY_JOB] },
      "/api/runs?job=nightly": { runs: HISTORY },
    });
    const router = createMemoryRouter(
      [
        {
          path: "/",
          element: <App />,
          children: [
            { index: true, element: <Navigate to="/jobs" replace /> },
            {
              id: "orchestration",
              handle: { crumb: "Orchestration" },
              children: [
                {
                  path: "/jobs",
                  handle: { crumb: "Jobs" },
                  children: [
                    { index: true, element: <JobsList /> },
                    ...jobDetailRoutes,
                  ],
                },
              ],
            },
          ],
        },
      ],
      { initialEntries: ["/jobs/nightly"] },
    );
    render(<RouterProvider router={router} />);

    const breadcrumb = screen.getByLabelText("Breadcrumb");
    expect(await within(breadcrumb).findByText("nightly")).toBeInTheDocument();
    expect(within(breadcrumb).getByText("Orchestration")).toBeInTheDocument();
    expect(within(breadcrumb).getByText("Jobs")).toBeInTheDocument();
    expect(
      await screen.findByRole("heading", { name: "nightly", level: 1 }),
    ).toBeInTheDocument();
  });

  it("runs the job from the detail screen and navigates to the new run", async () => {
    stubFetch({
      "/api/jobs": { jobs: [APPLY_JOB] },
      "/api/runs?job=nightly": { runs: HISTORY },
      "/api/jobs/nightly/run": { run_id: "run-42" },
    });
    renderDetail("/jobs/nightly", [
      ...jobDetailRoutes,
      { path: "/runs/:runId", element: <RunTarget /> },
    ]);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Run now" }));
    expect(screen.getByText("Run nightly now?")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Confirm" }));
    expect(await screen.findByText("Viewing run run-42")).toBeInTheDocument();
  });
});
