/** sheetUniver：content_json ⇄ Univer 快照往返与口径验证（阶段4）。
 *
 * 契约：真相源是 content_json `{sheets:[{name,rows}]}`，单元格三形态（标量 /
 * {f,v} 公式 / null 空格）与后端 docarchive.cell_text 对齐。snapshot↔rows 往返
 * 不丢语义，公式与缓存值一起保留，尾部空行被裁掉。
 */
import { describe, it, expect } from "vitest";

import {
  workbookToSnapshot,
  snapshotToWorkbook,
  type WorkbookJson,
} from "./sheetUniver";

describe("sheetUniver 往返", () => {
  it("标量单元格 content_json → snapshot → content_json 不丢", () => {
    const wb: WorkbookJson = {
      sheets: [
        {
          name: "订单",
          rows: [
            ["订单号", "金额"],
            ["A001", 1280],
            ["A002", 980],
          ],
        },
      ],
    };
    const snap = workbookToSnapshot(wb);
    const back = snapshotToWorkbook(snap);
    expect(back.sheets).toHaveLength(1);
    expect(back.sheets[0].name).toBe("订单");
    expect(back.sheets[0].rows[0]).toEqual(["订单号", "金额"]);
    expect(back.sheets[0].rows[1]).toEqual(["A001", 1280]);
    expect(back.sheets[0].rows[2]).toEqual(["A002", 980]);
  });

  it("公式单元格 {f,v} 往返保留公式串与缓存值", () => {
    const wb: WorkbookJson = {
      sheets: [
        {
          name: "Sheet1",
          rows: [
            ["数量", "单价", "小计"],
            [2, 100, { f: "=A2*B2", v: 200 }],
          ],
        },
      ],
    };
    const back = snapshotToWorkbook(workbookToSnapshot(wb));
    const cell = back.sheets[0].rows[1][2];
    expect(cell).toEqual({ f: "=A2*B2", v: 200 });
  });

  it("snapshot 的 cellData 稀疏矩阵正确映射到行列", () => {
    const wb: WorkbookJson = {
      sheets: [{ name: "S", rows: [["a", "b"], ["c", "d"]] }],
    };
    const snap = workbookToSnapshot(wb);
    const sheetId = snap.sheetOrder[0];
    const cd = snap.sheets[sheetId].cellData!;
    expect(cd[0]![0]!.v).toBe("a");
    expect(cd[0]![1]!.v).toBe("b");
    expect(cd[1]![0]!.v).toBe("c");
    expect(cd[1]![1]!.v).toBe("d");
  });

  it("尾部整空行被裁掉（与 docarchive._trim_rows 同口径）", () => {
    const wb: WorkbookJson = {
      sheets: [
        {
          name: "S",
          rows: [["x"], [null], ["", null]],
        },
      ],
    };
    const back = snapshotToWorkbook(workbookToSnapshot(wb));
    // 只有第一行有内容，后两行纯空应被裁
    expect(back.sheets[0].rows).toHaveLength(1);
    expect(back.sheets[0].rows[0]).toEqual(["x"]);
  });

  it("空工作簿产出骨架 sheet（与 _default_content_json 一致）", () => {
    const back = snapshotToWorkbook(workbookToSnapshot({ sheets: [] }));
    expect(back.sheets).toHaveLength(1);
    expect(back.sheets[0].name).toBe("Sheet1");
    expect(back.sheets[0].rows).toEqual([]);
  });

  it("null / undefined 输入稳健回落骨架", () => {
    expect(snapshotToWorkbook(workbookToSnapshot(null)).sheets[0].name).toBe("Sheet1");
    expect(snapshotToWorkbook(null).sheets[0].name).toBe("Sheet1");
  });

  it("整数型浮点去掉 .0（金额列不显示 1280.0）", () => {
    const wb: WorkbookJson = { sheets: [{ name: "S", rows: [[1280.0]] }] };
    const back = snapshotToWorkbook(workbookToSnapshot(wb));
    expect(back.sheets[0].rows[0][0]).toBe(1280);
  });

  it("多工作表按 sheetOrder 保序往返", () => {
    const wb: WorkbookJson = {
      sheets: [
        { name: "一月", rows: [["1"]] },
        { name: "二月", rows: [["2"]] },
      ],
    };
    const back = snapshotToWorkbook(workbookToSnapshot(wb));
    expect(back.sheets.map((s) => s.name)).toEqual(["一月", "二月"]);
  });
});
