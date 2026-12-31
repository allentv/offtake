import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { RouterProvider, createMemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { routes } from "../../app/router";
import { stubFetch } from "../../test/helpers";
import { RESULTS, RUN, STEPS, renderRun } from "./RunDetail.test.helpers";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

// --- blast-radius entry point (add-lineage-blast-radius, run-monitoring) ---

const BLAST_GRAPH = {
  nodes: [
    {
      id: "model.offtake.orders",
      resource_type: "model",
      name: "orders",
      path: "models/orders.sql",
      materialization: "table",
      description: "",
    },
    {
      id: "model.offtake.customers",
      resource_type: "model",
      name: "customers",
      path: "models/customers.sql",
      materialization: "table",
      description: "",
    },
  ],
  edges: [["model.offtake.orders", "model.offtake.customers"]],
};
const BLAST = {
  modified: ["model.offtake.orders"],
  downstream: ["model.offtake.customers"],
};

describe("RunDetail blast-radius action", () => {
  it("shows the action when the run recorded a state selection (probe 200)", async () => {
    stubFetch({
      "/api/runs/nightly__7": { run: RUN, steps: STEPS },
      "/api/runs/nightly__7/results": RESULTS,
      "/api/runs/nightly__7/blast-radius": BLAST,
    });
    renderRun("/runs/nightly__7");

    const action = await screen.findByRole("link", { name: "Blast radius" });
    expect(action).toHaveAttribute("href", "/lineage?run=nightly__7");
  });

  it("hides the action when the run has no persisted selection (probe 404)", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/blast-radius")) {
        return {
          ok: false,
          status: 404,
          json: async () => ({
            error: { code: "not_found", message: "no blast radius for run" },
          }),
        } as Response;
      }
      if (url.endsWith("/results")) {
        return { ok: true, status: 200, json: async () => RESULTS } as Response;
      }
      return { ok: true, status: 200, json: async () => ({ run: RUN, steps: STEPS }) } as Response;
    });
    vi.stubGlobal("fetch", fetchMock);
    renderRun("/runs/nightly__7");
    await screen.findByRole("heading", { level: 1, name: "nightly__7" });

    await waitFor(() =>
      expect(
        fetchMock.mock.calls.filter(([url]) => String(url).endsWith("/blast-radius")),
      ).toHaveLength(1),
    );
    expect(screen.queryByRole("link", { name: "Blast radius" })).not.toBeInTheDocument();
    // The rest of the screen is unaffected by the probe.
    expect(screen.getByRole("button", { name: "Rerun" })).toBeInTheDocument();
  });

  it("opens the lineage screen with the run's blast radius highlighted", async () => {
    const user = userEvent.setup();
    const fetchMock = stubFetch({
      "/api/runs/nightly__7": { run: RUN, steps: STEPS },
      "/api/runs/nightly__7/results": RESULTS,
      "/api/runs/nightly__7/blast-radius": BLAST,
      "/api/lineage": BLAST_GRAPH,
    });
    const router = createMemoryRouter(routes, { initialEntries: ["/runs/nightly__7"] });
    render(<RouterProvider router={router} />);
    await screen.findByRole("heading", { level: 1, name: "nightly__7" });

    await user.click(await screen.findByRole("link", { name: "Blast radius" }));

    expect(router.state.location.pathname).toBe("/lineage");
    expect(router.state.location.search).toBe("?run=nightly__7");
    expect(await screen.findByRole("heading", { level: 1, name: "Lineage" })).toBeInTheDocument();
    // The lineage screen requests the blast radius itself and highlights it.
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.filter(([url]) => String(url) === "/api/runs/nightly__7/blast-radius")
          .length,
      ).toBeGreaterThanOrEqual(2), // run-detail probe + the screen's own request
    );
    await waitFor(() => {
      expect(
        document.querySelectorAll(
          '[data-node-id="model.offtake.orders"][data-highlighted="true"]',
        ),
      ).toHaveLength(1);
      expect(
        document.querySelectorAll(
          '[data-node-id="model.offtake.customers"][data-highlighted="true"]',
        ),
      ).toHaveLength(1);
    });
  });
});