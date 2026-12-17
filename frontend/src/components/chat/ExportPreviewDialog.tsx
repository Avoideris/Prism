"use client";

/**
 * 导出产物弹框：外壳 + {@link ExportFormatWorkbench} 双栏预览。
 *
 * 聊天页 T4 起改为条带 + `/ai/export` 格式页；本弹框仍可供别处复用。
 */
import { CheckCircle2, FileDown, Loader2, X } from "lucide-react";
import { Button } from "@/components/ui";
import { ExportFormatWorkbench } from "./ExportFormatWorkbench";

export interface ExportDialogTarget {
  skillId: number;
  sessionId: number;
  skillName: string;
  messageId?: number | null;
}

export function ExportPreviewDialog({
  dialog,
  formats,
  onFormatsChange,
  exporting,
  onClose,
  onConfirm,
}: {
  dialog: ExportDialogTarget;
  /** 当前勾选的格式（由父层持有，确认时原样回传） */
  formats: string[];
  /** 勾选变化回传父层（受控语义，父层负责持有状态） */
  onFormatsChange: (next: string[]) => void;
  exporting: boolean;
  onClose: () => void;
  onConfirm: (formats: string[]) => void;
}) {
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-6" onClick={onClose}>
      <div
        data-surface="overlay"
        className="flex max-h-[85vh] w-full max-w-4xl flex-col rounded-lg border border-border bg-background shadow-xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between border-b border-border px-5 py-3">
          <div className="flex items-center gap-2">
            <FileDown className="h-5 w-5 text-foreground" />
            <span className="font-medium text-foreground">导出产物文件</span>
            <span className="text-caption text-muted-foreground">
              技能「{dialog.skillName}」· 确认后存入 Skills 产物库
            </span>
          </div>
          <button data-ui-control="button" onClick={onClose} className="text-muted-foreground transition-colors hover:text-foreground" aria-label="关闭">
            <X className="h-5 w-5" />
          </button>
        </div>
        <ExportFormatWorkbench
          skillId={dialog.skillId}
          sessionId={dialog.sessionId}
          messageId={dialog.messageId}
          formats={formats}
          onFormatsChange={onFormatsChange}
        />
        <div className="flex items-center justify-between border-t border-border px-5 py-3">
          <p className="text-caption text-faint-foreground">
            预览为试转换结果，确认导出后按同样内容生成文件
          </p>
          <div className="flex gap-2">
            <Button variant="default" onClick={onClose}>
              不导出了
            </Button>
            <Button disabled={exporting || formats.length === 0} onClick={() => onConfirm(formats)}>
              {exporting ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <CheckCircle2 className="h-4 w-4" />
              )}
              确认导出
            </Button>
          </div>
        </div>
      </div>
    </div>
  );
}
