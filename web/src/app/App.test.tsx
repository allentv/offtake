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

/** The desktop sidebar keeps the "Primary" label inside its <aside>. */
function sidebarNav() {
  return within(screen.getByRole("complementary")).getByRole("navigation", {
    name: "Primary",
  });
}

/**
 * The compact top-bar nav below `md` shares the "Primary" label (only one
 * breakpoint's copy is ever visible in a real browser), so scope it to
 * whichever Primary nav sits outside the aside.
 */
function topNav() {
  const aside = screen.getByRole("complementary");
  const nav = screen
    .getAllByRole("navigation", { name: "Primary" })
    .find((candidate) => !aside.contains(candidate));
  if (!nav) throw new Error("compact top-bar navigation missing");
  return nav;
}

describe("app shell", () => {
  it("deep-links the runs screen with navigation and area highlight intact", async () => {
    stubFetch({ "/api/runs": { runs: [] } });
    renderAt("/runs");

    expect(await screen.findByText("No runs yet")).toBeInTheDocument();
    // Both breakpoint copies of the nav render the same active state.
    for (const link of screen.getAllByRole("link", { name: "Runs" })) {
      expect(link).toHaveAttribute("aria-current", "page");
    }
    for (const link of screen.getAllByRole("link", { name: "Jobs" })) {
      expect(link).not.toHaveAttribute("aria-current");
    }
    expect(within(topNav()).getByRole("link", { name: "Data sources" })).toBeInTheDocument();

    expect(within(sidebarNav()).getByText("Orchestration")).toHaveAttribute(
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

    // Navigate through the compact top bar: the small-screen shell is live.
    await user.click(within(topNav()).getByRole("link", { name: "Jobs" }));

    expect(await screen.findByText("nightly")).toBeInTheDocument();
    for (const link of screen.getAllByRole("link", { name: "Jobs" })) {
      expect(link).toHaveAttribute("aria-current", "page");
    }
    for (const link of screen.getAllByRole("link", { name: "Runs" })) {
      expect(link).not.toHaveAttribute("aria-current");
    }

    expect(within(sidebarNav()).getByText("Orchestration")).toHaveAttribute(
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
    expect(within(sidebarNav()).getByText("Orchestration")).toHaveAttribute(
      "data-current-area",
      "false",
    );
    expect(document.title).toBe("Data sources · Offtake");
  });

  it("redirects the root path to Jobs", async () => {
    stubFetch({ "/api/jobs": { jobs: [] } });
    renderAt("/");

    expect(await screen.findByText("No jobs yet")).toBeInTheDocument();
    for (const link of screen.getAllByRole("link", { name: "Jobs" })) {
      expect(link).toHaveAttribute("aria-current", "page");
    }
    expect(sidebarNav()).toBeInTheDocument();
    expect(topNav()).toBeInTheDocument();
    // Docs stay reachable from either breakpoint as a full page load to the proxy.
    for (const link of screen.getAllByRole("link", { name: "Docs" })) {
      expect(link).toHaveAttribute("href", "/docs/");
    }
  });

  it("titles the tab from the route and follows navigation", async () => {
    const user = userEvent.setup();
    stubFetch({ "/api/runs": { runs: [] }, "/api/jobs": { jobs: [] } });
    renderAt("/runs");

    expect(await screen.findByText("No runs yet")).toBeInTheDocument();
    expect(document.title).toBe("Runs · Offtake");

    await user.click(within(topNav()).getByRole("link", { name: "Jobs" }));
    expect(await screen.findByText("No jobs yet")).toBeInTheDocument();
    expect(document.title).toBe("Jobs · Offtake");
  });

  it("offers both settings entries with active states from a deep link", async () => {
    stubFetch({ "/api/alerts/channels": { slack: true, email: false } });
    renderAt("/settings/notifications");

    expect(await screen.findByText("What fires")).toBeInTheDocument();
    // Both breakpoint copies render each entry; only the current one is marked.
    for (const link of screen.getAllByRole("link", { name: "Notification settings" })) {
      expect(link).toHaveAttribute("aria-current", "page");
    }
    for (const link of screen.getAllByRole("link", { name: "Environment settings" })) {
      expect(link).not.toHaveAttribute("aria-current");
    }
    expect(within(sidebarNav()).getByText("Settings")).toHaveAttribute("data-current-area", "true");
    const breadcrumb = screen.getByRole("navigation", { name: "Breadcrumb" });
    expect(within(breadcrumb).getByText("Settings")).toBeInTheDocument();
    expect(within(breadcrumb).getByText("Notification settings")).toBeInTheDocument();
  });

  it("reaches Notification settings from the nav on any screen", async () => {
    const user = userEvent.setup();
    stubFetch({ "/api/runs": { runs: [] }, "/api/alerts/channels": { slack: true, email: false } });
    renderAt("/runs");

    expect(await screen.findByText("No runs yet")).toBeInTheDocument();
    expect(within(sidebarNav()).getByText("Settings")).toHaveAttribute(
      "data-current-area",
      "false",
    );

    await user.click(within(topNav()).getByRole("link", { name: "Notification settings" }));

    expect(await screen.findByText("What fires")).toBeInTheDocument();
    expect(within(sidebarNav()).getByText("Settings")).toHaveAttribute(
      "data-current-area",
      "true",
    );
    expect(within(sidebarNav()).getByText("Orchestration")).toHaveAttribute(
      "data-current-area",
      "false",
    );
  });

  it("offers a skip link as the first tab stop, targeting the main landmark", async () => {
    const user = userEvent.setup();
    stubFetch({ "/api/jobs": { jobs: [] } });
    renderAt("/jobs");

    expect(await screen.findByText("No jobs yet")).toBeInTheDocument();
    const skip = screen.getByRole("link", { name: "Skip to content" });
    expect(skip).toHaveAttribute("href", "#main");
    expect(screen.getByRole("main")).toHaveAttribute("id", "main");
    expect(screen.getByRole("main")).toHaveAttribute("tabindex", "-1");

    await user.tab();
    expect(skip).toHaveFocus();
  });
});
