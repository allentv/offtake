/**
 * Device-approval screen (add-dev-proxy task 4.3, design D1): the loader
 * redirect through /login, the approve / deny decisions, the mid-page
 * session-death redirect, and the terminal states without buttons.
 */

import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { RouterProvider, createMemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { routes } from "../../app/router";

afterEach(() => {
  vi.unstubAllGlobals();
});

interface StubResult {
  ok: boolean;
  status: number;
  body: unknown;
}

/** Per-URL fetch stub with real ok/status control (error envelopes included). */
function stubApi(handler: (url: string) => StubResult) {
  const mock = vi.fn(async (input: RequestInfo | URL) => {
    const { ok, status, body } = handler(String(input));
    return { ok, status, json: async () => body } as Response;
  });
  vi.stubGlobal("fetch", mock);
  return mock;
}

function renderAt(path: string) {
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  render(<RouterProvider router={router} />);
  return router;
}

const FINGERPRINT = "a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f60718293a4b5c6d7e8f90";

function session(): StubResult {
  return { ok: true, status: 200, body: { subject: "alice", method: "password" } };
}

function pendingRequest(overrides: Record<string, unknown> = {}): StubResult {
  return {
    ok: true,
    status: 200,
    body: {
      request_id: "req-1",
      status: "pending",
      device_id: "dev-1",
      label: "workstation",
      fingerprint: FINGERPRINT,
      ...overrides,
    },
  };
}

function requestPath(suffix = ""): string {
  return `/api/auth/device-requests/req-1${suffix}`;
}

describe("device approval screen", () => {
  it("redirects a signed-out open to /login carrying the approval URL as next", async () => {
    const fetchMock = stubApi((url) =>
      url === "/api/auth/session"
        ? {
            ok: false,
            status: 401,
            body: { error: { code: "unauthorized", message: "authentication required" } },
          }
        : { ok: true, status: 200, body: {} },
    );
    const router = renderAt("/devices/approve?request_id=req-1");

    expect(await screen.findByText("Sign in to Offtake")).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/login");
    expect(router.state.location.search).toBe("?next=%2Fdevices%2Fapprove%3Frequest_id%3Dreq-1");
    // The approval page never rendered — nothing was fetched, no grant path touched.
    expect(fetchMock.mock.calls.some(([input]) => String(input).includes("device-requests"))).toBe(
      false,
    );
  });

  it("showing the pending request with label and selectable fingerprint, then approving", async () => {
    const fetchMock = stubApi((url) => {
      if (url === "/api/auth/session") return session();
      if (url === requestPath("/approve"))
        return {
          ok: true,
          status: 200,
          body: {
            status: "approved",
            device_id: "dev-1",
            label: "workstation",
            fingerprint: FINGERPRINT,
            subject: "alice@example.com",
          },
        };
      if (url === requestPath()) return pendingRequest();
      return { ok: true, status: 200, body: {} };
    });
    renderAt("/devices/approve?request_id=req-1");

    expect(await screen.findByText("workstation")).toBeInTheDocument();
    // Truncated on screen, full value in the title for copy/reference.
    expect(screen.getByTitle(FINGERPRINT)).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Approve" }));

    // Calls as (url, init) pairs — the repo's cast convention for the stub's
    // single-parameter mock signature (see ApprovalsScreen tests).
    const calls = fetchMock.mock.calls as unknown[][];
    const approve = calls.find(([input]) => String(input).endsWith("/approve"));
    expect(approve).toBeDefined();
    expect((approve![1] as RequestInit).method).toBe("POST");
    // The grant is shown bound to the subject from the approve response.
    expect(await screen.findByText(/alice@example\.com/)).toBeInTheDocument();
    expect(screen.getByText("Device approved")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Deny" })).not.toBeInTheDocument();
  });

  it("denying posts the denial and renders the denied state with no grant", async () => {
    const fetchMock = stubApi((url) => {
      if (url === "/api/auth/session") return session();
      if (url === requestPath("/deny"))
        return { ok: true, status: 200, body: { status: "denied", device_id: "dev-1" } };
      if (url === requestPath()) return pendingRequest();
      return { ok: true, status: 200, body: {} };
    });
    renderAt("/devices/approve?request_id=req-1");

    await userEvent.click(await screen.findByRole("button", { name: "Deny" }));

    const calls = fetchMock.mock.calls as unknown[][];
    const deny = calls.find(([input]) => String(input).endsWith("/deny"));
    expect(deny).toBeDefined();
    expect((deny![1] as RequestInit).method).toBe("POST");
    expect(await screen.findByText("Device login denied")).toBeInTheDocument();
    expect(screen.queryByText(/bound to/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Deny" })).not.toBeInTheDocument();
  });

  it("shows the expired terminal state without decision buttons", async () => {
    stubApi((url) => {
      if (url === "/api/auth/session") return session();
      if (url === requestPath()) return pendingRequest({ status: "expired" });
      return { ok: true, status: 200, body: {} };
    });
    renderAt("/devices/approve?request_id=req-1");

    expect(await screen.findByText("Device request expired")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Deny" })).not.toBeInTheDocument();
  });

  it("surfaces a 404 as an error notice without decision buttons", async () => {
    stubApi((url) => {
      if (url === "/api/auth/session") return session();
      if (url === requestPath())
        return {
          ok: false,
          status: 404,
          body: { error: { code: "not_found", message: "unknown device request" } },
        };
      return { ok: true, status: 200, body: {} };
    });
    renderAt("/devices/approve?request_id=req-1");

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("unknown device request");
    expect(screen.queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Deny" })).not.toBeInTheDocument();
  });

  it("redirects back through /login when the session dies mid-page", async () => {
    stubApi((url) => {
      if (url === "/api/auth/session") return session();
      if (url === requestPath("/approve"))
        return {
          ok: false,
          status: 401,
          body: { error: { code: "unauthorized", message: "authentication required" } },
        };
      if (url === requestPath()) return pendingRequest();
      return { ok: true, status: 200, body: {} };
    });
    const router = renderAt("/devices/approve?request_id=req-1");

    await userEvent.click(await screen.findByRole("button", { name: "Approve" }));

    expect(await screen.findByText("Sign in to Offtake")).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/login");
    expect(router.state.location.search).toBe("?next=%2Fdevices%2Fapprove%3Frequest_id%3Dreq-1");
  });
});
