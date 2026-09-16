// Excel 产物解析（xlsx/xls → 表格数据）。只读解析、不执行公式，纯数据无脚本风险。
// 预览截断：大表只渲染前若干行/列，完整内容走「下载」。
import * as XLSX from "xlsx";

export const XLSX_PREVIEW_ROWS = 200;
export const XLSX_PREVIEW_COLS = 40;

export interface XlsxSheetData {
  name: string;
  rows: string[][];
  totalRows: number;
  totalCols: number;
  truncated: boolean;
}

export interface XlsxPreviewData {
  sheets: XlsxSheetData[];
}

export function isExcelFile(filename: string, contentType?: string | null): boolean {
  if (/\.xlsx?$/i.test(filename)) return true;
  const ct = contentType || "";
  return /spreadsheetml|ms-excel/i.test(ct);
}

export function parseXlsx(data: ArrayBuffer | Uint8Array): XlsxPreviewData {
  const bytes = data instanceof Uint8Array ? data : new Uint8Array(data);
  // xlsx 是 ZIP（PK），老 .xls 是 OLE2（D0 CF 11 E0）。SheetJS 对乱码是宽松解析，
  // 不会抛错——先验魔数，坏文件确定性报错，让 UI 走「下载」降级而不是渲染出空表。
  const isZip = bytes.length > 4 && bytes[0] === 0x50 && bytes[1] === 0x4b;
  const isOle = bytes.length > 4 && bytes[0] === 0xd0 && bytes[1] === 0xcf && bytes[2] === 0x11 && bytes[3] === 0xe0;
  if (!isZip && !isOle) throw new Error("不是有效的 Excel 文件");
  const wb = XLSX.read(data, { type: "array" });
  if (!wb.SheetNames.length) throw new Error("工作簿里没有任何 sheet");
  const sheets: XlsxSheetData[] = wb.SheetNames.map((name) => {
    const ws = wb.Sheets[name];
    // raw:false → 按单元格显示格式转字符串（日期/百分比等所见即所得）；defval 补空串
    const grid = XLSX.utils.sheet_to_json<string[]>(ws, {
      header: 1,
      raw: false,
      defval: "",
      blankrows: true,
    }) as unknown as string[][];
    const totalRows = grid.length;
    const totalCols = grid.reduce((m, r) => Math.max(m, Array.isArray(r) ? r.length : 0), 0);
    const rowCount = Math.min(totalRows, XLSX_PREVIEW_ROWS);
    const colCount = Math.min(totalCols, XLSX_PREVIEW_COLS);
    const rows: string[][] = [];
    for (let i = 0; i < rowCount; i++) {
      const src = Array.isArray(grid[i]) ? grid[i] : [];
      const row: string[] = [];
      for (let j = 0; j < colCount; j++) row.push(src[j] == null ? "" : String(src[j]));
      rows.push(row);
    }
    return {
      name,
      rows,
      totalRows,
      totalCols,
      truncated: totalRows > XLSX_PREVIEW_ROWS || totalCols > XLSX_PREVIEW_COLS,
    };
  });
  return { sheets };
}
