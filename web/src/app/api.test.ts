import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, apiGet } from "./api";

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
