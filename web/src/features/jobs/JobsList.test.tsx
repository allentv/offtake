import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { stubFetch } from "../../test/helpers";
import JobsList, { type JobRow } from "./JobsList";

afterEach(() => {
  vi.unstubAllGlobals();
});

const JOB: JobRow = {
  name: "nightly",
  schedule: "0 3 * * *",
  dbt_args: ["--target", "dev"],
  freshness: true,
  docs_refresh: true,
  apply: false,
  environment: "Dev/CI",
};

describe("JobsList", () => {
  it("renders each job with its environment", async () => {
    stubFetch({ "/api/jobs": { jobs: [JOB] } });
    render(<JobsList />);

    const row = (await screen.findByText("nightly")).closest("tr");
    expect(row).not.toBeNull();
    expect(within(row as HTMLElement).getByText("Dev/CI")).toBeInTheDocument();
  });

  it("shows an empty state when no jobs are defined", async () => {
    stubFetch({ "/api/jobs": { jobs: [] } });
    render(<JobsList />);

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
      .mockResolvedValueOnce({ ok: true, status: 200, json: async () => ({ jobs: [JOB] }) });
    vi.stubGlobal("fetch", fetchMock);
    render(<JobsList />);

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("network down");
    await user.click(within(alert).getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("nightly")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });
});
