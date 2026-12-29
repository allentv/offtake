import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { RouterProvider, createMemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { stubFetch } from "../../test/helpers";
import { RunNowButton } from "./RunNowButton";

afterEach(() => {
  vi.unstubAllGlobals();
});

function renderButton() {
  const router = createMemoryRouter(
    [
      { path: "/", element: <RunNowButton jobName="nightly" /> },
      { path: "/runs/:runId", element: <p>Viewing run</p> },
    ],
    { initialEntries: ["/"] },
  );
  render(<RouterProvider router={router} />);
  return router;
}

describe("RunNowButton", () => {
  it("opens the confirm on Cancel focus; Escape and Cancel restore focus to Run now", async () => {
    const user = userEvent.setup();
    const fetchMock = stubFetch({});
    renderButton();

    await user.click(screen.getByRole("button", { name: "Run now" }));
    expect(screen.getByText("Run nightly now?")).toBeInTheDocument();
    // Focus lands on Cancel — never on Confirm.
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Cancel" }));
    expect(document.activeElement).not.toBe(screen.getByRole("button", { name: "Confirm" }));

    await user.keyboard("{Escape}");
    expect(screen.queryByText("Run nightly now?")).not.toBeInTheDocument();
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Run now" }));

    await user.click(screen.getByRole("button", { name: "Run now" }));
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByText("Run nightly now?")).not.toBeInTheDocument();
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Run now" }));
    // Confirming and cancelling send nothing.
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("disables Confirm while triggering and ignores repeat clicks", async () => {
    const user = userEvent.setup();
    // This POST never settles in-test: the control stays in its in-flight
    // state while a repeat click is attempted.
    const pendingPost = new Promise<Response>(() => {});
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      if (String(input).endsWith("/run")) return pendingPost;
      return { ok: true, status: 200, json: async () => ({}) } as Response;
    });
    vi.stubGlobal("fetch", fetchMock);
    renderButton();

    await user.click(screen.getByRole("button", { name: "Run now" }));
    await user.click(screen.getByRole("button", { name: "Confirm" }));

    const busy = screen.getByRole("button", { name: "Triggering…" });
    expect(busy).toBeDisabled();
    fireEvent.click(busy); // repeat click while in flight → no second request
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("keeps the trigger in place and titles a failed POST contextually", async () => {
    const user = userEvent.setup();
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        ({
          ok: false,
          status: 500,
          json: async () => ({
            error: { code: "trigger_failed", message: "airflow rejected the trigger" },
          }),
        }) as Response,
      ),
    );
    renderButton();

    await user.click(screen.getByRole("button", { name: "Run now" }));
    await user.click(screen.getByRole("button", { name: "Confirm" }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Couldn’t trigger run: airflow rejected the trigger");
    // The trigger stays in its row — the error never replaces it.
    expect(screen.getByRole("button", { name: "Run now" })).toBeInTheDocument();
    expect(screen.queryByText("Run nightly now?")).not.toBeInTheDocument();
  });
});
