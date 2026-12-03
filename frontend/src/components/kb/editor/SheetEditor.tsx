"use client";

/** Excel 表格编辑器（腾讯文档风格，阶段4）。
 *
 * 真相源是 content_json `{sheets:[{name,rows}]}`。本组件：
 *   - 用 Univer（presets 模式）渲染一张可编辑电子表格：单元格编辑、公式栏、
 *     行列操作、多工作表标签都由 preset-sheets-core 提供。
 *   - 挂载时把 content_json 经 sheetUniver.workbookToSnapshot 转成 Univer 快照喂进去。
 *   - 内容变更时经 snapshotToWorkbook 把 Univer 快照转回 content_json，透出给父组件保存。
 *
 * SSR 关闭（父组件 dynamic ssr:false）：Univer 构造期命中 window / document，
 * 服务端渲染必崩。与 MarkdownEditor 同一套接入模式。
 *
 * 本层只搬运「值 / 公式」这一层；样式、合并、条件格式、图表不是本期保真范围
 * （父组件用保真度告知显式提醒用户）。
 */
import { useCallback, useEffect, useRef, useState } from "react";

import {
  workbookToSnapshot,
  snapshotToWorkbook,
  type WorkbookJson,
} from "@/lib/kb/sheetUniver";

// Univer 样式必须随组件引入，否则表格渲染错位。
import "@univerjs/preset-sheets-core/lib/index.css";

export interface SheetEditorProps {
  /** 初始 content_json（真相源）；新建或老文档可能为 null。 */
  value: WorkbookJson | null;
  /** 变更回调：透出最新 content_json，供父组件带乐观锁保存。 */
  onChange: (wb: WorkbookJson) => void;
  editable?: boolean;
}

export default function SheetEditor({ value, onChange, editable = true }: SheetEditorProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  // Univer 实例 + facade API，卸载时要 dispose 释放。
  const univerRef = useRef<{ univer: { dispose: () => void }; univerAPI: any } | null>(null);
  const onChangeRef = useRef(onChange);
  onChangeRef.current = onChange;
  // 挂载时的初值快照一次性喂进 Univer；后续以编辑器内部状态为准，避免每次 onChange 回灌。
  const initialRef = useRef<WorkbookJson | null>(value);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const emitChange = useCallback(() => {
    const api = univerRef.current?.univerAPI;
    if (!api) return;
    try {
      const fWorkbook = api.getActiveWorkbook?.();
      if (!fWorkbook) return;
      const snapshot = fWorkbook.save();
      onChangeRef.current(snapshotToWorkbook(snapshot));
    } catch {
      // 保存快照偶发失败不该打断编辑；下一次变更会再触发。
    }
  }, []);

  useEffect(() => {
    let disposed = false;
    const container = containerRef.current;
    if (!container) return;

    (async () => {
      try {
        // 动态 import：Univer 整包较大，且必须在浏览器端加载。
        const [{ createUniver, LocaleType, LogLevel }, { UniverSheetsCorePreset }, sheetsZh] =
          await Promise.all([
            import("@univerjs/presets"),
            import("@univerjs/preset-sheets-core"),
            import("@univerjs/preset-sheets-core/locales/zh-CN").catch(() => ({ default: {} })),
          ]);
        if (disposed) return;

        const { univerAPI, univer } = createUniver({
          locale: LocaleType.ZH_CN,
          logLevel: LogLevel.SILENT,
          locales: {
            [LocaleType.ZH_CN]: (sheetsZh as { default?: object }).default || {},
          } as Parameters<typeof createUniver>[0]["locales"],
          presets: [
            UniverSheetsCorePreset({
              container,
            }),
          ],
        });
        if (disposed) {
          univer.dispose();
          return;
        }

        univerRef.current = { univer, univerAPI };
        univerAPI.createWorkbook(workbookToSnapshot(initialRef.current));

        if (editable) {
          // 编辑结束 / 单元格值变更后把最新快照透出。两个事件覆盖手动编辑与
          // 公式重算、行列操作：SheetEditEnded 管输入收尾，SheetValueChanged 管值变化。
          univerAPI.addEvent(univerAPI.Event.SheetEditEnded, () => emitChange());
          univerAPI.addEvent(univerAPI.Event.SheetValueChanged, () => emitChange());
        }
        setLoading(false);
      } catch (e) {
        if (!disposed) {
          setError(e instanceof Error ? e.message : String(e));
          setLoading(false);
        }
      }
    })();

    return () => {
      disposed = true;
      try {
        univerRef.current?.univer.dispose();
      } catch {
        // 卸载期 dispose 失败无妨。
      }
      univerRef.current = null;
    };
    // 仅挂载一次：value 变化由父组件通过 key 重挂来处理（切换文档）。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return (
    <div className="relative rounded-md border border-border">
      {error ? (
        <div className="p-4 text-small text-danger-foreground">表格编辑器加载失败：{error}</div>
      ) : null}
      {loading && !error ? (
        <div className="absolute inset-0 z-10 flex items-center justify-center bg-background/60 text-small text-muted-foreground">
          表格编辑器加载中…
        </div>
      ) : null}
      <div ref={containerRef} className="h-[70vh] min-h-[480px] w-full" />
    </div>
  );
}
