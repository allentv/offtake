import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { RouterProvider, createMemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { stubFetch } from "../test/helpers";
import { routes } from "./router";

afterEach(() => {
  vi.unstubAllGlobals();
});

function renderAt(path: string) {
  render(<RouterProvider router={createMemoryRouter(routes, { initialEntries: [path] })} />);
}

describe("app shell", () => {
  it("deep-links the runs screen with navigation and area highlight intact", async () => {
    stubFetch({ "/api/runs": { runs: [] } });
    renderAt("/runs");

    expect(await screen.findByText("No runs yet")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Jobs" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Runs" })).toHaveAttribute("aria-current", "page");

    const primary = screen.getByRole("navigation", { name: "Primary" });
    expect(within(primary).getByText("Orchestration")).toHaveAttribute(
      "data-current-area",
      "true",
    );

    const breadcrumb = screen.getByRole("navigation", { name: "Breadcrumb" });
    expect(within(breadcrumb).getByText("Orchestration")).toBeInTheDocument();
    expect(within(breadcrumb).getByText("Runs")).toBeInTheDocument();
  });

  it("navigates from runs to Jobs and moves the highlight and breadcrumb", async () => {
    const user = userEvent.setup();
    stubFetch({
      "/api/runs": { runs: [] },
      "/api/jobs": {
        jobs: [
          {
            name: "nightly",
            schedule: "0 3 * * *",
            dbt_args: ["--target", "dev"],
            freshness: true,
            docs_refresh: true,
            apply: false,
            environment: "Dev/CI",
          },
        ],
      },
    });
    renderAt("/runs");
    expect(await screen.findByText("No runs yet")).toBeInTheDocument();

    await user.click(screen.getByRole("link", { name: "Jobs" }));

    expect(await screen.findByText("nightly")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Jobs" })).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("link", { name: "Runs" })).not.toHaveAttribute("aria-current");

    const primary = screen.getByRole("navigation", { name: "Primary" });
    expect(within(primary).getByText("Orchestration")).toHaveAttribute(
      "data-current-area",
      "true",
    );

    const breadcrumb = screen.getByRole("navigation", { name: "Breadcrumb" });
    expect(within(breadcrumb).getByText("Orchestration")).toBeInTheDocument();
    expect(within(breadcrumb).getByText("Jobs")).toBeInTheDocument();
  });

  it("treats data sources as its own breadcrumb area", async () => {
    stubFetch({ "/api/freshness": { produced_at: null, results: null } });
    renderAt("/data-sources");

    expect(await screen.findByText("No freshness results yet")).toBeInTheDocument();
    const breadcrumb = screen.getByRole("navigation", { name: "Breadcrumb" });
    expect(within(breadcrumb).getByText("Data sources")).toBeInTheDocument();
    expect(within(breadcrumb).queryByText("Orchestration")).not.toBeInTheDocument();
    const primary = screen.getByRole("navigation", { name: "Primary" });
    expect(within(primary).getByText("Orchestration")).toHaveAttribute(
      "data-current-area",
      "false",
    );
  });

  it("redirects the root path to Jobs", async () => {
    stubFetch({ "/api/jobs": { jobs: [] } });
    renderAt("/");

    expect(await screen.findByText("No jobs yet")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Jobs" })).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("navigation", { name: "Breadcrumb" })).toBeInTheDocument();
    // Docs stay reachable from the shell as a full page load to the proxy.
    expect(screen.getByRole("link", { name: "Docs" })).toHaveAttribute("href", "/docs/");
  });
});
