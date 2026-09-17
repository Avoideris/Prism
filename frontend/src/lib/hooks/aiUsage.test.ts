import { describe, expect, it } from "vitest";
import { toIsoFromLocalInput } from "./audit";
import {
  activeUsageFilterCount,
  buildUsageQuery,
  formatTokens,
  isGap,
  modelLabel,
  type ChatUsageItem,
} from "./aiUsage";

/**
 * 用量计量的数据层（§1.12f）。
 *
 * 这里测的都是**纯函数** —— 它们最容易出的错（NULL 被显示成 0、空值被当成筛选条件、
 * 时间丢了时区）全是"请求发出去了 / 页面渲染出来了、但数字不对"那种看不见的错。
 */

function item(over: Partial<ChatUsageItem> = {}): ChatUsageItem {
  return {
    id: 1,
    created_at: "2026-09-17T10:00:00Z",
    session_id: 1,
    provider: "openai",
    model: "gpt-x",
    prompt_tokens: 1,
    completion_tokens: 2,
    total_tokens: 3,
    usage_note: null,
    duration_ms: 100,
    ...over,
  };
}

describe("formatTokens —— NULL 与 0 是两件事", () => {
  it("NULL 显示「—」而不是 0", () => {
    // 这条是整页最要紧的判据：`total_tokens` 为 NULL 可能是"没连上模型"，
    // 也可能是"连上了但上游没回 usage"（计量有洞）。显示成 0 会让两者与
    // "真的用了 0 个"变成同一个数 —— 而这一列唯一的用途就是对账。
    expect(formatTokens(null)).toBe("—");
  });

  it("0 就是 0（不能被当成缺失）", () => {
    expect(formatTokens(0)).toBe("0");
  });

  it("有值时按千分位显示", () => {
    expect(formatTokens(12345)).toBe("12,345");
  });
});

describe("isGap / modelLabel", () => {
  it("usage_note 非空才算洞", () => {
    expect(isGap(item({ usage_note: "上游未返回 usage" }))).toBe(true);
    expect(isGap(item({ usage_note: "" }))).toBe(false);
    expect(isGap(item({ usage_note: null }))).toBe(false);
    // **没连上模型不是洞**：那是正常情况（正文是降级文案）。
    expect(isGap(item({ model: null, provider: null, total_tokens: null }))).toBe(false);
  });

  it("model 为 null 照实说「未连模型」，不回落成配置名", () => {
    expect(modelLabel(item({ model: null, provider: null }))).toBe("未连模型");
    expect(modelLabel(item({ model: "gpt-x", provider: "openai" }))).toBe("gpt-x（openai）");
    expect(modelLabel(item({ model: "gpt-x", provider: null }))).toBe("gpt-x");
  });
});

describe("过滤条件计数", () => {
  it("空串/空白不算一个条件", () => {
    expect(activeUsageFilterCount({})).toBe(0);
    expect(activeUsageFilterCount({ provider: "" })).toBe(0);
    expect(activeUsageFilterCount({ provider: "   " })).toBe(0);
    expect(activeUsageFilterCount({ provider: "openai" })).toBe(1);
  });

  it("`gaps: false` 也算一个条件（它是「只看无缺口」，不是「不筛」）", () => {
    // 判据是 `undefined`/`null` 才算没传 —— 与 `""` 的处置不同。
    expect(activeUsageFilterCount({ gaps: false })).toBe(1);
    expect(activeUsageFilterCount({ gaps: true })).toBe(1);
    expect(activeUsageFilterCount({ gaps: undefined })).toBe(0);
  });
});

describe("buildUsageQuery", () => {
  it("空值不出现在查询串里（否则后端会把空串当成筛选）", () => {
    expect(buildUsageQuery({ provider: "", model: undefined })).toBe("");
  });

  it("分页参数放最后，且不被 filters 里的同名键劫持", () => {
    const q = buildUsageQuery({ provider: "openai" }, 2, 50);
    expect(q).toContain("provider=openai");
    expect(q).toContain("page=2");
    expect(q).toContain("page_size=50");
    expect(q.indexOf("page=2")).toBeGreaterThan(q.indexOf("provider=openai"));
  });

  it("不传分页时只有筛选条件（汇总端点用）", () => {
    const q = buildUsageQuery({ gaps: true });
    expect(q).toContain("gaps=true");
    expect(q).not.toContain("page=");
  });
});

describe("toIsoFromLocalInput（复用审计页那份，不另写）", () => {
  it("本地时间转成带时区的 ISO —— 不转就是 8 小时时差", () => {
    const iso = toIsoFromLocalInput("2026-09-17T10:00");
    expect(iso).toBeDefined();
    expect(iso).toMatch(/Z$/); // 带时区标记，后端才不会按本地时间当 UTC
  });

  it("空值/半截值返回 undefined（让这个条件整个不出现）", () => {
    expect(toIsoFromLocalInput("")).toBeUndefined();
    expect(toIsoFromLocalInput("   ")).toBeUndefined();
    expect(toIsoFromLocalInput("not-a-date")).toBeUndefined();
  });
});
