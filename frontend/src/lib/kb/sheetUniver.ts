/** sheetUniver：Excel 工作簿真相源（content_json）⇄ Univer 快照（IWorkbookData）双向转换（阶段4）。
 *
 * 两条契约（对齐阶段2 mdPm.ts 的转换层模式）：
 * 1. **真相源是 content_json**，形状 `{sheets:[{name, rows}]}`，与后端
 *    `_default_content_json("xlsx")` 骨架、`docarchive._chunk_workbook/_chunk_sheet`
 *    的表头前置切片口径一致。rows 是二维数组，单元格三形态：
 *      - 标量（string / number / boolean）
 *      - `{ f: "=SUM(B2:B10)", v: 1280 }` —— 公式串 + 缓存值（检索要靠 v 命中数字）
 *      - null / "" —— 空格
 *    这与 `docarchive.cell_text` 的三形态完全对应，切片侧不需要改一行。
 * 2. **往返不丢**：snapshot→rows→snapshot 语义等价。公式与缓存值一起保留，
 *    否则导出或切片时「这格是算出来的」这条信息会丢。
 *
 * Univer 快照（IWorkbookData）用稀疏矩阵 `cellData[row][col] = {v, f, t}`，
 * 这里只转换值/公式这一层——样式、合并、条件格式等不是本期保真范围。
 */
import type { IWorkbookData, IWorksheetData, ICellData } from "@univerjs/presets";
import { LocaleType } from "@univerjs/presets";

/** content_json 里的单元格原始形态。 */
export type SheetCell =
  | string
  | number
  | boolean
  | null
  | { f?: string; v?: string | number | boolean | null };

export interface SheetData {
  name: string;
  rows: SheetCell[][];
}

export interface WorkbookJson {
  sheets: SheetData[];
}

const DEFAULT_ROWS = 100; // 空白表默认行列数：给用户足够的编辑空间，又不浪费内存
const DEFAULT_COLS = 26;
const UNIVER_APP_VERSION = "0.1.0";

/** 整数型浮点去掉多余的 .0（金额列 1280.0 很刺眼），与后端 _scalar 口径一致。 */
function normalizeScalar(v: unknown): string | number | boolean {
  if (typeof v === "number") return v;
  if (typeof v === "boolean") return v;
  return String(v ?? "");
}

/** content_json 单元格 → Univer ICellData。公式 + 缓存值都带上。 */
function cellToUniver(cell: SheetCell): ICellData | null {
  if (cell === null || cell === undefined || cell === "") return null;
  if (typeof cell === "object") {
    const out: ICellData = {};
    if (cell.f != null && cell.f !== "") out.f = String(cell.f);
    if (cell.v != null && cell.v !== "") out.v = normalizeScalar(cell.v);
    // 只有公式没缓存值、或只有值没公式，都原样落；两者皆空则视作空格
    if (out.f === undefined && out.v === undefined) return null;
    return out;
  }
  return { v: normalizeScalar(cell) };
}

/** Univer ICellData → content_json 单元格。有公式回 {f,v}，否则回标量。 */
function univerToCell(data: ICellData | undefined | null): SheetCell {
  if (!data) return null;
  const hasFormula = data.f != null && data.f !== "";
  const v = data.v;
  if (hasFormula) {
    return { f: String(data.f), v: v == null ? null : (v as string | number | boolean) };
  }
  if (v == null || v === "") return null;
  return v as string | number | boolean;
}

/** content_json → Univer workbook 快照。喂给 univerAPI.createWorkbook。 */
export function workbookToSnapshot(wb: WorkbookJson | null | undefined): IWorkbookData {
  const inputSheets = wb?.sheets?.length ? wb.sheets : [{ name: "Sheet1", rows: [] }];
  const sheets: Record<string, Partial<IWorksheetData>> = {};
  const sheetOrder: string[] = [];

  inputSheets.forEach((sheet, i) => {
    const id = `sheet-${i + 1}`;
    sheetOrder.push(id);
    const rows = Array.isArray(sheet?.rows) ? sheet.rows : [];
    const cellData: IWorksheetData["cellData"] = {};
    let maxCol = 0;
    rows.forEach((row, r) => {
      if (!Array.isArray(row)) return;
      row.forEach((cell, c) => {
        const uc = cellToUniver(cell);
        if (uc) {
          if (!cellData[r]) cellData[r] = {};
          cellData[r][c] = uc;
          if (c + 1 > maxCol) maxCol = c + 1;
        }
      });
    });
    sheets[id] = {
      id,
      name: sheet?.name || `Sheet${i + 1}`,
      cellData,
      rowCount: Math.max(DEFAULT_ROWS, rows.length + 10),
      columnCount: Math.max(DEFAULT_COLS, maxCol + 2),
    };
  });

  return {
    id: "kb-workbook",
    name: "",
    appVersion: UNIVER_APP_VERSION,
    locale: LocaleType.ZH_CN,
    sheetOrder,
    styles: {},
    sheets: sheets as IWorkbookData["sheets"],
  };
}

/** Univer workbook 快照 → content_json。保存时写回真相源。 */
export function snapshotToWorkbook(snapshot: IWorkbookData | null | undefined): WorkbookJson {
  if (!snapshot) return { sheets: [{ name: "Sheet1", rows: [] }] };
  const order = snapshot.sheetOrder?.length
    ? snapshot.sheetOrder
    : Object.keys(snapshot.sheets || {});
  const sheets: SheetData[] = [];

  for (const id of order) {
    const ws = snapshot.sheets?.[id] as Partial<IWorksheetData> | undefined;
    if (!ws) continue;
    const cellData = ws.cellData || {};
    // 稀疏矩阵 → 稠密 rows：取用到的最大行列，裁掉尾部纯空
    const rowKeys = Object.keys(cellData).map(Number).filter((n) => !Number.isNaN(n));
    const maxRow = rowKeys.length ? Math.max(...rowKeys) : -1;
    const rows: SheetCell[][] = [];
    for (let r = 0; r <= maxRow; r++) {
      const rowObj = cellData[r] || {};
      const colKeys = Object.keys(rowObj).map(Number).filter((n) => !Number.isNaN(n));
      const maxCol = colKeys.length ? Math.max(...colKeys) : -1;
      const row: SheetCell[] = [];
      for (let c = 0; c <= maxCol; c++) {
        row.push(univerToCell(rowObj[c]));
      }
      rows.push(row);
    }
    // 裁掉尾部整行为空（与 docarchive._trim_rows 同口径）
    while (rows.length && rows[rows.length - 1].every((c) => c === null || c === "")) {
      rows.pop();
    }
    sheets.push({ name: ws.name || id, rows });
  }

  if (!sheets.length) sheets.push({ name: "Sheet1", rows: [] });
  return { sheets };
}
