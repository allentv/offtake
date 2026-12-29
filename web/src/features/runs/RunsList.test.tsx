import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { stubFetch } from "../../test/helpers";
import RunsList, { type RunRow } from "./RunsList";

afterEach(() => {
  vi.unstubAllGlobals();
});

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

describe("RunsList", () => {
  it("shows an empty run history before any run", async () => {
    stubFetch({ "/api/runs": { runs: [] } });
    render(<RunsList />);

    expect(await screen.findByText("No runs yet")).toBeInTheDocument();
    expect(
      screen.getByText("Runs appear here after a job is triggered or its schedule fires."),
    ).toBeInTheDocument();
  });

  it("renders a failed run as an Error chip", async () => {
    stubFetch({ "/api/runs": { runs: RUNS } });
    render(<RunsList />);

    const chip = await screen.findByText("Error", { selector: "span[data-status]" });
    expect(chip).toHaveAttribute("data-status", "Error");
    const row = chip.closest("tr");
    expect(row).not.toBeNull();
    expect(within(row as HTMLElement).getByText("nightly")).toBeInTheDocument();
  });

  it("narrows rows by status chip, shows the count, and restores on removal", async () => {
    const user = userEvent.setup();
    stubFetch({ "/api/runs": { runs: RUNS } });
    render(<RunsList />);
    await screen.findByText("on-demand");

    await user.click(screen.getByRole("button", { name: "Error" }));
    expect(screen.getAllByText("nightly")).toHaveLength(1);
    expect(screen.queryByText("on-demand")).not.toBeInTheDocument();
    expect(screen.getByTestId("filter-count")).toHaveTextContent("1 of 3 runs");

    await user.click(screen.getByRole("button", { name: "Error" }));
    expect(screen.getAllByText("nightly")).toHaveLength(2);
    expect(screen.getByTestId("filter-count")).toHaveTextContent("3 of 3 runs");
  });

  it("explains when filters match no runs", async () => {
    const user = userEvent.setup();
    stubFetch({ "/api/runs": { runs: [RUNS[1]] } });
    render(<RunsList />);
    await screen.findByText("nightly");

    await user.click(screen.getByRole("button", { name: "Queued" }));
    expect(screen.getByText("No runs match these filters")).toBeInTheDocument();
    expect(screen.getByTestId("filter-count")).toHaveTextContent("0 of 1 runs");
  });

  it("shows an error notice with retry when the API is unreachable", async () => {
    const user = userEvent.setup();
    const fetchMock = vi
      .fn()
      .mockRejectedValueOnce(new TypeError("network down"))
      .mockResolvedValueOnce({ ok: true, status: 200, json: async () => ({ runs: RUNS }) });
    vi.stubGlobal("fetch", fetchMock);
    render(<RunsList />);

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("network down");
    await user.click(within(alert).getByRole("button", { name: "Retry" }));

    expect(await screen.findByText("on-demand")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });
});
