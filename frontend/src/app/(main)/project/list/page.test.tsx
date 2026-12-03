import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const source = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");
const projectCard = source.match(/<div\s+key=\{p\.id\}[\s\S]*?className="([^"]+)"/)?.[0] ?? "";

describe("项目管理卡片主题表面", () => {
  it("将项目卡片接入全局主题面板与 hover 提升样式", () => {
    expect(projectCard).toContain('data-surface="panel"');
    expect(projectCard).toContain("data-lift");
    expect(projectCard).toContain("bg-card");
  });

  it("保留项目卡片原有布局与交互容器", () => {
    expect(source).toContain("grid-cols-1");
    expect(source).toContain("group-hover:opacity-100");
  });
});
