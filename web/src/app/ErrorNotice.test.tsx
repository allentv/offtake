import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ErrorNotice } from "./ErrorNotice";

describe("ErrorNotice", () => {
  it("shows the message under the default load-failure title and retries", async () => {
    const user = userEvent.setup();
    const onRetry = vi.fn();
    render(<ErrorNotice message="request failed with status 500" onRetry={onRetry} />);

    expect(screen.getByRole("alert")).toHaveTextContent(
      "Couldn’t load data: request failed with status 500",
    );
    await user.click(screen.getByRole("button", { name: "Retry" }));
    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  it("accepts a contextual title for action failures", () => {
    render(
      <ErrorNotice
        message="job nightly is not defined"
        onRetry={() => {}}
        title="Couldn’t trigger run:"
      />,
    );

    expect(screen.getByRole("alert")).toHaveTextContent(
      "Couldn’t trigger run: job nightly is not defined",
    );
  });
});
