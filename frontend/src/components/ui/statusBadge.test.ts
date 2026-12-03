import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { StatusBadge } from "./index";

/**
 * StatusBadge 的状态词与色档。
 *
 * 为什么用 `renderToStaticMarkup` 而不是渲染库：本仓没装 testing-library / jsdom，
 * 而这里要断的东西（标签文字、命中的色 class）在静态标记里就全有了，不需要 DOM。
 *
 * 断言的是 `labels` 这张表**对执行记录的六个状态枚举齐不齐**——`labels[status] ?? status`
 * 的兜底会把漏掉的键原样渲染成英文（`error` 就这么在界面上露过），而且同时落到灰色
 * 兜底色上：语言和严重度一起错。
 */
const html = (status: string) => renderToStaticMarkup(createElement(StatusBadge, { status }));

describe("StatusBadge", () => {
  it("执行记录的六个状态枚举都有中文标签，且不残留枚举原值", () => {
    // 后端 execution_records.status: pending / queued / running / passed / failed / error
    // queued 是 §1.3 异步执行持久化引入的：任务已入队、等消费循环认领。漏了它就会把
    // 一条排队中的记录渲染成英文 "queued" + 灰兜底色。
    const expected: Record<string, string> = {
      pending: "待完成",
      queued: "排队中",
      running: "运行中",
      passed: "通过",
      failed: "失败",
      error: "错误",
    };
    for (const [raw, zh] of Object.entries(expected)) {
      const out = html(raw);
      expect(out, `${raw} 没渲染成「${zh}」：${out}`).toContain(zh);
      expect(out, `${raw} 的枚举原值漏进了渲染结果：${out}`).not.toContain(raw);
    }
  });

  it("queued 不落灰兜底，且圆点不脉冲：排队中不许看起来和运行中一样", () => {
    const out = html("queued");
    expect(out).toContain("text-accent");
    expect(out).not.toContain("bg-muted"); // 灰兜底是给未知状态留的
    // 脉冲是"正在动"的语义。排队中一起脉冲的话，"队列卡住了"与"正在跑"就分不出来，
    // 而这正是这一列要能分辨的东西。
    expect(out).not.toContain("animate-pulse");
  });

  it("error 不落灰色兜底：跑挂了的执行不许显示成中性态", () => {
    const out = html("error");
    expect(out).toContain("text-warning");
    expect(out).toContain("bg-warning");
    expect(out).not.toContain("bg-muted"); // 灰兜底是给未知状态留的
    expect(html("failed")).toContain("text-destructive"); // error 与 failed 分色（⚠️ vs ❌）
  });

  it("未收录的状态原样透出并走灰兜底（藏起来的漏译不会有人报障）", () => {
    const out = html("archived");
    expect(out).toContain("archived");
    expect(out).toContain("bg-muted");
    expect(out).toContain("text-muted-foreground");
  });

  // 施压机三态走的是同一张共享表（perf_agents.status），与执行状态同表不同轴。
  // 掉线必须与"未知状态"的灰兜底分开：灰色会把失联机器显示成没事。
  it("施压机三态（online/busy/offline）有中文标签且按严重度分色", () => {
    const zh: Record<string, string> = { online: "在线", busy: "在跑", offline: "掉线" };
    for (const [raw, label] of Object.entries(zh)) {
      const out = html(raw);
      expect(out, `${raw} 没渲染成「${label}」：${out}`).toContain(label);
      expect(out, `${raw} 的枚举原值漏进了渲染结果：${out}`).not.toContain(raw);
    }
    expect(html("online")).toContain("text-success");
    expect(html("busy")).toContain("text-vermilion");
    expect(html("offline")).toContain("text-destructive");
    expect(html("offline"), "掉线落了灰兜底，等于把失联机器显示成没事").not.toContain("bg-muted");
  });
});
