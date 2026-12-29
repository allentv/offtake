import { vi } from "vitest";

/** Stub global fetch with canned per-URL JSON payloads. */
export function stubFetch(responses: Record<string, unknown>) {
  const mock = vi.fn(async (input: RequestInfo | URL) => {
    const payload = responses[String(input)];
    return {
      ok: true,
      status: 200,
      json: async () => payload ?? {},
    } as Response;
  });
  vi.stubGlobal("fetch", mock);
  return mock;
}
