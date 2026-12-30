import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { RouterProvider, createMemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { routes } from "../../app/router";
import { stubFetch } from "../../test/helpers";
import type { LineageEdge, LineageGraph, LineageNode } from "./types";

afterEach(() => {
  vi.unstubAllGlobals();
});

function node(id: string, resource_type: string, name?: string): LineageNode {
  const leaf = name ?? id.split(".").at(-1) ?? id;
  return {
    id,
    resource_type,
    name: leaf,
    path: `models/${leaf}.sql`,
    materialization: resource_type === "model" ? "table" : null,
    description: "",
  };
}

const GRAPH: LineageGraph = {
  nodes: [
    node("source.proj.raw_orders", "source", "raw_orders"),
    node("model.proj.orders", "model"),
    node("model.proj.customers", "model"),
    node("test.proj.orders_not_null", "test", "orders_not_null"),
    node("exposure.proj.dashboard", "exposure"),
  ],
  edges: [
    ["source.proj.raw_orders", "model.proj.orders"],
    ["model.proj.orders", "model.proj.customers"],
    ["model.proj.orders", "test.proj.orders_not_null"],
    ["model.proj.customers", "exposure.proj.dashboard"],
  ],
};

const RUN = "ship__20261229T000000";
const BLAST = {
  modified: ["model.proj.orders"],
  downstream: ["model.proj.customers", "test.proj.orders_not_null", "exposure.proj.dashboard"],
};
const RESULTS = {
  run_id: RUN,
  results: [
    { unique_id: "model.proj.orders", status: "success", message: null },
    { unique_id: "test.proj.orders_not_null", status: "fail", message: "Expected 0 rows" },
  ],
  logs: null,
};

function renderAt(path: string) {
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  const view = render(<RouterProvider router={router} />);
  return { router, ...view };
}

function highlighted(container: HTMLElement): string[] {
  return [...container.querySelectorAll('[data-testid="lineage-node"][data-highlighted="true"]')]
    .map((element) => element.getAttribute("data-node-id") ?? "")
    .sort();
}

function nodeEl(container: HTMLElement, id: string): Element {
  const found = container.querySelector(`[data-node-id="${id}"]`);
  if (!found) throw new Error(`node ${id} not rendered`);
  return found;
}

describe("LineageScreen", () => {
  it("renders the graph with edges and a per-type legend", async () => {
    stubFetch({ "/api/lineage": GRAPH });
    const { container } = renderAt("/lineage");

    await waitFor(() =>
      expect(container.querySelectorAll('[data-testid="lineage-node"]')).toHaveLength(5),
    );
    expect(container.querySelectorAll('[data-testid="lineage-edge"]')).toHaveLength(4);
    const legend = screen.getByTestId("lineage-legend");
    for (const label of ["Models", "Tests", "Sources", "Exposures"]) {
      expect(within(legend).getByText(label)).toBeInTheDocument();
    }
    // Distinct badge per resource type on the nodes themselves.
    expect(nodeEl(container, "model.proj.orders")).toHaveAttribute("data-resource-type", "model");
    expect(nodeEl(container, "exposure.proj.dashboard")).toHaveAttribute(
      "data-resource-type",
      "exposure",
    );
  });

  it("selecting a node highlights its downstream closure with per-type counts", async () => {
    stubFetch({ "/api/lineage": GRAPH });
    const { router, container } = renderAt("/lineage");
    await waitFor(() =>
      expect(container.querySelectorAll('[data-testid="lineage-node"]')).toHaveLength(5),
    );

    fireEvent.click(nodeEl(container, "model.proj.orders"));

    await waitFor(() =>
      expect(highlighted(container)).toEqual(
        [
          "exposure.proj.dashboard",
          "model.proj.customers",
          "model.proj.orders",
          "test.proj.orders_not_null",
        ].sort(),
      ),
    );
    // The upstream source is dimmed, not highlighted.
    expect(nodeEl(container, "source.proj.raw_orders")).toHaveAttribute("data-highlighted", "false");

    const counts = screen.getByTestId("lineage-counts");
    expect(within(counts).getByText("2 models")).toBeInTheDocument();
    expect(within(counts).getByText("1 test")).toBeInTheDocument();
    expect(within(counts).getByText("1 exposure")).toBeInTheDocument();

    // Selection is deep-linked: the URL carries ?node= (updates on click).
    expect(router.state.location.search).toBe("?node=model.proj.orders");
  });

  it("a leaf node's selection covers only itself", async () => {
    stubFetch({ "/api/lineage": GRAPH });
    const { container } = renderAt("/lineage");
    await waitFor(() =>
      expect(container.querySelectorAll('[data-testid="lineage-node"]')).toHaveLength(5),
    );

    fireEvent.click(nodeEl(container, "exposure.proj.dashboard"));

    await waitFor(() => expect(highlighted(container)).toEqual(["exposure.proj.dashboard"]));
    const counts = screen.getByTestId("lineage-counts");
    expect(within(counts).getByText("1 exposure")).toBeInTheDocument();
    expect(within(counts).queryByText("1 model")).not.toBeInTheDocument();
  });

  it("a deep-linked ?node= restores the selection on load", async () => {
    stubFetch({ "/api/lineage": GRAPH });
    const { router, container } = renderAt("/lineage?node=model.proj.customers");

    await waitFor(() =>
      expect(highlighted(container)).toEqual(
        ["exposure.proj.dashboard", "model.proj.customers"].sort(),
      ),
    );
    const counts = screen.getByTestId("lineage-counts");
    expect(within(counts).getByText("1 model")).toBeInTheDocument();
    expect(within(counts).getByText("1 exposure")).toBeInTheDocument();
    expect(router.state.location.search).toBe("?node=model.proj.customers");
  });

  it("clicking the selected node again clears the selection from the URL", async () => {
    stubFetch({ "/api/lineage": GRAPH });
    const { router, container } = renderAt("/lineage");
    await waitFor(() =>
      expect(container.querySelectorAll('[data-testid="lineage-node"]')).toHaveLength(5),
    );

    fireEvent.click(nodeEl(container, "model.proj.orders"));
    await waitFor(() => expect(router.state.location.search).toContain("node=model.proj.orders"));

    fireEvent.click(nodeEl(container, "model.proj.orders"));
    await waitFor(() => expect(router.state.location.search).not.toContain("node="));

    await waitFor(() => expect(highlighted(container)).toEqual([]));
    expect(screen.queryByTestId("lineage-counts")).not.toBeInTheDocument();
  });

  it("run context requests blast radius + results, highlights the blast, and overlays outcomes", async () => {
    const fetchMock = stubFetch({
      "/api/lineage": GRAPH,
      [`/api/runs/${RUN}/blast-radius`]: BLAST,
      [`/api/runs/${RUN}/results`]: RESULTS,
    });
    const { container } = renderAt(`/lineage?run=${RUN}`);

    await waitFor(() =>
      expect(container.querySelectorAll('[data-testid="lineage-node"]')).toHaveLength(5),
    );
    // The client hits exactly the three documented endpoints (task 3.1).
    const urls = fetchMock.mock.calls.map(([input]) => String(input));
    expect(urls).toContain("/api/lineage");
    expect(urls).toContain(`/api/runs/${RUN}/blast-radius`);
    expect(urls).toContain(`/api/runs/${RUN}/results`);

    // Blast radius = modified + downstream, with the modified set marked.
    await waitFor(() => expect(highlighted(container)).toHaveLength(4));
    expect(nodeEl(container, "model.proj.orders")).toHaveAttribute("data-modified", "true");
    expect(nodeEl(container, "model.proj.customers")).toHaveAttribute("data-modified", "false");
    expect(nodeEl(container, "source.proj.raw_orders")).toHaveAttribute("data-highlighted", "false");

    // Failed test node shows the run detail's Failure outcome on the graph.
    await waitFor(() =>
      expect(nodeEl(container, "test.proj.orders_not_null")).toHaveAttribute(
        "data-outcome",
        "Failure",
      ),
    );
    expect(screen.getByText("Failure")).toBeInTheDocument();
    expect(screen.getByTestId("lineage-run-context")).toHaveTextContent(
      `Run context: ${RUN} — 1 modified, 3 downstream`,
    );
  });

  it("shows an empty state when no manifest exists yet (404)", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        ({
          ok: false,
          status: 404,
          json: async () => ({
            error: { code: "not_found", message: "no lineage manifest available" },
          }),
        }) as Response,
      ),
    );
    renderAt("/lineage");

    expect(await screen.findByText("No lineage yet")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("shows an error notice with a working retry on API failures", async () => {
    const user = userEvent.setup();
    // URL-aware: the root session loader also fetches, so ordered Once
    // responses would be consumed by the wrong request.
    let graphRequests = 0;
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/auth/session") {
        return { ok: true, status: 200, json: async () => ({ subject: "dev", method: "password" }) } as Response;
      }
      if (graphRequests++ === 0) {
        return {
          ok: false,
          status: 500,
          json: async () => ({ error: { code: "internal_error", message: "backend exploded" } }),
        } as Response;
      }
      return { ok: true, status: 200, json: async () => GRAPH } as Response;
    });
    vi.stubGlobal("fetch", fetchMock);
    const { container } = renderAt("/lineage");

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("backend exploded");
    await user.click(within(alert).getByRole("button", { name: "Retry" }));

    await waitFor(() =>
      expect(container.querySelectorAll('[data-testid="lineage-node"]')).toHaveLength(5),
    );
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("navigates from the nav's Lineage entry and marks Data sources as the current area", async () => {
    const user = userEvent.setup();
    stubFetch({ "/api/jobs": { jobs: [] }, "/api/lineage": GRAPH });
    renderAt("/jobs");
    expect(await screen.findByText("No jobs yet")).toBeInTheDocument();

    const lineageLinks = screen.getAllByRole("link", { name: "Lineage" });
    await user.click(lineageLinks[0]);

    expect(await screen.findByRole("heading", { level: 1, name: "Lineage" })).toBeInTheDocument();
    const breadcrumb = screen.getByRole("navigation", { name: "Breadcrumb" });
    expect(within(breadcrumb).getByText("Data sources")).toBeInTheDocument();
    expect(within(breadcrumb).getByText("Lineage")).toBeInTheDocument();
    for (const link of screen.getAllByRole("link", { name: "Lineage" })) {
      expect(link).toHaveAttribute("aria-current", "page");
    }
    for (const link of screen.getAllByRole("link", { name: "Data sources" })) {
      expect(link).toHaveAttribute("data-current-area", "true");
    }
  });

  it("renders a 1,000-node graph and highlights a 50-node blast radius (scale check)", async () => {
    const nodes: LineageNode[] = [];
    const edges: LineageEdge[] = [];
    const id = (col: number, row: number) => `model.proj.c${col}_r${row}`;
    for (let col = 0; col < 10; col++) {
      for (let row = 0; row < 100; row++) {
        nodes.push(node(id(col, row), "model"));
        if (col > 0) edges.push([id(col - 1, row), id(col, row)]);
      }
    }
    // A wide blast at the graph's tail: c8_r0 fans into 49 nodes of the
    // final column, whose own children stop there — closure = exactly 50.
    for (let row = 1; row < 49; row++) edges.push([id(8, 0), id(9, row)]);
    stubFetch({ "/api/lineage": { nodes, edges } });
    const { container } = renderAt("/lineage");

    await waitFor(
      () => expect(container.querySelectorAll('[data-testid="lineage-node"]')).toHaveLength(1000),
      { timeout: 10_000 },
    );
    expect(container.querySelectorAll('[data-testid="lineage-edge"]')).toHaveLength(948);

    fireEvent.click(nodeEl(container, id(8, 0)));
    await waitFor(() => expect(highlighted(container)).toHaveLength(50), { timeout: 10_000 });
    const counts = screen.getByTestId("lineage-counts");
    expect(within(counts).getByText("50 models")).toBeInTheDocument();
  }, 30_000);
});