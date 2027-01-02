import { render, screen, within } from "@testing-library/react";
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

function stubChannels(payload: { slack: boolean; email: boolean }) {
  stubFetch({ "/api/alerts/channels": payload });
}

function rowFor(channel: string): HTMLElement {
  return screen.getByText(channel).closest("li") as HTMLElement;
}

describe("NotificationsScreen", () => {
  it("reports each channel configured with no unconfigured banner", async () => {
    stubChannels({ slack: true, email: true });
    renderAt("/settings/notifications");

    expect(await screen.findByText("Slack webhook")).toBeInTheDocument();
    expect(within(rowFor("Slack webhook")).getByText("Configured")).toBeInTheDocument();
    expect(within(rowFor("SMTP email")).getByText("Configured")).toBeInTheDocument();
    expect(screen.queryByText(/failed runs will be silent/)).not.toBeInTheDocument();
    // Presence booleans only: no webhook URL, host, or address may render.
    expect(screen.queryByText(/https?:\/\//)).not.toBeInTheDocument();
  });

  it("flags an unconfigured setup and disables the test send", async () => {
    stubChannels({ slack: false, email: false });
    renderAt("/settings/notifications");

    expect(
      await screen.findByText(/failed runs will be silent until a channel is configured/),
    ).toBeInTheDocument();
    // The banner also states the control-plane silence (run-alerting delta).
    expect(screen.getByText(/Control-plane health alerts will be silent too/)).toBeInTheDocument();
    expect(within(rowFor("Slack webhook")).getByText("Not configured")).toBeInTheDocument();
    expect(within(rowFor("SMTP email")).getByText("Not configured")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Send test notification" })).toBeDisabled();
  });

  it("states what fires: final-attempt failures, freshness, and control-plane alerts", async () => {
    stubChannels({ slack: true, email: false });
    renderAt("/settings/notifications");

    await screen.findByText("What fires");
    expect(screen.getByText(/final attempt/)).toBeInTheDocument();
    expect(screen.getByText(/warn level/)).toBeInTheDocument();
    expect(screen.getByText(/error level/)).toBeInTheDocument();
    // The run-alerting delta's "Control-plane alerts stated" scenario.
    expect(
      screen.getByText(/Control-plane health alerts[\s\S]*notify through these channels/),
    ).toBeInTheDocument();
    // Presence booleans only: no secret can render anywhere on the screen.
    expect(screen.queryByText(/https?:\/\//)).not.toBeInTheDocument();
    expect(screen.queryByText(/hooks\.slack/)).not.toBeInTheDocument();
  });

  it("sends a test and reports the delivered channel", async () => {
    stubFetch({
      "/api/alerts/channels": { slack: true, email: false },
      "/api/alerts/test": { sent: { slack: true }, failed: {} },
    });
    renderAt("/settings/notifications");
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Send test notification" }));

    const outcome = (await screen.findByText("delivered")).closest("li") as HTMLElement;
    expect(within(outcome).getByText("Slack webhook:")).toBeInTheDocument();
  });

  it("reports a rejecting channel's failure while the other channel delivered", async () => {
    stubFetch({
      "/api/alerts/channels": { slack: true, email: true },
      "/api/alerts/test": { sent: { email: true }, failed: { slack: "connection refused" } },
    });
    renderAt("/settings/notifications");
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Send test notification" }));

    expect(await screen.findByText("delivered")).toBeInTheDocument();
    expect(screen.getByText("failed — connection refused")).toBeInTheDocument();
  });
});