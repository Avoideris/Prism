// xlsxParse 测试：用 SheetJS 现场写一个工作簿再解析回来（不依赖二进制夹具）。
import { describe, expect, it } from "vitest";
import * as XLSX from "xlsx";
import { isExcelFile, parseXlsx, XLSX_PREVIEW_COLS, XLSX_PREVIEW_ROWS } from "./xlsxParse";

function buildWorkbook(): ArrayBuffer {
  const wb = XLSX.utils.book_new();
  const small = XLSX.utils.aoa_to_sheet([
    ["用例名", "状态", "耗时"],
    ["登录", "通过", "1.2s"],
    ["下单", "失败", "3.4s"],
  ]);
  XLSX.utils.book_append_sheet(wb, small, "结果");
  const big: string[][] = [];
  for (let r = 0; r < XLSX_PREVIEW_ROWS + 30; r++) {
    const row: string[] = [];
    for (let c = 0; c < 5; c++) row.push(`r${r}c${c}`);
    big.push(row);
  }
  XLSX.utils.book_append_sheet(wb, XLSX.utils.aoa_to_sheet(big), "大表");
  return XLSX.write(wb, { type: "array", bookType: "xlsx" }) as ArrayBuffer;
}

describe("parseXlsx", () => {
  it.each(["xlsx", "biff8"] as const)("保留 %s 格式、显示值与空单元格", (bookType) => {
    const wb = XLSX.utils.book_new();
    const ws = XLSX.utils.aoa_to_sheet([["名称", "日期", "比例", "空", "公式"], ["测试", 45292, 0.125, null, 3]]);
    ws.B2.z = "yyyy-mm-dd";
    ws.C2.z = "0.0%";
    ws.E2.f = "1+2";
    XLSX.utils.book_append_sheet(wb, ws, "兼容");
    const bytes = XLSX.write(wb, { type: "array", bookType }) as ArrayBuffer;
    const parsed = parseXlsx(new Uint8Array(bytes));
    expect(parsed.sheets[0].rows[1]).toEqual(["测试", "2024-01-01", "12.5%", "", "3"]);
    expect(parsed.sheets[0].totalCols).toBe(5);
  });

  it("解析两个 sheet，单元格值与 sheet 名一致", () => {
    const { sheets } = parseXlsx(buildWorkbook());
    expect(sheets.map((s) => s.name)).toEqual(["结果", "大表"]);
    expect(sheets[0].rows[0]).toEqual(["用例名", "状态", "耗时"]);
    expect(sheets[0].rows[2][1]).toBe("失败");
  });

  it("超行截断：只保留前 200 行并标记 truncated", () => {
    const { sheets } = parseXlsx(buildWorkbook());
    expect(sheets[1].totalRows).toBe(XLSX_PREVIEW_ROWS + 30);
    expect(sheets[1].rows.length).toBe(XLSX_PREVIEW_ROWS);
    expect(sheets[1].truncated).toBe(true);
    expect(sheets[1].rows[0][0]).toBe("r0c0");
    expect(sheets[1].rows[XLSX_PREVIEW_ROWS - 1][0]).toBe(`r${XLSX_PREVIEW_ROWS - 1}c0`);
  });

  it("没超的 sheet 不标记截断", () => {
    const { sheets } = parseXlsx(buildWorkbook());
    expect(sheets[0].truncated).toBe(false);
  });

  it("坏文件抛错而不是返回空数据", () => {
    expect(() => parseXlsx(new Uint8Array([1, 2, 3, 4, 5]))).toThrow();
  });

  it("单元格里的换行原样保留，不被压成空格", () => {
    const wb = XLSX.utils.book_new();
    XLSX.utils.book_append_sheet(
      wb,
      XLSX.utils.aoa_to_sheet([["步骤"], ["1. 输入工单号后4位或中间片段\n2. 查询"]]),
      "用例",
    );
    const buf = XLSX.write(wb, { type: "array", bookType: "xlsx" }) as ArrayBuffer;
    const { sheets } = parseXlsx(buf);
    expect(sheets[0].rows[1][0]).toBe("1. 输入工单号后4位或中间片段\n2. 查询");
  });
});

describe("isExcelFile", () => {
  it("按扩展名与 content-type 识别", () => {
    expect(isExcelFile("报告.xlsx")).toBe(true);
    expect(isExcelFile("报告.xls")).toBe(true);
    expect(isExcelFile("说明.txt", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")).toBe(true);
    expect(isExcelFile("说明.txt")).toBe(false);
    expect(isExcelFile("报告.xmind")).toBe(false);
  });
});
