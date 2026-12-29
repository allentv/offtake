import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, apiGet, lineageApi } from "./api";

afterEach(() => {
  vi.unstubAllGlobals();
});

function stubResponse(ok: boolean, status: number, json: unknown) {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue({ ok, status, json: async () => json }),
  );
}

describe("apiGet", () => {
  it("parses a success payload", async () => {
    stubResponse(true, 200, { status: "ok" });
    await expect(apiGet("/api/health")).resolves.toEqual({ status: "ok" });
  });

  it("surfaces the JSON error envelope as an ApiError", async () => {
    stubResponse(false, 502, {
      error: { code: "upstream_error", message: "airflow API unreachable" },
    });

    const error = await apiGet("/api/runs").catch((caught: unknown) => caught);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({
      status: 502,
      code: "upstream_error",
      message: "airflow API unreachable",
    });
  });

  it("falls back to a status message when the body is not JSON", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: false,
        status: 500,
        json: async () => {
          throw new SyntaxError("not json");
        },
      }),
    );

    await expect(apiGet("/api/jobs")).rejects.toThrow("request failed with status 500");
  });
});

describe("lineage endpoints", () => {
  it("builds the documented paths, encoding run ids", async () => {
    const fetchMock = vi.fn(async (_input: RequestInfo | URL): Promise<Response> =>
      ({ ok: true, status: 200, json: async () => ({}) }) as Response,
    );
    vi.stubGlobal("fetch", fetchMock);

    await apiGet(lineageApi.graph);
    await apiGet(lineageApi.blastRadius("ship /7"));
    await apiGet(lineageApi.results("ship /7"));

    expect(fetchMock.mock.calls.map(([input]) => String(input))).toEqual([
      "/api/lineage",
      "/api/runs/ship%20%2F7/blast-radius",
      "/api/runs/ship%20%2F7/results",
    ]);
    expect(fetchMock).toHaveBeenCalledWith("/api/lineage", expect.objectContaining({ method: "GET" }));
  });

  it("surfaces the lineage 404 envelope as an ApiError", async () => {
    stubResponse(false, 404, {
      error: { code: "not_found", message: "no lineage manifest available" },
    });

    const error = await apiGet(lineageApi.graph).catch((caught: unknown) => caught);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({
      status: 404,
      code: "not_found",
      message: "no lineage manifest available",
    });
  });
});
