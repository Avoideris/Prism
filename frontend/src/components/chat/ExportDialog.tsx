"use client";

/** 普通 AI 对话的「导出回复」弹窗：选格式 → 调 /ai/chat/sessions/{id}/export → 给下载链接。
 * 与技能导出页（/ai/export）不同：不依赖技能，任何助手回复都能导出。
 */
import { useEffect, useState } from "react";
import { FileDown, Loader2 } from "lucide-react";
import { Button, Modal } from "@/components/ui";
import { exportChatReply } from "@/lib/hooks/ai";
import type { ChatExportArtifact, ChatExportResult } from "@/lib/hooks/ai";

const FORMATS: { key: string; label: string; desc: string }[] = [
  { key: "docx", label: "Word", desc: ".docx 文档，标题/表格/列表" },
  { key: "pptx", label: "PPT", desc: ".pptx 幻灯片，## 分页" },
  { key: "xlsx", label: "Excel", desc: ".xlsx 表格，按标题分 sheet" },
  { key: "pdf", label: "PDF", desc: ".pdf 文档" },
  { key: "xmind", label: "XMind", desc: ".xmind 脑图" },
];

export function ExportDialog({
  open,
  onClose,
  sessionId,
  messageId,
  onExported,
}: {
  open: boolean;
  onClose: () => void;
  sessionId: number;
  messageId: number | null;
  onExported?: () => void;
}) {
  const [formats, setFormats] = useState<string[]>(["docx"]);
  const [organizeContent, setOrganizeContent] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [result, setResult] = useState<{
    files: ChatExportArtifact[];
    errors: string[];
    organization?: ChatExportResult["data"]["content_organization"];
  } | null>(null);

  useEffect(() => {
    if (!open) setOrganizeContent(false);
  }, [open]);

  function toggle(key: string) {
    setFormats((prev) => (prev.includes(key) ? prev.filter((f) => f !== key) : [...prev, key]));
  }

  async function handleExport() {
    if (formats.length === 0) return;
    setExporting(true);
    setResult(null);
    try {
      const res = await exportChatReply(sessionId, formats, messageId, organizeContent);
      setResult({ files: res.data.artifacts, errors: res.data.errors, organization: res.data.content_organization });
      if (res.data.artifacts.length > 0) onExported?.();
    } catch (e) {
      setResult({ files: [], errors: [e instanceof Error ? e.message : "导出失败"] });
    } finally {
      setExporting(false);
    }
  }

  return (
    <Modal open={open} onClose={onClose} title="导出回复为文件" width="max-w-md">
      <div className="space-y-3 p-6">
        <p className="text-small text-muted-foreground">把这条助手回复转成可下载的文件，保存到产物库。</p>
        <div className="space-y-2">
          {FORMATS.map((f) => (
            <label
              key={f.key}
              className="flex cursor-pointer items-center gap-3 rounded-md border border-border px-3 py-2 transition-colors hover:border-accent"
            >
              <input
                type="checkbox"
                checked={formats.includes(f.key)}
                onChange={() => toggle(f.key)}
                className="h-4 w-4"
              />
              <span className="text-small font-medium text-foreground">{f.label}</span>
              <span className="text-caption text-muted-foreground">{f.desc}</span>
            </label>
          ))}
        </div>

        <label className="flex cursor-pointer items-start gap-2 rounded-md border border-border px-3 py-2">
          <input
            type="checkbox"
            checked={organizeContent}
            onChange={(event) => setOrganizeContent(event.target.checked)}
            className="mt-0.5 h-4 w-4"
          />
          <span className="space-y-0.5">
            <span className="block text-small font-medium text-foreground">AI 整理内容</span>
            <span className="block text-caption text-muted-foreground">
              按所选格式整理原回复；会额外调用模型。不会补造事实，XMind 保持原样。
            </span>
          </span>
        </label>

        {result ? (
          <div className="space-y-1.5">
            {result.files.length > 0 ? (
              <div className="space-y-1">
                {result.files.map((a) => (
                  <a
                    key={a.id}
                    href={`/api/v1/skills/artifacts/${a.id}/download`}
                    className="flex items-center gap-2 rounded-md border border-border bg-background/60 px-3 py-2 text-small text-foreground transition-colors hover:border-accent"
                  >
                    <FileDown className="h-4 w-4" /> {a.filename}
                  </a>
                ))}
              </div>
            ) : null}
            {result.errors.map((err, i) => (
              <p key={i} className="text-caption text-vermilion">{err}</p>
            ))}
            {result.organization?.requested ? (
              <p className="text-caption text-muted-foreground">
                {result.organization.applied
                  ? `AI 内容整理完成${result.organization.model ? `（${result.organization.model}）` : ""}；本次用量：输入 ${result.organization.usage?.prompt_tokens ?? "未知"} / 输出 ${result.organization.usage?.completion_tokens ?? "未知"} tokens。`
                  : "AI 内容整理未应用；已按原回复导出。"}
              </p>
            ) : null}
          </div>
        ) : null}

        <div className="flex justify-end gap-2 pt-2">
          <Button variant="ghost" onClick={onClose}>关闭</Button>
          <Button variant="primary" disabled={exporting || formats.length === 0} onClick={() => void handleExport()}>
            {exporting ? <Loader2 className="h-4 w-4 animate-spin" /> : <FileDown className="h-4 w-4" />}
            {exporting ? "导出中…" : "导出"}
          </Button>
        </div>
      </div>
    </Modal>
  );
}
