import { describe, expect, it } from "vitest";
import App from "./App";

// Placeholder wiring test for task 1.1; replaced by component tests in 3.1.
describe("App", () => {
  it("provides a renderable root component", () => {
    expect(typeof App).toBe("function");
  });
});
