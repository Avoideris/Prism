/** markdownBlocks：与后端 `skill_export.parse_blocks` 的跨语言口径比对。
 *
 * 夹具 `__fixtures__/parse-blocks-parity.json` 是**用后端真跑出来的**（脚本见
 * 本文件末尾说明），不是我手写的期望值。这样两边任何一侧的正则被改动，
 * 这里立刻转红——而不是等用户发现「屏幕上是表格、导出的 Excel 里是一行竖线」。
 *
 * 为什么这个分歧特别难查：两边各自看都"正常工作"，只有把同一段回复同时看屏幕
 * 和看导出件才会发现不一致，而那时候已经没人记得是哪一次改动引入的。
 */
import { describe, it, expect } from "vitest";

import fixtures from "./__fixtures__/parse-blocks-parity.json";
import { parseBlocks, cleanInline, splitByTable, type Block } from "./markdownBlocks";

/** 去掉源行号，只留与后端可比的语义字段。 */
function comparable(blocks: Block[]) {
  return blocks.map((b) =>
    b.kind === "table" ? { kind: b.kind, rows: b.rows } : { kind: b.kind, text: b.text }
  );
}

describe("parseBlocks 与后端同口径", () => {
  for (const [name, sample] of Object.entries(
    fixtures as Record<string, { md: string; blocks: unknown[] }>
  )) {
    it(name, () => {
      expect(comparable(parseBlocks(sample.md))).toEqual(sample.blocks);
    });
  }
});

describe("cleanInline", () => {
  it("去掉行内代码/加粗/斜体的标记但保留内容", () => {
    expect(cleanInline("`a` **b** *c*")).toBe("a b c");
  });

  it("把 <br> 的五种写法都还原成换行", () => {
    for (const br of ["<br>", "<br/>", "<BR />", "<br />", "< br >"]) {
      expect(cleanInline(`x${br}y`)).toBe("x\ny");
    }
  });

  it("把 </br>、带属性、转义形都还原成换行", () => {
    expect(cleanInline("a</br>b")).toBe("a\nb");
    expect(cleanInline('a<br class="x">b')).toBe("a\nb");
    expect(cleanInline("a&lt;br&gt;b")).toBe("a\nb");
    expect(cleanInline("x<br><br><br>y")).toBe("x\n\ny");
  });

  it("<br> 先于行内标记处理", () => {
    // 差异面比想象中窄：`[^*]+` 本来就能跨换行匹配，所以 `**a<br>b**` 两种顺序同解。
    expect(cleanInline("**a<br>b**")).toBe("a\nb");
    // 真正能区分的只有「去掉行内标记后**拼出**一个 <br>」：先替换 <br> 时它还不
    // 存在，产物是字面量 <br>；顺序反了就会当成真换行。夹具里同名样本从后端取真值。
    expect(cleanInline("<``br>")).toBe("<br>");
  });

  it("首尾空白被 trim（与 Python .strip() 一致）", () => {
    expect(cleanInline("  x  ")).toBe("x");
  });

  it("空的行内代码不吃掉后面的内容", () => {
    // `` 的捕获组是空串，Python 的 `or` 与 JS 的 `||` 都会继续往后兜底到 ""。
    expect(cleanInline("a `` b")).toBe("a  b");
  });
});

describe("splitByTable", () => {
  it("没有表格时原样返回整段，一个字符不动", () => {
    const md = "第一行\n\n  第二行有前导空格  \n\n**保留标记**";
    expect(splitByTable(md)).toEqual([{ table: false, text: md }]);
  });

  it("表格前后的正文按原始行还原，不经过 cleanInline", () => {
    const md = "前言 **粗体** 保留\n\n| a |\n|---|\n| 1 |\n\n后记  尾随空格  ";
    const segs = splitByTable(md);
    expect(segs).toHaveLength(3);
    expect(segs[0]).toEqual({ table: false, text: "前言 **粗体** 保留\n" });
    expect(segs[1]).toEqual({ table: true, rows: [["a"], ["1"]] });
    expect(segs[2]).toEqual({ table: false, text: "\n后记  尾随空格  " });
  });

  it("连续两张表格之间的文字不丢", () => {
    const segs = splitByTable("| a |\n|---|\n| 1 |\n中间\n| b |\n|---|\n| 2 |");
    expect(segs.map((s) => (s.table ? "T" : s.text))).toEqual(["T", "中间", "T"]);
  });

  it("整段就是一张表格时不产出空文本片段", () => {
    expect(splitByTable("| a |\n|---|\n| 1 |")).toEqual([
      { table: true, rows: [["a"], ["1"]] },
    ]);
  });

  it("只有分隔行不算表格，原样当文本", () => {
    const md = "|---|---|";
    expect(splitByTable(md)).toEqual([{ table: false, text: md }]);
  });

  it("缺尾竖线的行不算表格（与后端一致，本次不放宽到 GFM）", () => {
    const md = "| a | b\n| c | d";
    expect(splitByTable(md)).toEqual([{ table: false, text: md }]);
  });

  it("空串不产出任何片段以外的东西", () => {
    expect(splitByTable("")).toEqual([{ table: false, text: "" }]);
  });
});
