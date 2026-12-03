import { describe, expect, it } from "vitest";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { resolveMenuTree } from "./AppShell";

describe("resolveMenuTree", () => {
  it("uses static navigation only before the remote menu has loaded", () => {
    expect(resolveMenuTree(undefined).length).toBeGreaterThan(0);
  });

  it("preserves an explicitly empty permission-filtered menu", () => {
    expect(resolveMenuTree([])).toEqual([]);
  });
});


describe("Daidai 全局外壳挂钩", () => {
  it("保留 Prism 外壳挂钩与响应式菜单断点", () => {
    const appShell = readFileSync(resolve(__dirname, "./AppShell.tsx"), "utf8");
    const sidebar = readFileSync(resolve(__dirname, "./Sidebar.tsx"), "utf8");
    const topbar = readFileSync(resolve(__dirname, "./Topbar.tsx"), "utf8");
    expect(appShell).toContain('data-ui-frame="app-shell"');
    expect(sidebar).toContain('data-ui-frame="sidebar"');
    expect(topbar).toContain('data-ui-frame="topbar"');
    expect(appShell).toContain("hidden md:flex");
    expect(appShell).toContain("fixed inset-0 z-50 md:hidden");
  });
});
