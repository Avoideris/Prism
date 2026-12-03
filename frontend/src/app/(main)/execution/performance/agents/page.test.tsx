import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const source = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");
const statePill = source.match(/function StatePill\([\s\S]*?\n}\n/)?.[0] ?? "";

describe("performance agent state pill theme colors", () => {
  it("uses semantic theme colors for success, warning, and error states", () => {
    expect(statePill).toContain('ok: "border-success/25 bg-success/10 text-success"');
    expect(statePill).toContain('warn: "border-warning/25 bg-warning/10 text-warning"');
    expect(statePill).toContain('bad: "border-destructive/25 bg-destructive/10 text-destructive"');
  });

  it("keeps muted state neutral and avoids fixed amber/emerald palette classes", () => {
    expect(statePill).toContain('muted: "border-border bg-muted text-muted-foreground"');
    expect(statePill).not.toMatch(/(?:amber|emerald)-\d{3}/);
  });
});
