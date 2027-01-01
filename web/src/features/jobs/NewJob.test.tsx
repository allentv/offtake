import { act, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider, type RouteObject } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../../app/App";
import { stubFetch } from "../../test/helpers";
import JobsList from "./JobsList";
import { jobRoutes } from "./routes";
import type { JobRow } from "./types";

const originalClipboard = Object.getOwnPropertyDescriptor(navigator, "clipboard");

afterEach(() => {
  if (originalClipboard) Object.defineProperty(navigator, "clipboard", originalClipboard);
  else Reflect.deleteProperty(navigator, "clipboard");
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

const TEMPLATES = {
  presets: {
    nightly: 'version: 1\nproject: "demo"\njobs:\n  - name: "nightly"\n',
    manual: 'version: 1\nproject: "demo"\njobs:\n  - name: "manual"\n',
    apply: 'version: 1\nproject: "demo"\njobs:\n  - name: "apply"\n',
  },
};

const VALIDATE_OK = {
  valid: true,
  version: 1,
  project: "demo",
  jobs: [{ name: "nightly", schedule: null, target: "dev", apply: false }],
};

const NIGHTLY_JOB: JobRow = {
  name: "nightly",
  schedule: "0 3 * * *",
  dbt_args: ["--select", "tag:daily"],
  freshness: false,
  docs_refresh: false,
  apply: false,
  environment: "Dev/CI",
};

/** Stub a 400 validate envelope while every other URL succeeds. */
function stubValidateError(error: Record<string, unknown>) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      if (String(input) === "/api/jobs/validate")
        return { ok: false, status: 400, json: async () => ({ error }) } as Response;
      return { ok: true, status: 200, json: async () => TEMPLATES } as Response;
    }),
  );
}

/** The real route shape under App: Orchestration → Jobs → {list, routes}. */
function renderApp(initialEntry: string) {
  const routes: RouteObject[] = [
    {
      path: "/",
      element: <App />,
      children: [
        {
          id: "orchestration",
          handle: { crumb: "Orchestration" },
          children: [
            {
              path: "/jobs",
              handle: { crumb: "Jobs", to: "/jobs" },
              children: [{ index: true, element: <JobsList /> }, ...jobRoutes],
            },
          ],
        },
      ],
    },
  ];
  const router = createMemoryRouter(routes, { initialEntries: [initialEntry] });
  render(<RouterProvider router={router} />);
  return router;
}

function validateCalls(fetchMock: { mock: { calls: unknown[][] } }) {
  return fetchMock.mock.calls.filter(([url]) => String(url) === "/api/jobs/validate");
}

/** The scaffold flow offers no server-side job actions — assert none exist. */
function expectNoServerJobActions() {
  for (const pattern of [/^save/i, /^edit/i, /^delete/i]) {
    expect(screen.queryByRole("button", { name: pattern })).toBeNull();
    expect(screen.queryByRole("link", { name: pattern })).toBeNull();
  }
}

describe("NewJob", () => {
  it("shows an inline field error with its field path and stays on the screen", async () => {
    stubValidateError({
      code: "invalid_job_spec",
      message: "target prod requires apply: true",
      field: "jobs[0].target",
    });
    const router = renderApp("/jobs/new");

    fireEvent.change(screen.getByLabelText("Target"), { target: { value: "prod" } });

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("target prod requires apply: true");
    expect(alert).toHaveTextContent("jobs[0].target");
    // Inline: the error renders with its own input, not as a new screen.
    expect(screen.getByLabelText("Target").parentElement).toHaveTextContent("jobs[0].target");
    expect(router.state.location.pathname).toBe("/jobs/new");
    expectNoServerJobActions();
  });

  it("shows the full validated YAML with a copy control and no save/edit/delete action", async () => {
    stubFetch({ "/api/jobs/templates": TEMPLATES, "/api/jobs/validate": VALIDATE_OK });
    const writeText = vi.fn(async (_text: string) => undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    renderApp("/jobs/new");

    // Validation is edit-gated; shape the project to get a passing spec.
    fireEvent.change(screen.getByLabelText("Project"), { target: { value: "analytics" } });

    const region = await screen.findByRole("region", { name: "Generated YAML" });
    expect(region).toHaveTextContent("version: 1");
    expect(region).toHaveTextContent('project: "analytics"');
    expect(region).toHaveTextContent('name: "nightly"');
    expect(screen.getByText("YAML is valid")).toBeInTheDocument();

    // fireEvent, not userEvent: user-event's setup installs its own
    // navigator.clipboard stub over the one above.
    fireEvent.click(screen.getByRole("button", { name: "Copy" }));
    expect(writeText).toHaveBeenCalledTimes(1);
    // The clipboard receives exactly the YAML displayed on screen.
    expect(writeText.mock.calls[0][0]).toBe(region.querySelector("pre")?.textContent);
    expect(await screen.findByRole("button", { name: "Copied" })).toBeInTheDocument();

    expectNoServerJobActions();
  });

  it("deep-links to /jobs/new with the Orchestration → Jobs → New job breadcrumb", async () => {
    stubFetch({ "/api/jobs/templates": TEMPLATES, "/api/jobs/validate": VALIDATE_OK });
    const router = renderApp("/jobs/new");

    expect(await screen.findByRole("heading", { level: 1, name: "New job" })).toBeInTheDocument();
    const breadcrumb = screen.getByLabelText("Breadcrumb");
    expect(within(breadcrumb).getByText("Orchestration")).toBeInTheDocument();
    expect(within(breadcrumb).getByText("Jobs")).toBeInTheDocument();
    expect(within(breadcrumb).getByText("New job")).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/jobs/new");
    // Static /jobs/new outranks /jobs/:jobName: the picker renders, not detail.
    expect(screen.getByRole("radio", { name: "nightly" })).toBeInTheDocument();
    expectNoServerJobActions();
  });

  it("keeps /jobs/<existing job> opening the job detail screen", async () => {
    stubFetch({
      "/api/jobs": { jobs: [NIGHTLY_JOB] },
      "/api/runs?job=nightly": { runs: [] },
      "/api/jobs/templates": TEMPLATES,
    });
    const router = renderApp("/jobs/nightly");

    expect(await screen.findByRole("heading", { level: 1, name: "nightly" })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/jobs/nightly");
    expect(screen.queryByRole("radio")).toBeNull();
  });

  it("routes from the Jobs list New job action to /jobs/new", async () => {
    stubFetch({
      "/api/jobs": { jobs: [NIGHTLY_JOB] },
      "/api/runs": { runs: [] },
      "/api/jobs/templates": TEMPLATES,
      "/api/jobs/validate": VALIDATE_OK,
    });
    const router = renderApp("/jobs");
    const user = userEvent.setup();

    await user.click(await screen.findByRole("link", { name: "New job" }));

    expect(router.state.location.pathname).toBe("/jobs/new");
    expect(await screen.findByRole("heading", { level: 1, name: "New job" })).toBeInTheDocument();
  });

  it("fetches templates for the preset picker, which offers every preset", async () => {
    const fetchMock = stubFetch({ "/api/jobs/templates": TEMPLATES });
    renderApp("/jobs/new");

    expect(await screen.findByRole("radio", { name: "nightly" })).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: "manual" })).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: "apply" })).toBeInTheDocument();
    expect(fetchMock.mock.calls.map(([url]) => String(url))).toContain("/api/jobs/templates");
  });

  it("debounces validation to one call per settle, not one per keystroke", async () => {
    vi.useFakeTimers();
    const fetchMock = stubFetch({
      "/api/jobs/templates": TEMPLATES,
      "/api/jobs/validate": VALIDATE_OK,
    });
    const router = renderApp("/jobs/new");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });

    // Nothing validates until the user edits.
    expect(validateCalls(fetchMock)).toHaveLength(0);

    const nameInput = screen.getByLabelText("Name");
    fireEvent.change(nameInput, { target: { value: "nightl" } });
    fireEvent.change(nameInput, { target: { value: "nightly" } });
    fireEvent.change(nameInput, { target: { value: "nightly_2" } });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(300);
    });
    expect(validateCalls(fetchMock)).toHaveLength(1);

    fireEvent.change(nameInput, { target: { value: "nightly_22" } });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(300);
    });
    expect(validateCalls(fetchMock)).toHaveLength(2);
    expect(router.state.location.pathname).toBe("/jobs/new");
  });
});
