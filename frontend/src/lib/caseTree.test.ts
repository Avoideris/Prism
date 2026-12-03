import { describe, expect, it } from "vitest";
import { folderCounts, folderPath, isDescendant } from "./caseTree";

const folders = [
  { id: 1, project_id: 34, parent_id: null, name: "首页", keywords: [] },
  { id: 2, project_id: 34, parent_id: 1, name: "登录认证", keywords: ["登录"] },
  { id: 3, project_id: 34, parent_id: null, name: "订单", keywords: ["订单"] },
];

describe("用例目录", () => {
  it("父目录包含子目录用例，未分类独立计数", () => {
    const counts = folderCounts(folders, [{ folder_id: 2 }, { folder_id: 2 }, { folder_id: 3 }, { folder_id: null }]);
    expect(counts.get(1)).toBe(2);
    expect(counts.get(2)).toBe(2);
    expect(counts.get(3)).toBe(1);
    expect(counts.get(0)).toBe(1);
  });

  it("搜索结果能显示目录路径，无效归属退回未分类", () => {
    expect(folderPath(2, folders)).toBe("首页 / 登录认证");
    expect(folderPath(null, folders)).toBe("未分类");
    expect(folderPath(99, folders)).toBe("未分类");
  });

  it("移动目录时不把自身或子目录作为可选上级", () => {
    expect(isDescendant(2, 1, folders)).toBe(true);
    expect(isDescendant(1, 1, folders)).toBe(true);
    expect(isDescendant(3, 1, folders)).toBe(false);
  });
});
