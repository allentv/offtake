import { fireEvent, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { stubFetch } from "../../test/helpers";
import { QUEUED_RUN, RESULTS, RUN, STEPS, renderRun } from "./RunDetail.test.helpers";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("RunDetail rerun", () => {
  it("confirms a rerun, POSTs it, and lands on the new run's page", async () => {
    const user = userEvent.setup();
    const fetchMock = stubFetch({
      "/api/runs/nightly__7": { run: RUN, steps: STEPS },
      "/api/runs/nightly__7/results": RESULTS,
      "/api/runs/nightly__7/rerun": { run_id: "nightly__8" },
      "/api/runs/nightly__8": { run: QUEUED_RUN, steps: [] },
      "/api/runs/nightly__8/results": { run_id: "nightly__8", results: null, logs: null },
    });
    const router = renderRun("/runs/nightly__7");
    await screen.findByRole("heading", { level: 1, name: "nightly__7" });

    await user.click(screen.getByRole("button", { name: "Rerun" }));
    expect(screen.getByText("Start a new run of this job?")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Confirm rerun" }));

    // The new run's own detail page shows its identifier and state (F25).
    expect(
      await screen.findByRole("heading", { level: 1, name: "nightly__8" }),
    ).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/runs/nightly__8");
    expect(screen.getByText("Queued", { selector: "span[data-status]" })).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/runs/nightly__7/rerun",
      expect.objectContaining({ method: "POST" }),
    );
  });

  it("shows an error notice when the rerun POST fails", async () => {
    const user = userEvent.setup();
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/rerun")) {
        return {
          ok: false,
          status: 500,
          json: async () => ({
            error: { code: "trigger_failed", message: "Orchestrator rejected the rerun" },
          }),
        } as Response;
      }
      if (url.endsWith("/results")) {
        return { ok: true, status: 200, json: async () => RESULTS } as Response;
      }
      return {
        ok: true,
        status: 200,
        json: async () => ({ run: RUN, steps: STEPS }),
      } as Response;
    });
    vi.stubGlobal("fetch", fetchMock);
    renderRun("/runs/nightly__7");
    await screen.findByRole("heading", { level: 1, name: "nightly__7" });

    await user.click(screen.getByRole("button", { name: "Rerun" }));
    await user.click(screen.getByRole("button", { name: "Confirm rerun" }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Couldn’t rerun: Orchestrator rejected the rerun");
    // Inline beside the Rerun control — the failure never replaces the screen.
    expect(screen.getByRole("heading", { level: 1, name: "nightly__7" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Rerun" })).toBeInTheDocument();
  });

  it("opens rerun confirm on Cancel focus; Escape and Cancel restore focus to Rerun", async () => {
    const user = userEvent.setup();
    stubFetch({
      "/api/runs/nightly__7": { run: RUN, steps: STEPS },
      "/api/runs/nightly__7/results": RESULTS,
    });
    renderRun("/runs/nightly__7");
    await screen.findByRole("heading", { level: 1, name: "nightly__7" });

    await user.click(screen.getByRole("button", { name: "Rerun" }));
    // Focus lands on Cancel — never on Confirm.
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Cancel" }));
    expect(document.activeElement).not.toBe(
      screen.getByRole("button", { name: "Confirm rerun" }),
    );

    await user.keyboard("{Escape}");
    expect(screen.queryByText("Start a new run of this job?")).not.toBeInTheDocument();
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Rerun" }));

    await user.click(screen.getByRole("button", { name: "Rerun" }));
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByText("Start a new run of this job?")).not.toBeInTheDocument();
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Rerun" }));
  });

  it("disables the rerun confirm while the POST is in flight", async () => {
    const user = userEvent.setup();
    // This POST never settles in-test, so the control stays in its
    // in-flight state while a repeat click is attempted.
    const pendingPost = new Promise<Response>(() => {});
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/rerun")) return pendingPost;
      if (url === "/api/runs/nightly__7") {
        return {
          ok: true,
          status: 200,
          json: async () => ({ run: RUN, steps: STEPS }),
        } as Response;
      }
      if (url === "/api/runs/nightly__7/results") {
        return { ok: true, status: 200, json: async () => RESULTS } as Response;
      }
      return {
        ok: false,
        status: 404,
        json: async () => ({ error: { code: "not_found", message: `unexpected ${url}` } }),
      } as Response;
    });
    vi.stubGlobal("fetch", fetchMock);
    renderRun("/runs/nightly__7");
    await screen.findByRole("heading", { level: 1, name: "nightly__7" });

    await user.click(screen.getByRole("button", { name: "Rerun" }));
    await user.click(screen.getByRole("button", { name: "Confirm rerun" }));

    const busy = screen.getByRole("button", { name: "Rerunning…" });
    expect(busy).toBeDisabled();
    fireEvent.click(busy); // repeat click while in flight → no second request
    const rerunPosts = fetchMock.mock.calls.filter(([input]) =>
      String(input).endsWith("/rerun"),
    );
    expect(rerunPosts).toHaveLength(1);
  });
});