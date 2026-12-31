import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { RUN_STATUSES, StatusChip, statusForState } from "./StatusChip";

describe("status vocabulary", () => {
  it("defines the dbt Cloud statuses plus Pending approval", () => {
    expect([...RUN_STATUSES]).toEqual([
      "Queued",
      "Starting",
      "Running",
      "Success",
      "Error",
      "Cancelled",
      "Pending approval",
    ]);
  });

  it.each([
    ["queued", "Queued"],
    ["running", "Running"],
    ["success", "Success"],
    ["failed", "Error"],
  ] as const)("maps the orchestrator state %s to %s", (state, expected) => {
    expect(statusForState(state)).toBe(expected);
  });

  it("reads an unreported state as Error, never a silent success", () => {
    expect(statusForState("something-new")).toBe("Error");
    expect(statusForState(null)).toBe("Error");
    expect(statusForState(undefined)).toBe("Error");
  });
});

describe("StatusChip", () => {
  it("renders the mapped label for a failed run", () => {
    render(<StatusChip state="failed" />);
    expect(screen.getByText("Error")).toHaveAttribute("data-status", "Error");
  });

  it("renders success and failure with distinct styling", () => {
    const { container } = render(
      <>
        <StatusChip state="success" />
        <StatusChip state="failed" />
      </>,
    );
    const [success, failure] = Array.from(container.querySelectorAll("span"));
    expect(success.textContent).toBe("Success");
    expect(failure.textContent).toBe("Error");
    expect(success.className).not.toBe(failure.className);
  });

  it("renders the API's Pending approval label over a running state", () => {
    render(<StatusChip state="running" status="Pending approval" />);
    expect(screen.getByText("Pending approval")).toHaveAttribute(
      "data-status",
      "Pending approval",
    );
  });

  it("renders the Cancelled overlay over the run's own failed state", () => {
    // Rejected apply: the server overlays Cancelled while state stays failed.
    render(<StatusChip state="failed" status="Cancelled" />);
    expect(screen.getByText("Cancelled")).toHaveAttribute("data-status", "Cancelled");
    expect(screen.queryByText("Error")).toBeNull();
  });

  it("falls back to the state mapping for an unknown API label", () => {
    render(<StatusChip state="failed" status="something-new" />);
    expect(screen.getByText("Error")).toHaveAttribute("data-status", "Error");
  });
});
