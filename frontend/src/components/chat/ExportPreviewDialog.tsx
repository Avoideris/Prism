"use client";

/**
 * 导出产物弹框（元宝式双栏）：左侧格式勾选卡片、右侧该格式的富预览。
 *
 * 预览数据来自后端试转换端点（POST /skills/{id}/export-preview，不落库），
 * 渲染器与 Skills 产物库**同一套**：XlsxPreview/XmindPreview 吃内存字节，
 * PDF 走 <embed>，docx 用后端抽好的 HTML 进沙箱 iframe——预览即所见，
 * 确认导出后落库的文件与预览一致。
 */
import { useEffect, useState } from "react";
import { CheckCircle2, FileDown, Loader2, X } from "lucide-react";
import { Button } from "@/components/ui";
import { ArtifactPreviewBody, base64ToBytes } from "@/components/artifacts/renderers";
import { EXPORT_FORMAT_OPTIONS, fetchExportPreview, type ExportPreviewItem } from "@/lib/hooks";

export interface ExportDialogTarget {
  skillId: number;
  sessionId: number;
  skillName: string;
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
  /** 预览面板当前展示的格式（点左栏卡片切换） */
  const [activeFormat, setActiveFormat] = useState<string>(formats[0] ?? "xlsx");
  /** 已拉取的预览缓存：fmt -> 预览数据 */
  const [previews, setPreviews] = useState<Record<string, ExportPreviewItem>>({});
  const [loadingFmt, setLoadingFmt] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  // 弹框打开：预取第一个格式的预览
  useEffect(() => {
    let alive = true;
    const fmt = formats[0];
    if (!fmt) return;
    setLoadingFmt(fmt);
    fetchExportPreview(dialog.skillId, dialog.sessionId, [fmt])
      .then(({ previews: got }) => {
        if (!alive) return;
        setPreviews((prev) => ({ ...prev, ...got }));
      })
      .catch(() => alive && setError("预览加载失败，可确认导出后在产物库查看"))
      .finally(() => alive && setLoadingFmt(null));
    return () => {
      alive = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dialog.skillId, dialog.sessionId]);

  /** 点一个已勾选的格式 → 没预览过就拉取，然后切换右侧面板 */
  function openPreview(fmt: string) {
    setActiveFormat(fmt);
    if (previews[fmt] || loadingFmt === fmt) return;
    setLoadingFmt(fmt);
    setError(null);
    fetchExportPreview(dialog.skillId, dialog.sessionId, [fmt])
      .then(({ previews: got }) => setPreviews((prev) => ({ ...prev, ...got })))
      .catch(() => setError("预览加载失败，可确认导出后在产物库查看"))
      .finally(() => setLoadingFmt(null));
  }

  const item = previews[activeFormat];

  function renderPreview(): React.ReactNode {
    if (loadingFmt === activeFormat && !item) {
      return (
        <div className="flex h-full items-center justify-center gap-2 text-small text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" /> 正在生成 {activeFormat.toUpperCase()} 预览…
        </div>
      );
    }
    if (error && !item) return <div className="p-6 text-center text-small text-muted-foreground">{error}</div>;
    if (!item) return <div className="p-6 text-center text-small text-muted-foreground">该格式暂无预览</div>;
    if (item.kind === "html") {
      return (
        <ArtifactPreviewBody
          kind="docx"
          html={item.html ?? ""}
          filename={item.filename}
        />
      );
    }
    if (!item.data) return <div className="p-6 text-center text-small text-muted-foreground">预览数据为空</div>;
    return (
      <ArtifactPreviewBody
        kind={activeFormat as "xlsx" | "xmind" | "pdf"}
        bytes={base64ToBytes(item.data)}
        mime={item.mime}
        filename={item.filename}
      />
    );
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-6" onClick={onClose}>
      <div
        className="flex max-h-[85vh] w-full max-w-4xl flex-col rounded-lg border border-border bg-background shadow-xl"
        onClick={(e) => e.stopPropagation()}
      >
        {/* 头 */}
        <div className="flex items-center justify-between border-b border-border px-5 py-3">
          <div className="flex items-center gap-2">
            <FileDown className="h-5 w-5 text-accent" />
            <span className="font-medium text-foreground">导出产物文件</span>
            <span className="text-caption text-muted-foreground">
              技能「{dialog.skillName}」· 确认后存入 Skills 产物库
            </span>
          </div>
          <button onClick={onClose} className="text-muted-foreground transition-colors hover:text-foreground" aria-label="关闭">
            <X className="h-5 w-5" />
          </button>
        </div>
        {/* 身体：左格式勾选 / 右预览 */}
        <div className="flex min-h-0 flex-1">
          <div className="w-52 shrink-0 space-y-2 overflow-y-auto border-r border-border p-4">
            <p className="text-caption font-medium text-muted-foreground">导出格式（可多选）</p>
            {EXPORT_FORMAT_OPTIONS.map((opt) => {
              const checked = formats.includes(opt.value);
              const isActive = activeFormat === opt.value;
              return (
                <div
                  key={opt.value}
                  className={
                    "flex cursor-pointer items-center justify-between rounded-md border px-3 py-2 text-small transition-colors " +
                    (checked
                      ? "border-accent bg-accent/10 text-foreground"
                      : "border-border text-muted-foreground hover:bg-muted/60")
                  }
                  onClick={() => {
                    if (checked) openPreview(opt.value);
                  }}
                >
                  <label className="flex cursor-pointer items-center gap-2">
                    <input
                      type="checkbox"
                      checked={checked}
                      onClick={(e) => e.stopPropagation()}
                      onChange={() => {
                        const next = checked ? formats.filter((x) => x !== opt.value) : [...formats, opt.value];
                        // 新勾选的格式自动成为预览对象（顺手拉取）
                        if (!checked) {
                          setActiveFormat(opt.value);
                          if (!previews[opt.value] && loadingFmt !== opt.value) {
                            setLoadingFmt(opt.value);
                            setError(null);
                            fetchExportPreview(dialog.skillId, dialog.sessionId, [opt.value])
                              .then(({ previews: got }) => setPreviews((prev) => ({ ...prev, ...got })))
                              .catch(() => setError("预览加载失败"))
                              .finally(() => setLoadingFmt(null));
                          }
                        }
                        onFormatsChange(next);
                      }}
                      className="accent-foreground"
                    />
                    {opt.label}
                  </label>
                  {checked && (
                    <span
                      className={
                        "text-caption " +
                        (isActive ? "text-accent" : "text-faint-foreground hover:text-foreground")
                      }
                      title="预览该格式"
                    >
                      预览
                    </span>
                  )}
                </div>
              );
            })}
            {formats.length === 0 && (
              <p className="pt-1 text-caption text-warning">未勾选任何格式，确认将不生成产物。</p>
            )}
          </div>
          <div className="min-h-0 flex-1 bg-muted/30">
            <div className="flex h-full min-h-[26rem] flex-col">
              <div className="flex items-center justify-between border-b border-border bg-background px-4 py-2">
                <span className="text-caption font-medium text-muted-foreground">
                  {activeFormat.toUpperCase()} 预览
                  {previews[activeFormat]?.filename ? ` · ${previews[activeFormat].filename}` : ""}
                </span>
                <span className="text-caption text-faint-foreground">预览与导出文件内容一致</span>
              </div>
              <div className="min-h-0 flex-1 overflow-hidden">{renderPreview()}</div>
            </div>
          </div>
        </div>
        {/* 尾 */}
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
