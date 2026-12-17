"use client";

/**
 * 元宝式双栏导出工作台：左勾选格式、右富预览。
 *
 * 预览走 POST /skills/{id}/export-preview（不落库），渲染器与产物库同一套。
 * 可选 messageId 钉死助手回复；不传则后端取最新一条。
 */
import { useEffect, useState } from "react";
import { Loader2 } from "lucide-react";
import { ArtifactPreviewBody, base64ToBytes } from "@/components/artifacts/renderers";
import { cn } from "@/lib/utils";
import { EXPORT_FORMAT_OPTIONS, fetchExportPreview, type ExportPreviewItem } from "@/lib/hooks";

export function ExportFormatWorkbench({
  skillId,
  sessionId,
  messageId,
  formats,
  onFormatsChange,
  template,
  onTemplateChange,
  className,
}: {
  skillId: number;
  sessionId: number;
  messageId?: number | null;
  formats: string[];
  onFormatsChange: (next: string[]) => void;
  template?: "standard" | "compact";
  onTemplateChange?: (next: "standard" | "compact") => void;
  className?: string;
}) {
  const [activeFormat, setActiveFormat] = useState<string>(formats[0] ?? "xlsx");
  const [previews, setPreviews] = useState<Record<string, ExportPreviewItem>>({});
  const [loadingFmt, setLoadingFmt] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  function loadPreview(fmt: string) {
    setLoadingFmt(fmt);
    setError(null);
    fetchExportPreview(skillId, sessionId, [fmt], messageId, template ?? "standard")
      .then(({ previews: got }) => setPreviews((prev) => ({ ...prev, ...got })))
      .catch(() => setError("预览加载失败，可确认导出后在产物库查看"))
      .finally(() => setLoadingFmt(null));
  }

  useEffect(() => {
    let alive = true;
    setPreviews({});
    setError(null);
    const fmt = formats[0];
    if (!fmt) return;
    setActiveFormat(fmt);
    setLoadingFmt(fmt);
    fetchExportPreview(skillId, sessionId, [fmt], messageId, template ?? "standard")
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
  }, [skillId, sessionId, messageId, template]);

  function openPreview(fmt: string) {
    setActiveFormat(fmt);
    if (previews[fmt] || loadingFmt === fmt) return;
    loadPreview(fmt);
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
    <div className={cn("flex min-h-0 flex-1", className)}>
      <div className="w-52 shrink-0 space-y-2 overflow-y-auto border-r border-border p-4">
        <p className="text-caption font-medium text-muted-foreground">导出格式（可多选）</p>
        {formats.some((f) => f === "docx" || f === "pdf") && onTemplateChange && (
          <label className="block space-y-1.5 text-caption text-muted-foreground">
            文档模板
            <select aria-label="文档模板" value={template ?? "standard"} onChange={(e) => onTemplateChange(e.target.value as "standard" | "compact")} className="h-9 w-full rounded-md border border-input bg-card px-2 text-small text-foreground">
              <option value="standard">标准</option>
              <option value="compact">简洁</option>
            </select>
          </label>
        )}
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
                    if (!checked) {
                      setActiveFormat(opt.value);
                      if (!previews[opt.value] && loadingFmt !== opt.value) {
                        loadPreview(opt.value);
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
                    (isActive ? "text-foreground" : "text-faint-foreground hover:text-foreground")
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
  );
}
