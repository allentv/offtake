import { render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { stubFetch } from "../../test/helpers";
import FreshnessScreen, { type FreshnessEntry } from "./FreshnessScreen";

const PRODUCED_AT = "2026-12-29T03:05:00+00:00";
const NOW = new Date("2026-12-29T12:00:00Z");

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

const HOURLY_THRESHOLDS: NonNullable<FreshnessEntry["criteria"]> = {
  warn_after: { count: 12, period: "hour" },
  error_after: { count: 48, period: "hour" },
};

const ALL_PASS: FreshnessEntry[] = [
  {
    name: "raw.orders",
    status: "Pass",
    max_loaded_at: "2026-12-29T03:00:00+00:00",
    age: 300,
    criteria: HOURLY_THRESHOLDS,
  },
  {
    name: "raw.customers",
    status: "Pass",
    max_loaded_at: "2026-12-29T02:55:00+00:00",
    age: 600,
    criteria: HOURLY_THRESHOLDS,
  },
];

function stubFreshness(results: FreshnessEntry[] | null, producedAt: string | null) {
  stubFetch({ "/api/freshness": { produced_at: producedAt, results } });
}

function rowFor(name: string): HTMLElement {
  return screen.getByText(name).closest("tr") as HTMLElement;
}

describe("FreshnessScreen", () => {
  it("shows Pass chips with the recorded ages and a UTC max_loaded_at", async () => {
    vi.setSystemTime(NOW);
    stubFreshness(ALL_PASS, PRODUCED_AT);
    render(<FreshnessScreen />);

    const chips = await screen.findAllByText("Pass", { selector: "span[data-status]" });
    expect(chips).toHaveLength(2);

    const ordersRow = chips[0].closest("tr") as HTMLElement;
    const customersRow = chips[1].closest("tr") as HTMLElement;
    // Recorded ages (300s / 600s) win over the age computed from
    // max_loaded_at against the fixed system time (9h / 9h+).
    expect(within(ordersRow).getByText("5m")).toBeInTheDocument();
    expect(within(ordersRow).queryByText("9h")).not.toBeInTheDocument();
    expect(within(customersRow).getByText("10m")).toBeInTheDocument();
    expect(within(ordersRow).getByText("2026-12-29 03:00 UTC")).toBeInTheDocument();
  });

  it("distinguishes Warn and Error rows with their threshold values visible", async () => {
    const results: FreshnessEntry[] = [
      {
        name: "raw.orders",
        status: "Warn",
        max_loaded_at: "2026-12-28T12:00:00+00:00",
        age: 14 * 3600,
        criteria: HOURLY_THRESHOLDS,
      },
      {
        name: "raw.clicks",
        status: "Error",
        max_loaded_at: "2026-12-27T04:00:00+00:00",
        age: 56 * 3600,
        criteria: HOURLY_THRESHOLDS,
      },
    ];
    stubFreshness(results, PRODUCED_AT);
    render(<FreshnessScreen />);

    const warnRow = (
      await screen.findByText("Warn", { selector: "span[data-status]" })
    ).closest("tr") as HTMLElement;
    const errorRow = (
      await screen.findByText("Error", { selector: "span[data-status]" })
    ).closest("tr") as HTMLElement;

    expect(within(warnRow).getByText("12h")).toBeInTheDocument();
    expect(within(warnRow).getByText("48h")).toBeInTheDocument();
    expect(within(warnRow).getByText("14h")).toBeInTheDocument();
    expect(within(errorRow).getByText("12h")).toBeInTheDocument();
    expect(within(errorRow).getByText("48h")).toBeInTheDocument();
    expect(within(errorRow).getByText("2d")).toBeInTheDocument();
  });

  it("labels dbt-oss entries from unique_id when name is absent", async () => {
    stubFetch({
      "/api/freshness": {
        produced_at: "2026-12-29T05:14:22+00:00",
        results: [
          {
            unique_id: "source.offtake_sample.upstream_events",
            status: "Pass",
            max_loaded_at: "2026-12-29T05:04:22+00:00",
            age: 600,
          },
        ],
      },
    });
    render(<FreshnessScreen />);
    expect(await screen.findByText("upstream_events")).toBeInTheDocument();
  });

  it("renders the snapshot timestamp above the table under an h1", async () => {
    stubFreshness(ALL_PASS, PRODUCED_AT);
    render(<FreshnessScreen />);

    const stamp = await screen.findByText("Snapshot produced at 2026-12-29 03:05 UTC");
    const table = screen.getByRole("table");
    expect(stamp.compareDocumentPosition(table) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(
      screen.getByRole("heading", { level: 1, name: "Source freshness" }),
    ).toBeInTheDocument();
  });

  it("explains how results are produced when none exist yet", async () => {
    stubFreshness(null, null);
    render(<FreshnessScreen />);

    expect(await screen.findByText("No freshness results yet")).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    const hint = screen.getByText(/freshness: true/);
    expect(hint).toHaveTextContent("dbt source freshness");
    expect(hint).toHaveTextContent("artifacts");
  });

  it("renders Pass, Warn and Error chips with distinct styling", async () => {
    const results: FreshnessEntry[] = [
      { name: "raw.a", status: "Pass", max_loaded_at: "2026-12-29T03:00:00+00:00", age: 60 },
      { name: "raw.b", status: "Warn", max_loaded_at: "2026-12-29T03:00:00+00:00", age: 60 },
      { name: "raw.c", status: "Error", max_loaded_at: "2026-12-29T03:00:00+00:00", age: 60 },
    ];
    stubFreshness(results, PRODUCED_AT);
    const { container } = render(<FreshnessScreen />);
    await screen.findByRole("table");

    const chips = Array.from(container.querySelectorAll("span[data-status]"));
    expect(chips.map((chip) => chip.textContent)).toEqual(["Pass", "Warn", "Error"]);
    const classes = chips.map((chip) => chip.getAttribute("class") ?? "");
    expect(new Set(classes).size).toBe(3);
    expect(classes[0]).toContain("green");
    expect(classes[1]).toContain("amber");
    expect(classes[2]).toContain("red");
  });

  it("computes the age from max_loaded_at when the payload records none", async () => {
    vi.setSystemTime(NOW);
    const ago = (seconds: number) => new Date(NOW.getTime() - seconds * 1000).toISOString();
    const results: FreshnessEntry[] = [
      { name: "raw.seconds", status: "Pass", max_loaded_at: ago(45) },
      { name: "raw.minutes", status: "Pass", max_loaded_at: ago(14 * 60) },
      { name: "raw.hours", status: "Pass", max_loaded_at: ago(3 * 3600) },
      { name: "raw.days", status: "Pass", max_loaded_at: ago(2 * 86400) },
    ];
    stubFreshness(results, PRODUCED_AT);
    render(<FreshnessScreen />);
    await screen.findByText("raw.seconds");

    expect(within(rowFor("raw.seconds")).getByText("45s")).toBeInTheDocument();
    expect(within(rowFor("raw.minutes")).getByText("14m")).toBeInTheDocument();
    expect(within(rowFor("raw.hours")).getByText("3h")).toBeInTheDocument();
    expect(within(rowFor("raw.days")).getByText("2d")).toBeInTheDocument();
  });

  it("formats thresholds by period and shows an em dash when missing", async () => {
    const results: FreshnessEntry[] = [
      {
        name: "raw.events",
        status: "Pass",
        max_loaded_at: "2026-12-29T03:00:00+00:00",
        age: 45 * 60,
        criteria: {
          warn_after: { count: 30, period: "minute" },
          error_after: { count: 2, period: "day" },
        },
      },
      { name: "raw.stage", status: "Pass", max_loaded_at: "2026-12-29T03:00:00+00:00", age: 5 * 60 },
    ];
    stubFreshness(results, PRODUCED_AT);
    render(<FreshnessScreen />);
    await screen.findByText("raw.events");

    const configured = rowFor("raw.events");
    expect(within(configured).getByText("30m")).toBeInTheDocument();
    expect(within(configured).getByText("2d")).toBeInTheDocument();

    const bare = rowFor("raw.stage");
    expect(within(bare).getAllByText("—")).toHaveLength(2);
  });
});
