import { useState } from "react";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { DataTable, type Column, type SortState } from "./DataTable";

interface Row {
  id: string;
  name: string;
  count: number | null;
  start: string;
}

const ROWS: Row[] = [
  { id: "a", name: "banana", count: 9, start: "2026-12-29T05:00:00Z" },
  { id: "b", name: "Apple", count: 10, start: "2026-12-28T05:00:00Z" },
  { id: "c", name: "cherry", count: 2, start: "2026-12-29T04:00:00Z" },
  { id: "d", name: "elderberry", count: null, start: "2026-12-27T05:00:00Z" },
  { id: "e", name: "apricot", count: 2, start: "2026-12-26T05:00:00Z" },
];

const SORTABLE_COLUMNS: Column<Row>[] = [
  {
    key: "name",
    header: "Name",
    render: (row) => row.name,
    sortable: true,
    sortValue: (row) => row.name,
  },
  {
    key: "count",
    header: "Count",
    render: (row) => (row.count === null ? "—" : row.count),
    sortable: true,
    sortValue: (row) => row.count,
  },
  {
    key: "start",
    header: "Start",
    render: (row) => row.start,
    sortable: true,
    sortValue: (row) => row.start,
  },
];

/** First-cell text of each body row, in rendered order. */
function firstCells(): string[] {
  return within(screen.getByRole("table"))
    .getAllByRole("row")
    .slice(1)
    .map((row) => (row as HTMLTableRowElement).cells[0].textContent ?? "");
}

describe("DataTable sorting", () => {
  it("renders tables without sortable columns unchanged", () => {
    const columns: Column<Row>[] = [{ key: "name", header: "Name", render: (row) => row.name }];
    render(<DataTable columns={columns} rows={ROWS} rowKey={(row) => row.id} caption="Rows" />);

    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: "Name" })).not.toHaveAttribute("aria-sort");
    expect(firstCells()).toEqual(["banana", "Apple", "cherry", "elderberry", "apricot"]);
  });

  it("sorts numerically ascending then descending, keeping ties stable and gaps last", async () => {
    const user = userEvent.setup();
    render(
      <DataTable columns={SORTABLE_COLUMNS} rows={ROWS} rowKey={(row) => row.id} caption="Rows" />,
    );
    expect(screen.getByRole("columnheader", { name: "Count" })).toHaveAttribute(
      "aria-sort",
      "none",
    );

    await user.click(screen.getByRole("button", { name: "Count" }));
    expect(screen.getByRole("columnheader", { name: "Count" })).toHaveAttribute(
      "aria-sort",
      "ascending",
    );
    // 2s before 9 and 10 (numeric, not lexical); equal keys keep input
    // order (cherry before apricot); null sorts last.
    expect(firstCells()).toEqual(["cherry", "apricot", "banana", "Apple", "elderberry"]);

    await user.click(screen.getByRole("button", { name: "Count" }));
    expect(screen.getByRole("columnheader", { name: "Count" })).toHaveAttribute(
      "aria-sort",
      "descending",
    );
    expect(firstCells()).toEqual(["Apple", "banana", "cherry", "apricot", "elderberry"]);
  });

  it("orders ISO timestamps chronologically", async () => {
    const user = userEvent.setup();
    render(
      <DataTable columns={SORTABLE_COLUMNS} rows={ROWS} rowKey={(row) => row.id} caption="Rows" />,
    );

    await user.click(screen.getByRole("button", { name: "Start" }));
    expect(firstCells()).toEqual(["apricot", "elderberry", "Apple", "cherry", "banana"]);
  });

  it("orders plain text case-insensitively", async () => {
    const user = userEvent.setup();
    render(
      <DataTable columns={SORTABLE_COLUMNS} rows={ROWS} rowKey={(row) => row.id} caption="Rows" />,
    );

    await user.click(screen.getByRole("button", { name: "Name" }));
    expect(firstCells()).toEqual(["Apple", "apricot", "banana", "cherry", "elderberry"]);
  });
});

describe("DataTable controlled sort", () => {
  function ControlledTable() {
    const [sort, setSort] = useState<SortState>(null);
    return (
      <DataTable
        columns={SORTABLE_COLUMNS}
        rows={ROWS}
        rowKey={(row) => row.id}
        caption="Rows"
        sort={sort}
        onSortChange={setSort}
      />
    );
  }

  it("drives header state and row order from a parent-owned sort", async () => {
    const user = userEvent.setup();
    render(<ControlledTable />);

    await user.click(screen.getByRole("button", { name: "Count" }));
    expect(screen.getByRole("columnheader", { name: "Count" })).toHaveAttribute(
      "aria-sort",
      "ascending",
    );
    expect(firstCells()).toEqual(["cherry", "apricot", "banana", "Apple", "elderberry"]);

    await user.click(screen.getByRole("button", { name: "Count" }));
    expect(screen.getByRole("columnheader", { name: "Count" })).toHaveAttribute(
      "aria-sort",
      "descending",
    );
  });

  it("emits clicks without keeping hidden state when the parent does not accept them", async () => {
    const user = userEvent.setup();
    render(
      <DataTable
        columns={SORTABLE_COLUMNS}
        rows={ROWS}
        rowKey={(row) => row.id}
        caption="Rows"
        sort={null}
        onSortChange={() => {}}
      />,
    );

    await user.click(screen.getByRole("button", { name: "Count" }));
    expect(screen.getByRole("columnheader", { name: "Count" })).toHaveAttribute(
      "aria-sort",
      "none",
    );
    expect(firstCells()).toEqual(["banana", "Apple", "cherry", "elderberry", "apricot"]);
  });
});
