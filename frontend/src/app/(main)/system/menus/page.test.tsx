import { describe, expect, it } from "vitest";
import { readFileSync } from "node:fs";

const source = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");

describe("system menus themed tree", () => {
  it("uses the shared raised-panel hooks on the menu tree", () => {
    expect(source).toContain(
      '<div data-surface="panel" data-lift className="space-y-1 rounded-lg border border-border bg-card">',
    );
  });

  it("keeps the recursive rows, callbacks and bulk selection wiring", () => {
    expect(source).toContain("{tree.map((m, i) => (");
    for (const wiring of ["<MenuRow", "onEdit={openEdit}", "onMove={move}", "onDelete={remove}", "selection={bulk}"]) {
      expect(source).toContain(wiring);
    }
    expect(source).toContain("<BulkToolbar selection={bulk}");
  });
});
