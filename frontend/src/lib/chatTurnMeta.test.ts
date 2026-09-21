import { describe, expect, it } from "vitest";
import { collectTurnRefs, normalizeUiContextMode } from "./chatTurnMeta";

describe("normalizeUiContextMode", () => {
  it("只保留 pick，其余（含历史 auto）都当 none", () => {
    expect(normalizeUiContextMode("pick")).toBe("pick");
    expect(normalizeUiContextMode("none")).toBe("none");
    expect(normalizeUiContextMode("auto")).toBe("none");
    expect(normalizeUiContextMode(undefined)).toBe("none");
    expect(normalizeUiContextMode("bogus")).toBe("none");
  });
});

describe("collectTurnRefs", () => {
  const skills = [{ name: "用例导出", description: "把回复导出为表格" }];
  const kbs = [{ id: 3, name: "接口规范", description: "REST 约定", doc_count: 12 }];

  it("用目录解析名称；目录没有就回退原文 / #id", () => {
    const refs = collectTurnRefs(["用例导出", "失踪技能"], [3, 99], skills, kbs);
    expect(refs.skills).toEqual([
      { key: "用例导出", name: "用例导出", description: "把回复导出为表格" },
      { key: "失踪技能", name: "失踪技能", description: null },
    ]);
    expect(refs.kbs).toEqual([
      { id: 3, name: "接口规范", description: "REST 约定", doc_count: 12 },
      { id: 99, name: "知识库 #99", description: null, doc_count: null },
    ]);
  });

  it("空引用得到空列表", () => {
    expect(collectTurnRefs(undefined, undefined, skills, kbs)).toEqual({ skills: [], kbs: [] });
    expect(collectTurnRefs([], [], skills, kbs)).toEqual({ skills: [], kbs: [] });
  });
});
