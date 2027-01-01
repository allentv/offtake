import { fireEvent, render, screen, within } from "@testing-library/react";
import { createMemoryRouter, RouterProvider, type RouteObject } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../../app/App";
import { developRoutes } from "./routes";

afterEach(() => {
  vi.unstubAllGlobals();
});

/** The real route shape under App: the app shell with the develop screen. */
function renderApp(initialEntry: string) {
  const routes: RouteObject[] = [
    { path: "/", element: <App />, children: [...developRoutes] },
  ];
  const router = createMemoryRouter(routes, { initialEntries: [initialEntry] });
  render(<RouterProvider router={router} />);
  return router;
}

interface StubResponse {
  status: number;
  body: unknown;
}

type Handler = (url: string, init?: RequestInit) => StubResponse | Promise<StubResponse>;

/** fetch stub whose per-request responses come from the handler. */
function stubDevelop(handler: Handler) {
  const mock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const out = await handler(String(input), init);
    return {
      ok: out.status >= 200 && out.status < 300,
      status: out.status,
      json: async () => out.body,
    } as Response;
  });
  vi.stubGlobal("fetch", mock);
  return mock;
}

function bodyOf(call: unknown[]) {
  return JSON.parse(String((call[1] as RequestInit | undefined)?.body));
}

/** Manually-resolved response for supersede tests. Executor form required:
 *  this lib target predates Promise.withResolvers (see useApi.test.tsx). */
function deferredResponse() {
  let resolve!: (value: StubResponse) => void;
  const promise = new Promise<StubResponse>((r) => {
    resolve = r;
  });
  return { promise, resolve };
}

const COMPILE_OK = {
  ok: true,
  select: "my_model",
  environment: "dev-alice",
  compiled_sql: "select 1 as id",
  duration_seconds: 0.42,
};

const PREVIEW_OK = {
  ok: true,
  select: "my_model",
  environment: "dev-alice",
  rows: [
    { id: 1, name: "a" },
    { id: 2, name: null },
  ],
  row_count: 2,
  limit: 100,
  truncated: false,
  duration_seconds: 0.5,
};

const FRESHNESS_OK = {
  ok: true,
  results: [
    { source: "raw_orders", status: "pass" },
    { source: "raw_events", status: "warn" },
    { source: "raw_logs", status: "error" },
  ],
  duration_seconds: 0.3,
};

async function fillNode(value = "my_model") {
  fireEvent.change(await screen.findByLabelText("Node name"), { target: { value } });
}

describe("Develop screen routing and navigation", () => {
  it("deep-links /develop with the Develop breadcrumb and nav entries in both bars", async () => {
    renderApp("/develop");
    expect(await screen.findByRole("heading", { name: "Develop" })).toBeInTheDocument();
    const breadcrumb = screen.getByRole("navigation", { name: "Breadcrumb" });
    expect(within(breadcrumb).getByText("Develop")).toBeInTheDocument();
    // Desktop sidebar + compact top bar each carry the nav entry.
    expect(screen.getAllByRole("link", { name: "Develop" })).toHaveLength(2);
  });

  it("prefills the node input from ?node=", async () => {
    renderApp("/develop?node=my_model");
    expect(await screen.findByLabelText("Node name")).toHaveValue("my_model");
  });

  it("loads the node input empty without the query param", async () => {
    renderApp("/develop");
    expect(await screen.findByLabelText("Node name")).toHaveValue("");
  });

  it("offers only compile, preview, and freshness as actions", async () => {
    renderApp("/develop");
    await screen.findByRole("button", { name: "Compile" });
    for (const pattern of [/^build/i, /^run now/i, /^run job/i, /^delete/i]) {
      expect(screen.queryByRole("button", { name: pattern })).toBeNull();
    }
  });
});

describe("Develop screen actions", () => {
  it("sends each action's exact body and shows the pending state", async () => {
    const mock = stubDevelop((url) => {
      if (url === "/api/develop/compile") return { status: 200, body: COMPILE_OK };
      if (url === "/api/develop/preview") return { status: 200, body: PREVIEW_OK };
      return { status: 200, body: FRESHNESS_OK };
    });
    renderApp("/develop");
    await fillNode();

    fireEvent.click(screen.getByRole("button", { name: "Compile" }));
    await screen.findByText(/Running compile/);
    fireEvent.click(screen.getByRole("button", { name: "Preview" }));
    await screen.findByText(/Running preview/);
    fireEvent.click(screen.getByRole("button", { name: "Freshness" }));
    await screen.findByText(/Running freshness/);
    // Results arrive; pending clears.
    await screen.findByText("Compiled SQL");

    expect(bodyOf(mock.mock.calls[0])).toEqual({ select: "my_model" });
    expect(bodyOf(mock.mock.calls[1])).toEqual({ select: "my_model", limit: 100 });
    expect(bodyOf(mock.mock.calls[2])).toEqual({});
    expect(mock.mock.calls[0][0].toString()).toBe("/api/develop/compile");
    expect(mock.mock.calls[1][0].toString()).toBe("/api/develop/preview");
    expect(mock.mock.calls[2][0].toString()).toBe("/api/develop/freshness");
  });

  it("sends the selected source for freshness", async () => {
    const mock = stubDevelop(() => ({ status: 200, body: FRESHNESS_OK }));
    renderApp("/develop");
    fireEvent.change(await screen.findByLabelText("Source (freshness)"), {
      target: { value: "raw_orders" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Freshness" }));
    await screen.findByText("Freshness results");
    expect(bodyOf(mock.mock.calls[0])).toEqual({ select: "raw_orders" });
  });

  it("disables compile and preview until a node name is entered", async () => {
    stubDevelop(() => ({ status: 200, body: COMPILE_OK }));
    renderApp("/develop");
    await screen.findByRole("button", { name: "Compile" });
    expect(screen.getByRole("button", { name: "Compile" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Preview" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Freshness" })).toBeEnabled();
    await fillNode();
    expect(screen.getByRole("button", { name: "Compile" })).toBeEnabled();
  });

  it("sends nothing while the user only edits inputs", async () => {
    const mock = stubDevelop(() => ({ status: 200, body: PREVIEW_OK }));
    renderApp("/develop");
    await fillNode("some_model");
    await fillNode("my_model");
    fireEvent.change(screen.getByLabelText("Preview limit"), { target: { value: "25" } });
    fireEvent.change(screen.getByLabelText("Source (freshness)"), {
      target: { value: "raw_orders" },
    });
    await new Promise((r) => setTimeout(r, 50));
    expect(mock).not.toHaveBeenCalled();
  });
});

describe("Develop screen results", () => {
  it("renders compile success with SQL, environment, duration, and copy", async () => {
    stubDevelop(() => ({ status: 200, body: COMPILE_OK }));
    renderApp("/develop");
    await fillNode();
    fireEvent.click(screen.getByRole("button", { name: "Compile" }));
    const region = await screen.findByRole("region", { name: "compile result" });
    expect(region).toHaveTextContent("select 1 as id");
    expect(region).toHaveTextContent("dev-alice");
    expect(region).toHaveTextContent("0.42s");
    expect(within(region).getByRole("button", { name: "Copy" })).toBeInTheDocument();
  });

  it("renders preview rows with row count and clears the pending state", async () => {
    stubDevelop(() => ({ status: 200, body: PREVIEW_OK }));
    renderApp("/develop");
    await fillNode();
    fireEvent.click(screen.getByRole("button", { name: "Preview" }));
    const region = await screen.findByRole("region", { name: "preview result" });
    expect(region).toHaveTextContent("2 rows");
    expect(region).toHaveTextContent("0.5s");
    expect(screen.queryByText(/Running preview/)).toBeNull();
    // Union-of-keys columns from the row objects.
    expect(screen.getByRole("columnheader", { name: "id" })).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: "name" })).toBeInTheDocument();
    expect(screen.getByText("a")).toBeInTheDocument();
    expect(screen.queryByText(/Truncated/)).toBeNull();
  });

  it("shows a truncation marker when the response was truncated", async () => {
    stubDevelop(() => ({
      status: 200,
      body: { ...PREVIEW_OK, truncated: true, row_count: 1000 },
    }));
    renderApp("/develop");
    await fillNode();
    fireEvent.click(screen.getByRole("button", { name: "Preview" }));
    const region = await screen.findByRole("region", { name: "preview result" });
    expect(region).toHaveTextContent("1000 rows");
    expect(within(region).getByRole("status")).toHaveTextContent("Truncated");
  });

  it("shows the empty state for a zero-row preview", async () => {
    stubDevelop(() => ({
      status: 200,
      body: { ...PREVIEW_OK, rows: [], row_count: 0 },
    }));
    renderApp("/develop");
    await fillNode();
    fireEvent.click(screen.getByRole("button", { name: "Preview" }));
    expect(await screen.findByText("No rows returned")).toBeInTheDocument();
  });

  it("renders freshness results with per-source status chips", async () => {
    stubDevelop(() => ({ status: 200, body: FRESHNESS_OK }));
    renderApp("/develop");
    fireEvent.click(await screen.findByRole("button", { name: "Freshness" }));
    const region = await screen.findByRole("region", { name: "freshness result" });
    expect(region).toHaveTextContent("3 sources");
    expect(region).toHaveTextContent("0.3s");
    expect(screen.getByText("raw_orders").closest("tr")).toHaveTextContent("Pass");
    expect(screen.getByText("raw_events").closest("tr")).toHaveTextContent("Warn");
    expect(screen.getByText("raw_logs").closest("tr")).toHaveTextContent("Error");
  });

  it("renders dbt failures as inline data for all three actions, never navigating", async () => {
    const dbtFailure = {
      ok: false,
      errors: [{ node: "broken_model", message: "ref('missing') not found" }],
      duration_seconds: 0.1,
    };
    stubDevelop(() => ({ status: 200, body: dbtFailure }));
    const router = renderApp("/develop");
    await fillNode();

    fireEvent.click(screen.getByRole("button", { name: "Compile" }));
    let errors = await screen.findByRole("region", { name: "compile errors" });
    expect(errors).toHaveTextContent("broken_model");
    expect(errors).toHaveTextContent("ref('missing') not found");

    fireEvent.click(screen.getByRole("button", { name: "Preview" }));
    errors = await screen.findByRole("region", { name: "preview errors" });
    expect(errors).toHaveTextContent("broken_model");

    fireEvent.click(screen.getByRole("button", { name: "Freshness" }));
    errors = await screen.findByRole("region", { name: "freshness errors" });
    expect(errors).toHaveTextContent("broken_model");

    expect(router.state.location.pathname).toBe("/develop");
    // No envelope notice anywhere: dbt failures are data, not errors.
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  });
});

describe("Develop screen executor bounds", () => {
  it("supersedes an in-flight action: the old request aborts and its stale response never lands", async () => {
    const first = deferredResponse();
    const second = deferredResponse();
    const signals: (AbortSignal | null | undefined)[] = [];
    let call = 0;
    stubDevelop((_url, init) => {
      signals.push(init?.signal);
      call += 1;
      return call === 1 ? first.promise : second.promise;
    });
    renderApp("/develop");
    await fillNode();

    fireEvent.click(screen.getByRole("button", { name: "Preview" }));
    fireEvent.click(screen.getByRole("button", { name: "Preview" }));
    // At most one request per action flies: the second run aborted the first.
    expect(signals[0]?.aborted).toBe(true);

    // The newer request resolves first; the stale one lands afterwards.
    second.resolve({
      status: 200,
      body: { ...PREVIEW_OK, rows: [{ id: 99 }], row_count: 1 },
    });
    const region = await screen.findByRole("region", { name: "preview result" });
    expect(region).toHaveTextContent("1 row");
    first.resolve({ status: 200, body: PREVIEW_OK });
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.getByRole("region", { name: "preview result" })).toHaveTextContent("1 row");
  });
});

describe("Develop screen error envelopes", () => {
  it.each([400, 403, 404, 413, 504])(
    "shows a %s envelope as a retryable notice, no result, and retries exactly once",
    async (status) => {
      let previewCalls = 0;
      const mock = stubDevelop((url, init) => {
        if (url === "/api/develop/preview") {
          previewCalls += 1;
          if (previewCalls === 1 && init !== undefined)
            return {
              status,
              body: { error: { code: "execution_timeout", message: "bounded execution failed" } },
            };
        }
        return { status: 200, body: PREVIEW_OK };
      });
      const router = renderApp("/develop");
      await fillNode();
      fireEvent.click(screen.getByRole("button", { name: "Preview" }));

      const alert = await screen.findByRole("alert");
      expect(alert).toHaveTextContent("Couldn’t run preview:");
      expect(alert).toHaveTextContent("bounded execution failed");
      expect(screen.queryByRole("region", { name: "preview result" })).toBeNull();
      expect(router.state.location.pathname).toBe("/develop");

      fireEvent.click(within(alert).getByRole("button", { name: "Retry" }));
      await screen.findByRole("region", { name: "preview result" });
      expect(previewCalls).toBe(2);
      expect(mock).toHaveBeenCalled();
    },
  );
});
