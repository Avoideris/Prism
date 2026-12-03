/** mdPm：Markdown ⇄ ProseMirror JSON 往返与跨语言口径验证（阶段2）。
 *
 * 两条契约：
 * 1. **往返不丢**：含标题/列表/表格/代码块/引用/任务列表/图片/行内标记的 markdown，
 *    `mdToPm` → `pmToMd` 后语义等价（规范化后字符串相等）。真相源是 PM JSON，
 *    `.md` 只是导入/导出格式——往返丢内容等于用户编辑后导出就残缺。
 * 2. **与后端切片同口径**：`pmToMd` 产出的 markdown 必须能被
 *    `markdownBlocks.parseBlocks`（后端 parse_blocks 的镜像）正确切成同样的块，
 *    否则「屏上是表格、检索切片里是竖线文本」的分歧又会出现。
 */
import { describe, it, expect } from "vitest";

import { mdToPm, pmToMd } from "./mdPm";
import { parseBlocks } from "../markdownBlocks";

/** 往返规范化：mdToPm→pmToMd。 */
function roundTrip(md: string): string {
  return pmToMd(mdToPm(md));
}

describe("mdToPm/pmToMd 往返", () => {
  it("标题各级", () => {
    const md = "# 一级\n\n## 二级\n\n### 三级";
    expect(roundTrip(md)).toBe(md);
  });

  it("段落与行内标记（粗/斜/码/删/链接）", () => {
    const md = "这是 **粗体** 和 *斜体* 与 `代码` 还有 ~~删除~~ 和 [链接](https://a.com)。";
    expect(roundTrip(md)).toBe(md);
  });

  it("无序列表", () => {
    const md = "- 第一项\n- 第二项\n- 第三项";
    expect(roundTrip(md)).toBe(md);
  });

  it("有序列表", () => {
    const md = "1. 甲\n2. 乙\n3. 丙";
    expect(roundTrip(md)).toBe(md);
  });

  it("任务列表保留勾选态", () => {
    const md = "- [x] 已完成\n- [ ] 未完成";
    expect(roundTrip(md)).toBe(md);
  });

  it("代码块保留语言与多行", () => {
    const md = "```python\ndef f():\n    return 1\n```";
    expect(roundTrip(md)).toBe(md);
  });

  it("引用块", () => {
    const md = "> 一句引用\n> 第二行";
    expect(roundTrip(md)).toBe(md);
  });

  it("表格带表头", () => {
    const md = "| 姓名 | 年龄 |\n| --- | --- |\n| 张三 | 30 |\n| 李四 | 4 |";
    expect(roundTrip(md)).toBe(md);
  });

  it("独占一行的图片", () => {
    const md = "![一张图](https://a.com/x.png)";
    expect(roundTrip(md)).toBe(md);
  });

  it("水平线", () => {
    const md = "上面\n\n---\n\n下面";
    expect(roundTrip(md)).toBe(md);
  });

  it("混合文档二次往返幂等", () => {
    const md = [
      "# 标题",
      "",
      "一段带 **粗** 的话。",
      "",
      "- 列表甲",
      "- 列表乙",
      "",
      "| a | b |",
      "| --- | --- |",
      "| 1 | 2 |",
      "",
      "```js",
      "const x = 1;",
      "```",
    ].join("\n");
    const once = roundTrip(md);
    expect(roundTrip(once)).toBe(once);
  });
});

describe("pmToMd 产出能被 parseBlocks 正确切块（与后端同口径）", () => {
  it("表格切成 table 块，列数与内容一致", () => {
    const md = pmToMd(mdToPm("| 姓名 | 年龄 |\n| --- | --- |\n| 张三 | 30 |"));
    const blocks = parseBlocks(md);
    const table = blocks.find((b) => b.kind === "table");
    expect(table).toBeDefined();
    if (table && table.kind === "table") {
      expect(table.rows).toEqual([
        ["姓名", "年龄"],
        ["张三", "30"],
      ]);
    }
  });

  it("标题切成对应 h 级别块", () => {
    const md = pmToMd(mdToPm("### 小标题"));
    const blocks = parseBlocks(md);
    expect(blocks[0].kind).toBe("h3");
  });

  it("列表项各自成 bullet 块", () => {
    const md = pmToMd(mdToPm("- 甲\n- 乙"));
    const blocks = parseBlocks(md);
    expect(blocks.filter((b) => b.kind === "bullet")).toHaveLength(2);
  });
});
