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
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const { ok, status, body } = handler(String(input));
      return { ok, status, json: async () => body } as Response;
    }),
  );
}

function renderAt(path: string) {
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  render(<RouterProvider router={router} />);
  return router;
}

function methods(password: boolean, oidc: boolean): StubResult {
  return { ok: true, status: 200, body: { password, oidc } };
}

describe("login screen", () => {
  it("offers both configured methods", async () => {
    stubApi(() => methods(true, true));
    renderAt("/login");

    expect(await screen.findByLabelText("Username")).toBeInTheDocument();
    expect(screen.getByLabelText("Password")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Sign in with OpenID Connect" })).toHaveAttribute(
      "href",
      "/api/auth/oidc/start?next=%2Fjobs",
    );
  });

  it("offers OIDC only when no password account is configured", async () => {
    stubApi(() => methods(false, true));
    renderAt("/login");

    expect(await screen.findByRole("link", { name: "Sign in with OpenID Connect" })).toBeInTheDocument();
    expect(screen.queryByLabelText("Username")).not.toBeInTheDocument();
  });

  it("shows setup guidance when nothing is configured", async () => {
    stubApi(() => methods(false, false));
    renderAt("/login");

    expect(await screen.findByText("No authentication method is configured.")).toBeInTheDocument();
    expect(screen.getByText("OFFTAKE_AUTH_USERS")).toBeInTheDocument();
    expect(screen.getByText("OFFTAKE_OIDC_ISSUER")).toBeInTheDocument();
    expect(screen.queryByLabelText("Username")).not.toBeInTheDocument();
  });

  it("shows a generic error for rejected credentials", async () => {
    stubApi((url) =>
      url === "/api/auth/login"
        ? { ok: false, status: 401, body: { error: { code: "invalid_credentials", message: "authentication failed" } } }
        : methods(true, false),
    );
    renderAt("/login");

    await userEvent.type(await screen.findByLabelText("Username"), "dev");
    await userEvent.type(screen.getByLabelText("Password"), "wrong-password");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Authentication failed. Check your username and password.");
    expect(alert).not.toHaveTextContent("nobody"); // no account-existence hints
  });
});

describe("session guard", () => {
  it("redirects a signed-out deep link to the login screen", async () => {
    stubApi((url) => {
      if (url === "/api/auth/session") {
        return { ok: false, status: 401, body: { error: { code: "unauthorized", message: "authentication required" } } };
      }
      return methods(url === "/api/auth/methods", false);
    });
    const router = renderAt("/runs");

    expect(await screen.findByLabelText("Username")).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/login");
    expect(router.state.location.search).toBe("?next=%2Fruns");
  });

  it("signs out through the header control", async () => {
    stubApi((url) => {
      if (url === "/api/auth/session") {
        return { ok: true, status: 200, body: { subject: "alice", method: "password" } };
      }
      if (url === "/api/jobs") {
        return { ok: true, status: 200, body: { jobs: [] } };
      }
      return methods(url === "/api/auth/methods", false);
    });
    const router = renderAt("/jobs");

    expect(await screen.findByText("alice")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Log out" }));

    expect(await screen.findByLabelText("Username")).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/login");
  });
});
