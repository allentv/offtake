import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { RouterProvider, createMemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { routes } from "../../app/router";
import { stubFetch } from "../../test/helpers";
import type { CatalogResponse } from "./types";

afterEach(() => {
  vi.unstubAllGlobals();
});

const CATALOG: CatalogResponse = {
  nodes: {
    "model.proj.orders": {
      metadata: {
        type: "TABLE",
        schema: "main",
        name: "orders",
        comment: "Customer orders",
        database: "analytics",
      },
      // Inserted out of ordinal order on purpose: the detail must sort by
      // the warehouse index, not by payload order.
      columns: {
        created_at: { type: "TIMESTAMP", index: 3, name: "created_at", comment: null },
        amount: { type: "DECIMAL(10,2)", index: 2, name: "amount", comment: "order total" },
        order_id: { type: "BIGINT", index: 1, name: "order_id", comment: null },
      },
    },
    "model.proj.customers": {
      metadata: { type: "VIEW", schema: "main", name: "customers", comment: null, database: null },
      columns: {
        customer_id: { type: "VARCHAR", index: 1, name: "customer_id", comment: null },
      },
    },
    "source.proj.raw_events": {
      metadata: {
        type: "TABLE",
        schema: "staging",
        name: "raw_events",
        comment: null,
        database: null,
      },
      columns: {
        payload: { type: "JSON", index: 1, name: "payload", comment: "raw event payload" },
      },
    },
  },
};

function renderAt(path: string) {
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  const view = render(<RouterProvider router={router} />);
  return { router, ...view };
}

function stubNotFound() {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () =>
      ({
        ok: false,
        status: 404,
        json: async () => ({ error: { code: "not_found", message: "no catalog available" } }),
      }) as Response,
    ),
  );
}

/** Row cell texts, header row excluded. */
function bodyCells(table: HTMLElement): string[][] {
  return within(table)
    .getAllByRole("row")
    .slice(1)
    .map((row) => within(row).getAllByRole("cell").map((cell) => cell.textContent ?? ""));
}

describe("catalog list", () => {
  it("lists each relation with name, schema and type, linking to its detail", async () => {
    stubFetch({ "/api/catalog": CATALOG });
    renderAt("/catalog");

    expect(
      await screen.findByRole("heading", { level: 1, name: "Catalog" }),
    ).toBeInTheDocument();
    const table = await screen.findByRole("table", { name: "Catalog relations" });
    expect(bodyCells(table)).toEqual([
      ["orders", "main", "TABLE"],
      ["customers", "main", "VIEW"],
      ["raw_events", "staging", "TABLE"],
    ]);
    expect(within(table).getByRole("link", { name: "orders" })).toHaveAttribute(
      "href",
      "/catalog/model.proj.orders",
    );
    expect(screen.getByTestId("filter-count")).toHaveTextContent("3 of 3 relations");
  });

  it("narrows rows by the text filter and mirrors it into the URL", async () => {
    const user = userEvent.setup();
    stubFetch({ "/api/catalog": CATALOG });
    const { router } = renderAt("/catalog");
    await screen.findByRole("link", { name: "orders" });

    await user.type(screen.getByRole("searchbox", { name: "Search relations" }), "staging");
    expect(screen.queryByRole("link", { name: "orders" })).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "raw_events" })).toBeInTheDocument();
    expect(screen.getByTestId("filter-count")).toHaveTextContent("1 of 3 relations");
    expect(router.state.location.search).toBe("?q=staging");

    await user.clear(screen.getByRole("searchbox", { name: "Search relations" }));
    expect(screen.getByRole("link", { name: "orders" })).toBeInTheDocument();
    expect(screen.getByTestId("filter-count")).toHaveTextContent("3 of 3 relations");
  });

  it("deep link restores the text filter from the URL", async () => {
    stubFetch({ "/api/catalog": CATALOG });
    renderAt("/catalog?q=raw");

    expect(await screen.findByRole("link", { name: "raw_events" })).toBeInTheDocument();
    expect(screen.getByRole("searchbox", { name: "Search relations" })).toHaveValue("raw");
    expect(screen.queryByRole("link", { name: "orders" })).not.toBeInTheDocument();
    expect(screen.getByTestId("filter-count")).toHaveTextContent("1 of 3 relations");
  });

  it("navigates from the nav's Catalog entry and marks Data sources as the current area", async () => {
    const user = userEvent.setup();
    stubFetch({ "/api/jobs": { jobs: [] }, "/api/runs": { runs: [] }, "/api/catalog": CATALOG });
    renderAt("/jobs");
    expect(await screen.findByText("No jobs yet")).toBeInTheDocument();

    const catalogLinks = screen.getAllByRole("link", { name: "Catalog" });
    await user.click(catalogLinks[0]);

    expect(
      await screen.findByRole("heading", { level: 1, name: "Catalog" }),
    ).toBeInTheDocument();
    const breadcrumb = screen.getByRole("navigation", { name: "Breadcrumb" });
    expect(within(breadcrumb).getByText("Data sources")).toBeInTheDocument();
    expect(within(breadcrumb).getByText("Catalog")).toBeInTheDocument();
    for (const link of screen.getAllByRole("link", { name: "Catalog" })) {
      expect(link).toHaveAttribute("aria-current", "page");
    }
    for (const link of screen.getAllByRole("link", { name: "Data sources" })) {
      expect(link).toHaveAttribute("data-current-area", "true");
    }
  });
});

describe("catalog detail", () => {
  it("renders relation metadata and its columns sorted by ordinal from a direct URL", async () => {
    stubFetch({ "/api/catalog": CATALOG });
    renderAt("/catalog/model.proj.orders");

    expect(
      await screen.findByRole("heading", { level: 1, name: "orders" }),
    ).toBeInTheDocument();
    // Relation metadata: schema, type, database, comment, unique id.
    const facts = screen.getByText("Schema").parentElement?.parentElement;
    expect(facts).toHaveTextContent("main");
    expect(facts).toHaveTextContent("TABLE");
    expect(facts).toHaveTextContent("analytics");
    expect(screen.getByText("Customer orders")).toBeInTheDocument();
    // Scoped to main: the breadcrumb carries the same unique-id text.
    expect(within(screen.getByRole("main")).getByText("model.proj.orders")).toBeInTheDocument();

    // Columns: name, warehouse data type, comment, ordinal — sorted by index.
    const table = screen.getByRole("table", { name: "Columns" });
    expect(bodyCells(table)).toEqual([
      ["order_id", "BIGINT", "—", "1"],
      ["amount", "DECIMAL(10,2)", "order total", "2"],
      ["created_at", "TIMESTAMP", "—", "3"],
    ]);

    // Deep link keeps navigation intact: breadcrumb and area highlight.
    const breadcrumb = screen.getByRole("navigation", { name: "Breadcrumb" });
    expect(within(breadcrumb).getByText("Data sources")).toBeInTheDocument();
    expect(within(breadcrumb).getByText("model.proj.orders")).toBeInTheDocument();
    for (const link of screen.getAllByRole("link", { name: "Catalog" })) {
      expect(link).toHaveAttribute("aria-current", "page");
    }
    for (const link of screen.getAllByRole("link", { name: "Data sources" })) {
      expect(link).toHaveAttribute("data-current-area", "true");
    }
  });
});

describe("catalog empty and error states", () => {
  it("shows an empty state explaining that a build produces the catalog (404)", async () => {
    stubNotFound();
    renderAt("/catalog");

    expect(await screen.findByText("No catalog yet")).toBeInTheDocument();
    expect(screen.getByText(/every build writes target\/catalog\.json/)).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("shows the same empty state on a direct detail URL when no catalog exists", async () => {
    stubNotFound();
    renderAt("/catalog/model.proj.orders");

    expect(await screen.findByText("No catalog yet")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("shows an error notice with a working retry on API failures", async () => {
    const user = userEvent.setup();
    // URL-aware: the root session loader also fetches, so ordered Once
    // responses would be consumed by the wrong request.
    let catalogRequests = 0;
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/auth/session") {
        return { ok: true, status: 200, json: async () => ({ subject: "dev", method: "password" }) } as Response;
      }
      if (url === "/api/catalog" && catalogRequests++ === 0) {
        return {
          ok: false,
          status: 500,
          json: async () => ({ error: { code: "internal_error", message: "backend exploded" } }),
        } as Response;
      }
      return { ok: true, status: 200, json: async () => CATALOG } as Response;
    });
    vi.stubGlobal("fetch", fetchMock);
    renderAt("/catalog");

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("backend exploded");
    await user.click(within(alert).getByRole("button", { name: "Retry" }));

    expect(await screen.findByRole("link", { name: "orders" })).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});
