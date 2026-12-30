import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { RouterProvider, createMemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { routes } from "../../../app/router";
import { stubFetch } from "../../../test/helpers";

afterEach(() => {
  vi.unstubAllGlobals();
});

function renderAt(path: string) {
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  return render(<RouterProvider router={router} />);
}

const PROD = {
  key: "prod",
  has_manifest: true,
  has_catalog: false,
  last_written: "2026-12-01T12:00:00+00:00",
};
const DEV = {
  key: "dev-allen",
  has_manifest: true,
  has_catalog: true,
  last_written: "2026-12-02T08:30:00+00:00",
};

function stubScreen(payload: unknown, jobs: unknown[] = []) {
  stubFetch({
    "/api/environments": payload,
    "/api/jobs": { jobs },
  });
}

function seededPayload(overrides: Record<string, unknown> = {}) {
  return {
    environments: [PROD, DEV],
    prod: { seeded: true, last_written: PROD.last_written },
    context: {
      artifacts_root: "volumes/artifacts",
      s3: false,
      dev_environment: null,
      job_retries: 1,
    },
    ...overrides,
  };
}

describe("EnvironmentsScreen", () => {
  it("lists every stored environment with presence and last-write time", async () => {
    stubScreen(seededPayload());
    renderAt("/settings/environments");

    const table = await screen.findByRole("table", { name: "Environments" });
    const prodRow = within(table).getByText("prod").closest("tr") as HTMLElement;
    expect(within(prodRow).getByText("Present")).toBeInTheDocument();
    expect(within(prodRow).getByText("Missing")).toBeInTheDocument();
    expect(within(prodRow).getByText("2026-12-01 12:00 UTC")).toBeInTheDocument();
    const devRow = within(table).getByText("dev-allen").closest("tr") as HTMLElement;
    expect(within(devRow).getAllByText("Present")).toHaveLength(2);
    expect(within(devRow).getByText("2026-12-02 08:30 UTC")).toBeInTheDocument();
  });

  it("reads seeded prod state with the manifest timestamp", async () => {
    stubScreen(seededPayload());
    renderAt("/settings/environments");

    const status = await screen.findByRole("status");
    expect(status).toHaveTextContent(/Prod state seeded/);
    expect(within(status).getByText(/2026-12-01 12:00 UTC/)).toBeInTheDocument();
  });

  it("shows the seed-state command and full-build fallback when prod state is missing", async () => {
    stubScreen(
      seededPayload({
        environments: [DEV],
        prod: { seeded: false, last_written: null },
      }),
    );
    renderAt("/settings/environments");

    const status = await screen.findByRole("status");
    expect(status).toHaveTextContent(
      /No prod manifest — state comparison is degraded until state is seeded or the first apply publishes it/,
    );
    expect(status).toHaveTextContent(/CI falls back to full builds until state exists/);
    expect(
      within(status).getByText(
        "offtake artifacts seed-state --project <dir> --file <manifest.json>",
      ),
    ).toBeInTheDocument();
  });

  it("explains an empty store instead of rendering a bare table", async () => {
    stubScreen(
      seededPayload({
        environments: [],
        prod: { seeded: false, last_written: null },
      }),
    );
    renderAt("/settings/environments");

    expect(await screen.findByText(/running a build creates environments/i)).toBeInTheDocument();
    expect(screen.queryByRole("table", { name: "Environments" })).not.toBeInTheDocument();
  });

  it("shows an error notice with a working retry when the store is unreadable", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      if (String(input) === "/api/environments") {
        return {
          ok: false,
          status: 500,
          json: async () => ({
            error: { code: "internal_error", message: "cannot read /store: permission denied" },
          }),
        } as Response;
      }
      return { ok: true, status: 200, json: async () => ({ jobs: [] }) } as Response;
    });
    vi.stubGlobal("fetch", fetchMock);
    renderAt("/settings/environments");

    expect(await screen.findByText(/permission denied/)).toBeInTheDocument();
    const before = fetchMock.mock.calls.length;
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(fetchMock.mock.calls.length).toBeGreaterThan(before));
  });

  it("shows the artifacts root and the dev identity it resolves to", async () => {
    stubScreen(
      seededPayload({
        context: {
          artifacts_root: "volumes/artifacts",
          s3: false,
          dev_environment: "dev-allen",
          job_retries: 3,
        },
      }),
    );
    renderAt("/settings/environments");

    const context = await screen.findByRole("region", { name: "Deployment context" });
    expect(within(context).getByText("volumes/artifacts")).toBeInTheDocument();
    expect(within(context).getByText("dev-allen")).toBeInTheDocument();
    expect(within(context).getByText("Retries per DAG task")).toBeInTheDocument();
    expect(within(context).getByText("3")).toBeInTheDocument();
  });

  it("marks the apply job as the prod writer and lists each job's target", async () => {
    stubScreen(seededPayload(), [
      { name: "nightly", target: "dev", apply: false, freshness: true, defer: false },
      { name: "ship", target: "prod", apply: true, freshness: false, defer: true },
    ]);
    renderAt("/settings/environments");

    const table = await screen.findByRole("table", { name: "Jobs by environment" });
    const shipRow = within(table).getByText("ship").closest("tr") as HTMLElement;
    expect(within(shipRow).getByText("Prod writer")).toBeInTheDocument();
    expect(within(shipRow).getByText("prod")).toBeInTheDocument();
    const nightlyRow = within(table).getByText("nightly").closest("tr") as HTMLElement;
    expect(within(nightlyRow).getByText("dev")).toBeInTheDocument();
    expect(within(nightlyRow).queryByText("Prod writer")).not.toBeInTheDocument();
    expect(within(nightlyRow).getByText("Yes")).toBeInTheDocument(); // freshness flag
  });
});
