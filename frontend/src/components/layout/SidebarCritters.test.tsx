import { renderToStaticMarkup } from "react-dom/server";
import { createElement } from "react";
import { describe, expect, it } from "vitest";
import { SidebarCritters } from "./SidebarCritters";

describe("SidebarCritters", () => {
  it("渲染两只带可访问性标注的小动物", () => {
    const html = renderToStaticMarkup(createElement(SidebarCritters));
    expect(html).toContain('role="img"');
    expect(html).toContain('aria-label="侧边栏小动物');
    expect(html).toContain('class="sc-figure sc-figure--blue"');
    expect(html).toContain('class="sc-figure sc-figure--orange"');
  });

  it("恰好两只、四只眼睛、四个瞳孔，且不使用 emoji", () => {
    const html = renderToStaticMarkup(createElement(SidebarCritters));
    expect((html.match(/class="sc-figure /g) ?? []).length).toBe(2);
    expect((html.match(/class="sc-eye /g) ?? []).length).toBe(4);
    expect((html.match(/class="sc-pupil"/g) ?? []).length).toBe(4);
    expect(html).not.toMatch(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}]/u);
  });
});
