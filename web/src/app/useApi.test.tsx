import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { stubFetch } from "../test/helpers";
import { useApi, type UseApiOptions } from "./useApi";

/** `loading` for every render after the first success: a background
 *  refresh that drops back to loading (flicker) shows up as a `true`. */
const loadingTrace: boolean[] = [];

function Harness({ path, options }: { path: string; options?: UseApiOptions }) {
  const { data, error, loading, reload, updatedAt } = useApi<{ n: number }>(path, options);
  if (data !== null) loadingTrace.push(loading);
  return (
    <div>
      <span data-testid="data">{data === null ? "none" : String(data.n)}</span>
      <span data-testid="error">{error ?? ""}</span>
      <span data-testid="updated">{updatedAt === null ? "never" : "set"}</span>
      <button type="button" onClick={reload}>
        Reload
      </button>
    </div>
  );
}

const ok = (payload: unknown): Response =>
  ({ ok: true, status: 200, json: async () => payload }) as Response;

describe("useApi", () => {
  it("fetches once by default and records updatedAt after the first success", async () => {
    const fetchMock = stubFetch({ "/api/x": { n: 1 } });
    render(<Harness path="/api/x" />);

    expect(await screen.findByText("1")).toBeInTheDocument();
    expect(screen.getByTestId("updated")).toHaveTextContent("set");
    // Executor form required: this lib target predates Promise.withResolvers.
    await new Promise((resolve) => setTimeout(resolve, 40));
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("refreshes on the interval without dropping back to loading", async () => {
    const fetchMock = stubFetch({ "/api/x": { n: 3 } });
    fetchMock.mockResolvedValueOnce(ok({ n: 1 })).mockResolvedValueOnce(ok({ n: 2 }));
    loadingTrace.length = 0;
    render(<Harness path="/api/x" options={{ refreshMs: 200 }} />);

    expect(await screen.findByText("1")).toBeInTheDocument();
    await waitFor(() => expect(screen.getByTestId("data")).toHaveTextContent("2"), {
      timeout: 1500,
    });
    expect(screen.getByTestId("error")).toHaveTextContent("");
    // Once data is on screen it never drops back to the loading state.
    expect(loadingTrace.filter(Boolean)).toHaveLength(0);
  });

  it("keeps the last data and surfaces the error when a background refresh fails, then recovers", async () => {
    const user = userEvent.setup();
    const fetchMock = stubFetch({ "/api/x": { n: 3 } });
    fetchMock.mockResolvedValueOnce(ok({ n: 1 })).mockResolvedValueOnce({
      ok: false,
      status: 500,
      json: async () => ({ error: { code: "internal", message: "backend exploded" } }),
    } as Response);
    render(<Harness path="/api/x" options={{ refreshMs: 200 }} />);

    expect(await screen.findByText("1")).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.getByTestId("error")).toHaveTextContent("backend exploded"),
    );
    expect(screen.getByTestId("data")).toHaveTextContent("1");
    expect(screen.getByTestId("updated")).toHaveTextContent("set");

    await user.click(screen.getByRole("button", { name: "Reload" }));
    await waitFor(() => expect(screen.getByTestId("data")).toHaveTextContent("3"));
    expect(screen.getByTestId("error")).toHaveTextContent("");
  });
});
