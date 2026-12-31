/**
 * Approvals screen (add-prod-apply-approval task 5.3, design D7):
 * deep-linked /approvals under the Orchestration nav, the pending table,
 * and the approve / reject-with-reason actions wired to the API.
 */

import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { RouterProvider, createMemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { routes } from "../../app/router";
import { stubFetch } from "../../test/helpers";

afterEach(() => {
  vi.unstubAllGlobals();
});

const REQUEST = {
  run_id: "ship__20261231T100000000000",
  job: "ship",
  status: "pending",
  requester: "alice",
  requested_at: "2026-12-31T10:00:00+00:00",
  approver: null,
  decided_at: null,
  reason: null,
};

function renderAt(path: string) {
  render(<RouterProvider router={createMemoryRouter(routes, { initialEntries: [path] })} />);
}

/** Calls as (url, init) pairs — the repo's cast convention for the stub's
 *  single-parameter mock signature (see JobsList/RunDetail tests). */
function decisionCall(calls: unknown[][], suffix: string): [string, RequestInit] | undefined {
  const match = calls.find(([input]) => String(input).endsWith(suffix));
  return match ? [String(match[0]), (match[1] ?? {}) as RequestInit] : undefined;
}

describe("ApprovalsScreen", () => {
  it("renders the pending request with job, run, requester and requested-at", async () => {
    stubFetch({ "/api/apply-requests": { apply_requests: [REQUEST] } });
    renderAt("/approvals");

    expect(await screen.findByRole("link", { name: "ship" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: REQUEST.run_id })).toHaveAttribute(
      "href",
      `/runs/${REQUEST.run_id}`,
    );
    expect(screen.getByText("alice")).toBeInTheDocument();
    expect(screen.getByText("2026-12-31 10:00 UTC")).toBeInTheDocument();
  });

  it("approving fires the decision API call", async () => {
    const user = userEvent.setup();
    const fetchMock = stubFetch({ "/api/apply-requests": { apply_requests: [REQUEST] } });
    renderAt("/approvals");

    await user.click(await screen.findByRole("button", { name: "Approve" }));

    const decision = decisionCall(fetchMock.mock.calls as unknown[][], "/approve");
    expect(decision).toBeDefined();
    expect(decision?.[1].method).toBe("POST");
  });

  it("rejecting sends the typed reason", async () => {
    const user = userEvent.setup();
    const fetchMock = stubFetch({ "/api/apply-requests": { apply_requests: [REQUEST] } });
    renderAt("/approvals");

    await user.click(await screen.findByRole("button", { name: "Reject" }));
    await user.type(
      screen.getByRole("textbox", { name: `Reject reason for ${REQUEST.run_id}` }),
      "needs review",
    );
    await user.click(screen.getByRole("button", { name: "Confirm reject" }));

    const decision = decisionCall(fetchMock.mock.calls as unknown[][], "/reject");
    expect(decision).toBeDefined();
    expect(decision?.[1].method).toBe("POST");
    expect(JSON.parse(String(decision?.[1].body))).toEqual({ reason: "needs review" });
  });

  it("shows the empty state when nothing is pending", async () => {
    stubFetch({ "/api/apply-requests": { apply_requests: [] } });
    renderAt("/approvals");

    expect(await screen.findByText("No pending approvals")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve" })).toBeNull();
  });

  it("deep-links /approvals with the nav highlighting Orchestration", async () => {
    stubFetch({ "/api/apply-requests": { apply_requests: [REQUEST] } });
    renderAt("/approvals");

    expect(await screen.findByRole("link", { name: "ship" })).toBeInTheDocument();
    for (const link of screen.getAllByRole("link", { name: "Approvals" })) {
      expect(link).toHaveAttribute("aria-current", "page");
    }
    const aside = screen.getByRole("complementary");
    const sidebarNav = within(aside).getByRole("navigation", { name: "Primary" });
    expect(within(sidebarNav).getByText("Orchestration")).toHaveAttribute(
      "data-current-area",
      "true",
    );
    const breadcrumb = screen.getByRole("navigation", { name: "Breadcrumb" });
    expect(within(breadcrumb).getByText("Orchestration")).toBeInTheDocument();
    expect(within(breadcrumb).getByText("Approvals")).toBeInTheDocument();
  });
});
