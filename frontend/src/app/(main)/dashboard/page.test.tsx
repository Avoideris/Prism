import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const source = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");

const axes = [...source.matchAll(/<YAxis\b[\s\S]*?\/>/g)].map(([axis]) => axis);
const lines = [...source.matchAll(/<Line\b[\s\S]*?\/>/g)].map(([line]) => line);

describe("数据总览执行趋势图", () => {
  it("执行量与通过率使用独立且标明单位的坐标轴", () => {
    expect(axes).toHaveLength(2);
    expect(axes[0]).toMatch(/yAxisId="execution"/);
    expect(axes[1]).toMatch(/yAxisId="rate"[\s\S]*?orientation="right"[\s\S]*?domain=\{\[0, 100\]\}[\s\S]*?\$\{value\}%/);
    expect(lines[0]).toMatch(/yAxisId="execution"[\s\S]*?dataKey="执行量"/);
    expect(lines[1]).toMatch(/yAxisId="rate"[\s\S]*?dataKey="通过率"/);
  });

  it("通过率使用可读的语义色，并显示两条序列的单位图例", () => {
    expect(lines[0]).toContain("stroke=\"hsl(var(--primary))\"");
    expect(lines[1]).toContain("stroke=\"hsl(var(--success))\"");
    expect(source).toContain('aria-label="执行趋势图例"');
    expect(source).toContain("执行量（次）");
    expect(source).toContain("通过率（%）");
    expect(lines[1]).not.toContain("var(--accent)");
  });
});
