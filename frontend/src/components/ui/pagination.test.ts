import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { Pagination } from "./index";

/**
 * 分页条（§1.12d）。
 *
 * 用 `renderToStaticMarkup` 而不是渲染库：本仓没装 testing-library / jsdom，
 * 而这里要断的东西（「共 N 条」、「第 x / y 页」、上一页/下一页的 disabled）
 * 在静态标记里就全有了，不需要 DOM。
 *
 * ## 这一组真正在防的是什么
 *
 * 分页之前，执行记录与报告列表各取最近 50 条、**界面上一个字都不提**，
 * 用户看到 50 行就认为库里有 50 条。所以「共 N 条」这句话本身就是修复的一部分 ——
 * 它一旦被删掉、或者被改成显示 `items.length`，这次修复就白做了。
 */
const html = (props: Partial<Parameters<typeof Pagination>[0]> = {}) =>
  renderToStaticMarkup(
    createElement(Pagination, {
      page: 1,
      pageSize: 20,
      total: 0,
      pages: 0,
      onPageChange: () => {},
      ...props,
    })
  );

describe("Pagination", () => {
  it("写出全量条数与页码 —— 这是用户有没有看到全部的唯一依据", () => {
    const out = html({ page: 2, pageSize: 10, total: 25, pages: 3 });
    expect(out).toContain("共 25 条");
    expect(out).toContain("第 2 / 3 页");
  });

  it("total 为 0 时只写「共 0 条」，不渲染页码", () => {
    // 后端对空结果给 `pages: 0`（「共 0 条、第 0 页」），刻意区别于「共 0 条、第 1 页」。
    // 前端写「第 1 / 0 页」或 `Math.max(pages, 1)` 都会把后端分开的两件事又抹平。
    const out = html({ page: 1, total: 0, pages: 0 });
    expect(out).toContain("共 0 条");
    // 判据必须是**结构**而不是 `not.toContain("页")` —— 后者会被按钮文案里的
    // 「上一页 / 下一页」骗过（它们永远含「页」），于是这条断言恒真、什么都没测。
    expect(out).not.toMatch(/第\s*\d+\s*\/\s*\d+\s*页/);
  });

  it("第 1 页时上一页不可点，末页时下一页不可点", () => {
    const first = html({ page: 1, total: 100, pages: 5 });
    expect(first).toMatch(/上一页/);
    // disabled 是布尔属性，静态标记里渲染成 disabled=""
    expect(first).toMatch(/<button[^>]*disabled=""[^>]*>上一页/);

    const last = html({ page: 5, total: 100, pages: 5 });
    expect(last).toMatch(/<button[^>]*disabled=""[^>]*>下一页/);
  });

  it("中间页两个方向都可点", () => {
    const out = html({ page: 3, total: 100, pages: 5 });
    expect(out).not.toContain('disabled=""');
  });

  it("只有一页时下一页也是禁用的（pages 为 1 不等于还能翻）", () => {
    const out = html({ page: 1, total: 7, pages: 1 });
    expect(out).toContain("第 1 / 1 页");
    expect(out).toMatch(/<button[^>]*disabled=""[^>]*>下一页/);
  });

  it("不传 onPageSizeChange 就不显示每页条数选择器", () => {
    // 报告页「生成报告」弹窗里的记录下拉就是这种用法：下拉里选「每页多少条」没有意义。
    expect(html({ total: 5, pages: 1 })).not.toContain("每页");
    expect(html({ total: 5, pages: 1, onPageSizeChange: () => {} })).toContain("每页");
  });

  it("每页条数的候选档位不超出后端上限", () => {
    // 给出后端给不了的档位（如 500）时，后端会静默截断到 200，
    // 而「共 3 页」的算法是按 500 算的 —— 页码与内容对不上。
    // 后端那边的交叉校验在 tests/test_pagination.py（它解析本文件所在的 ui/index.tsx）。
    const out = html({ total: 5, pages: 1, onPageSizeChange: () => {} });
    expect(out).not.toContain('value="500"');
    expect(out).toContain('value="200"');
  });
});
