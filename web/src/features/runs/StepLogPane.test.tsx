import { act, fireEvent, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { RUN_REFRESH_MS } from "../../app/useApi";
import {
  LIVE_RUN,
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

const STATIC_LIVE = {
  ...STATIC,
  "/api/runs/nightly__7": { run: LIVE_RUN, steps: STEPS },
};

const stepTable = () => screen.getByRole("table", { name: "Run steps" });

const settle = async (ms: number) => {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
};

describe("RunDetail log feed", () => {
  it("fetches a step's log on selection and appends refreshed lines", async () => {
    vi.useFakeTimers();
    const { logCalls } = stubRunFetch(STATIC_LIVE, [
      logBody("build output\n", 14),
      logBody("freshness start\n", 17),
      logBody("freshness done\n", 32),
    ]);
    renderRun("/runs/nightly__7");
    await settle(1);

    expect(screen.getByTestId("step-log")).toHaveTextContent("build output");
    expect(logCalls).toEqual(["/api/runs/nightly__7/logs/build"]);

    fireEvent.click(within(stepTable()).getByRole("button", { name: "freshness" }));
    await settle(1);

    expect(logCalls[1]).toBe("/api/runs/nightly__7/logs/freshness");
    expect(screen.getByTestId("step-log")).toHaveTextContent("freshness start");
    expect(screen.queryByText("build output")).not.toBeInTheDocument();

    // One interval later the appended lines render without user action,
    // requested with the offset of the last served window.
    await settle(RUN_REFRESH_MS);
    expect(logCalls[2]).toBe("/api/runs/nightly__7/logs/freshness?offset=17");
    const log = screen.getByTestId("step-log");
    expect(log).toHaveTextContent("freshness start");
    expect(log).toHaveTextContent("freshness done");
  });

  it("advances the offset on each RUN_REFRESH_MS poll while the run is live", async () => {
    vi.useFakeTimers();
    const { logCalls } = stubRunFetch(STATIC_LIVE, [
      logBody("line one\n", 9),
      logBody("line two\n", 18),
      logBody("line three\n", 29),
    ]);
    renderRun("/runs/nightly__7");
    await settle(1);
    expect(logCalls).toEqual(["/api/runs/nightly__7/logs/build"]);

    await settle(RUN_REFRESH_MS);
    expect(logCalls[1]).toBe("/api/runs/nightly__7/logs/build?offset=9");
    // Line appearance within one refresh interval, no user action.
    let log = screen.getByTestId("step-log");
    expect(log).toHaveTextContent("line one");
    expect(log).toHaveTextContent("line two");

    await settle(RUN_REFRESH_MS);
    expect(logCalls[2]).toBe("/api/runs/nightly__7/logs/build?offset=18");
    log = screen.getByTestId("step-log");
    expect(log).toHaveTextContent("line three");
  });

  it("issues no log requests once the run is terminal", async () => {
    vi.useFakeTimers();
    const { logCalls } = stubRunFetch(STATIC, [logBody("terminal output\n", 16)]);
    renderRun("/runs/nightly__7");
    await settle(1);

    expect(logCalls).toHaveLength(1);
    expect(screen.getByTestId("step-log")).toHaveTextContent("terminal output");

    for (let i = 0; i < 10; i += 1) {
      await settle(RUN_REFRESH_MS);
    }
    expect(logCalls).toHaveLength(1);
  });

  it("renders an empty state for empty content, not an error", async () => {
    stubRunFetch(STATIC, [logBody("", 0)]);
    renderRun("/runs/nightly__7");

    expect(await screen.findByText("No log output yet")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.queryByTestId("step-log")).not.toBeInTheDocument();
  });

  it("replaces the buffer and shows the omission marker when truncated", async () => {
    vi.useFakeTimers();
    const { logCalls } = stubRunFetch(STATIC_LIVE, [
      logBody("previous output line\n", 21),
      logBody("tail after rollover\n", 40, true),
    ]);
    renderRun("/runs/nightly__7");
    await settle(1);

    expect(screen.getByTestId("step-log")).toHaveTextContent("previous output line");
    expect(screen.queryByText(/Earlier lines were omitted/)).not.toBeInTheDocument();

    await settle(RUN_REFRESH_MS);
    expect(logCalls[1]).toBe("/api/runs/nightly__7/logs/build?offset=21");
    // The truncation replaces the whole buffer — pre-window lines are gone —
    // and the disclosure states the omission.
    expect(screen.queryByText(/previous output/)).not.toBeInTheDocument();
    expect(screen.getByText(/Earlier lines were omitted/)).toBeInTheDocument();
    expect(screen.getByTestId("step-log")).toHaveTextContent("tail after rollover");
  });

  it("answers a 404 with an empty state, not an error notice", async () => {
    stubRunFetch(STATIC, [
      {
        status: 404,
        body: { error: { code: "not_found", message: "unknown step" } },
      },
    ]);
    renderRun("/runs/nightly__7");

    expect(await screen.findByText("Step log not available")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.queryByTestId("step-log")).not.toBeInTheDocument();
  });

  it("answers a 502 with an ErrorNotice whose retry refetches", async () => {
    const user = userEvent.setup();
    const { logCalls } = stubRunFetch(STATIC, [
      {
        status: 502,
        body: { error: { code: "upstream_error", message: "Airflow API unreachable" } },
      },
      logBody("back online\n", 12),
    ]);
    renderRun("/runs/nightly__7");

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Airflow API unreachable");
    expect(screen.queryByTestId("step-log")).not.toBeInTheDocument();
    expect(logCalls).toHaveLength(1);

    await user.click(within(alert).getByRole("button", { name: "Retry" }));

    expect(await screen.findByTestId("step-log")).toHaveTextContent("back online");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(logCalls).toHaveLength(2);
  });
});
