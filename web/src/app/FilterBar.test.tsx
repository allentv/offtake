import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { FilterBar, type FilterOption } from "./FilterBar";

const OPTIONS: FilterOption[] = [
  { value: "Success", label: "Success", group: "Status" },
  { value: "Error", label: "Error", group: "Status" },
  { value: "nightly", label: "nightly", group: "Job" },
];

describe("FilterBar", () => {
  it("toggles a chip through its callback", async () => {
    const user = userEvent.setup();
    const onToggle = vi.fn();
    render(
      <FilterBar options={OPTIONS} active={[]} onToggle={onToggle} shown={3} total={3} noun="runs" />,
    );

    const chip = screen.getByRole("button", { name: "Error" });
    expect(chip).toHaveAttribute("aria-pressed", "false");
    await user.click(chip);
    expect(onToggle).toHaveBeenCalledWith("Error");
  });

  it("labels each facet cluster and keeps the result count visible and announced", () => {
    render(
      <FilterBar
        options={OPTIONS}
        active={["Error"]}
        onToggle={() => {}}
        shown={1}
        total={3}
        noun="runs"
      />,
    );

    expect(screen.getByText("Status")).toBeInTheDocument();
    expect(screen.getByText("Job")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Error" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: "Success" })).toHaveAttribute(
      "aria-pressed",
      "false",
    );
    const count = screen.getByTestId("filter-count");
    expect(count).toHaveTextContent("1 of 3 runs");
    expect(count).toHaveAttribute("aria-live", "polite");
    expect(count).toHaveAttribute("aria-atomic", "true");
  });

  it("offers Clear filters only while a chip is active and resets through onClear", async () => {
    const user = userEvent.setup();
    const onClear = vi.fn();
    const { rerender } = render(
      <FilterBar
        options={OPTIONS}
        active={[]}
        onToggle={() => {}}
        onClear={onClear}
        shown={3}
        total={3}
        noun="runs"
      />,
    );
    expect(screen.queryByRole("button", { name: "Clear filters" })).not.toBeInTheDocument();

    rerender(
      <FilterBar
        options={OPTIONS}
        active={["Error", "nightly"]}
        onToggle={() => {}}
        onClear={onClear}
        shown={1}
        total={3}
        noun="runs"
      />,
    );
    await user.click(screen.getByRole("button", { name: "Clear filters" }));
    expect(onClear).toHaveBeenCalledTimes(1);
  });

  it("falls back to toggling every active value off when no onClear is given", async () => {
    const user = userEvent.setup();
    const onToggle = vi.fn();
    render(
      <FilterBar
        options={OPTIONS}
        active={["Error", "nightly"]}
        onToggle={onToggle}
        shown={1}
        total={3}
        noun="runs"
      />,
    );

    await user.click(screen.getByRole("button", { name: "Clear filters" }));
    expect(onToggle).toHaveBeenCalledWith("Error");
    expect(onToggle).toHaveBeenCalledWith("nightly");
    expect(onToggle).toHaveBeenCalledTimes(2);
  });

  it("renders a leading slot for screen-level controls", () => {
    render(
      <FilterBar options={OPTIONS} active={[]} onToggle={() => {}} shown={3} total={3} noun="runs">
        <input aria-label="Search runs" />
      </FilterBar>,
    );
    expect(screen.getByRole("textbox", { name: "Search runs" })).toBeInTheDocument();
  });
});
