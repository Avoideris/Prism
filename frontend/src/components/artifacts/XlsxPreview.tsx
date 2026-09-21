// Excel 产物预览：sheet 页签 + 表格渲染。超出行/列截断并提示「下载查看完整」。
import { useMemo, useState } from "react";
import { AlertTriangle } from "lucide-react";
import { parseXlsx, XLSX_PREVIEW_ROWS, XLSX_PREVIEW_COLS } from "./xlsxParse";

export function XlsxPreview({ bytes, onDownload }: { bytes: Uint8Array; onDownload?: () => void }) {
  const parsed = useMemo(() => {
    try {
      return { data: parseXlsx(bytes), error: null as string | null };
    } catch {
      return {
        data: null,
        error: "无法解析这个 Excel 文件（可能已损坏或不是 xlsx/xls 格式），请下载查看。",
      };
    }
  }, [bytes]);

  const [sheetIdx, setSheetIdx] = useState(0);
  const sheet = parsed.data?.sheets[Math.min(sheetIdx, (parsed.data?.sheets.length ?? 1) - 1)];

  if (parsed.error) {
    return (
      <div className="flex h-full min-h-[16rem] flex-col items-center justify-center gap-3 p-8 text-center text-muted-foreground">
        <AlertTriangle className="h-8 w-8 text-amber-500" />
        <p>{parsed.error}</p>
        {onDownload && (
          <button
            type="button"
            onClick={onDownload}
            className="rounded-md border border-border px-4 py-1.5 text-small text-foreground transition-colors hover:bg-muted/60"
          >
            下载查看
          </button>
        )}
      </div>
    );
  }
  if (!sheet) return null;

  return (
    <div className="flex h-full min-h-0 flex-col">
      {parsed.data!.sheets.length > 1 && (
        <div className="flex flex-wrap gap-1 border-b border-border px-4 py-2">
          {parsed.data!.sheets.map((s, i) => (
            <button
              key={s.name + i}
              type="button"
              onClick={() => setSheetIdx(i)}
              className={`rounded-md px-3 py-1 text-small transition-colors ${
                i === sheetIdx
                  ? "bg-primary/10 font-medium text-primary"
                  : "text-muted-foreground hover:text-foreground"
              }`}
            >
              {s.name || `Sheet ${i + 1}`}
            </button>
          ))}
        </div>
      )}
      <div className="min-h-0 flex-1 overflow-auto p-4">
        <table className="border-collapse text-small">
          <tbody>
            {sheet.rows.map((row, ri) => (
              <tr key={ri} className={ri === 0 ? "bg-muted/60 font-medium" : "hover:bg-muted/30"}>
                <td className="w-10 select-none border border-border bg-muted/30 px-2 py-1 text-center text-caption text-muted-foreground">
                  {ri + 1}
                </td>
                {row.map((cell, ci) => (
                  <td
                    key={ci}
                    className="max-w-72 whitespace-pre-wrap break-words align-top border border-border px-3 py-1 text-foreground"
                    title={cell}
                  >
                    {cell}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
        {sheet.rows.length === 0 && (
          <p className="py-8 text-center text-muted-foreground">这个 sheet 是空的。</p>
        )}
      </div>
      {sheet.truncated && (
        <div className="flex items-center gap-2 border-t border-border px-4 py-2 text-caption text-muted-foreground">
          <AlertTriangle className="h-3.5 w-3.5 text-amber-500" />
          预览只显示前 {Math.min(sheet.totalRows, XLSX_PREVIEW_ROWS)} 行 /{" "}
          {Math.min(sheet.totalCols, XLSX_PREVIEW_COLS)} 列
          {sheet.totalRows > XLSX_PREVIEW_ROWS && `（全部 ${sheet.totalRows} 行）`}
          {sheet.totalCols > XLSX_PREVIEW_COLS && `（全部 ${sheet.totalCols} 列）`}
          ，完整内容请下载查看。
        </div>
      )}
    </div>
  );
}
