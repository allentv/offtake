import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { FilterBar, type FilterOption } from "./FilterBar";

const OPTIONS: FilterOption[] = [
  { value: "Success", label: "Success" },
  { value: "Error", label: "Error" },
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

  it("marks active chips and keeps the result count visible", () => {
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

    expect(screen.getByRole("button", { name: "Error" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: "Success" })).toHaveAttribute(
      "aria-pressed",
      "false",
    );
    expect(screen.getByTestId("filter-count")).toHaveTextContent("1 of 3 runs");
  });
});
