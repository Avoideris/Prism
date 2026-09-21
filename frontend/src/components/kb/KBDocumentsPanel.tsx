"use client";

import { useRef, useState } from "react";
import { Eye, Pencil, Upload, Trash2, Loader2, FileText } from "lucide-react";
import { Button, Card, EmptyState, Modal, Textarea } from "@/components/ui";
import { apiErrorMessage } from "@/lib/api";
import {
  useKBDocuments,
  uploadKBDocument,
  deleteKBDocument,
  getKBDocument,
  updateKBDocument,
} from "@/lib/hooks";

/** 知识库文档管理面板：上传 / 列出 / 查看 / 编辑 / 删除。
 *
 * 选中某知识库后渲染。查看走 GET 文档正文（磁盘原文优先，否则按切片拼接），
 * 编辑走 PATCH 重切并重向量化。PDF/DOCX 不会被纯文本覆盖。
 *
 * 上传返回里的 `notes` 必须显示（`[data-kb-parse-note]`）：那是后端唯一一次说
 * "这份 PDF/DOCX 没有解析库、按 UTF-8 直读了（可能乱码）"的机会。丢掉它，文档行
 * 只会显示绿色的「已向量化」，而检索出来的是二进制噪声——降级本身没错，不告诉人才错。
 */
export function KBDocumentsPanel({ kbId }: { kbId: number }) {
  const { data: docs, isLoading } = useKBDocuments(kbId);
  const fileRef = useRef<HTMLInputElement>(null);
  const [uploading, setUploading] = useState(false);
  const [parseNote, setParseNote] = useState<string | null>(null);
  const [open, setOpen] = useState(false);
  const [mode, setMode] = useState<"view" | "edit">("view");
  const [docId, setDocId] = useState<number | null>(null);
  const [filename, setFilename] = useState("");
  const [content, setContent] = useState("");
  const [source, setSource] = useState<string>("");
  const [loadingDoc, setLoadingDoc] = useState(false);
  const [saving, setSaving] = useState(false);

  async function handleUpload(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file) return;
    setUploading(true);
    setParseNote(null);
    try {
      const res = await uploadKBDocument(kbId, file);
      if (res.notes) setParseNote(`${file.name}：${res.notes}`);
    } catch (err) {
      alert("上传失败：" + apiErrorMessage(err, "未知错误"));
    } finally {
      setUploading(false);
      e.target.value = "";
    }
  }

  async function handleDelete(id: number, name: string) {
    if (!confirm(`删除文档「${name}」及其切片？`)) return;
    try {
      await deleteKBDocument(kbId, id);
      setParseNote(null);
    } catch {
      alert("删除失败");
    }
  }

  async function openDoc(id: number, nextMode: "view" | "edit") {
    setDocId(id);
    setMode(nextMode);
    setOpen(true);
    setLoadingDoc(true);
    setContent("");
    setFilename("");
    setSource("");
    try {
      const data = await getKBDocument(kbId, id);
      setFilename(data.filename);
      setContent(data.content ?? "");
      setSource(data.source);
    } catch (err) {
      setOpen(false);
      alert("打开文档失败：" + apiErrorMessage(err, "未知错误"));
    } finally {
      setLoadingDoc(false);
    }
  }

  async function handleSave() {
    if (docId == null) return;
    const text = content.trim();
    if (!text) {
      alert("文档内容不能为空");
      return;
    }
    setSaving(true);
    try {
      await updateKBDocument(kbId, docId, { content: text });
      setOpen(false);
    } catch (err) {
      alert("保存失败：" + apiErrorMessage(err, "未知错误"));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Card className="p-5">
      <div className="mb-3 flex items-center justify-between">
        <h2 className="text-h2 tracking-tight text-foreground">文档管理</h2>
        <div>
          <input ref={fileRef} type="file" className="hidden" onChange={handleUpload} />
          <Button size="sm" onClick={() => fileRef.current?.click()} disabled={uploading}>
            {uploading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Upload className="h-3.5 w-3.5" />}
            上传文档
          </Button>
        </div>
      </div>

      {parseNote ? (
        <p
          className="mb-3 rounded-md border border-warning/40 bg-warning/10 px-3 py-2 text-small text-warning"
          data-kb-parse-note
        >
          {parseNote}
        </p>
      ) : null}

      {isLoading ? (
        <div className="py-6 text-center text-small text-muted-foreground">
          <Loader2 className="mr-2 h-4 w-4 animate-spin" /> 加载中…
        </div>
      ) : !docs || docs.length === 0 ? (
        <EmptyState title="暂无文档，上传后将自动切片并向量化" />
      ) : (
        <div className="space-y-1.5">
          {docs.map((d) => (
            <div
              key={d.id}
              className="flex items-center justify-between gap-2 rounded-md border border-border px-3 py-2"
            >
              <div className="flex min-w-0 items-center gap-2">
                <FileText className="h-4 w-4 shrink-0 text-muted-foreground" />
                <span className="truncate text-small text-foreground" title={d.filename}>
                  {d.filename}
                </span>
                <span className="shrink-0 text-caption text-faint-foreground">
                  {d.chunk_count} 切片
                </span>
                <span
                  className={
                    "shrink-0 rounded px-1.5 py-0.5 text-caption " +
                    (d.status === "done"
                      ? "bg-success/10 text-success"
                      : d.status === "failed"
                        ? "bg-destructive/10 text-destructive"
                        : "bg-muted text-muted-foreground")
                  }
                >
                  {d.status === "done" ? "已向量化" : d.status === "failed" ? "失败" : d.status === "pending" ? "处理中" : d.status}
                </span>
              </div>
              <div className="flex shrink-0 items-center gap-2">
                <button
                  type="button"
                  onClick={() => openDoc(d.id, "view")}
                  className="text-faint-foreground transition-colors hover:text-foreground"
                  aria-label="查看"
                  title="查看"
                >
                  <Eye className="h-3.5 w-3.5" />
                </button>
                <button
                  type="button"
                  onClick={() => openDoc(d.id, "edit")}
                  className="text-faint-foreground transition-colors hover:text-foreground"
                  aria-label="编辑"
                  title="编辑"
                >
                  <Pencil className="h-3.5 w-3.5" />
                </button>
                <button
                  type="button"
                  onClick={() => handleDelete(d.id, d.filename)}
                  className="text-faint-foreground transition-colors hover:text-destructive"
                  aria-label="删除"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </button>
              </div>
            </div>
          ))}
        </div>
      )}

      <Modal
        open={open}
        onClose={() => !saving && setOpen(false)}
        title={mode === "edit" ? `编辑文档：${filename || "…"}` : `查看文档：${filename || "…"}`}
        width="max-w-2xl"
        footer={
          <>
            {mode === "view" ? (
              <>
                <Button variant="default" onClick={() => setOpen(false)}>
                  关闭
                </Button>
                <Button onClick={() => setMode("edit")} disabled={loadingDoc}>
                  编辑
                </Button>
              </>
            ) : (
              <>
                <Button variant="default" onClick={() => setOpen(false)} disabled={saving}>
                  取消
                </Button>
                <Button onClick={handleSave} disabled={saving || loadingDoc || !content.trim()}>
                  {saving ? "保存中…" : "保存"}
                </Button>
              </>
            )}
          </>
        }
      >
        {loadingDoc ? (
          <div className="py-8 text-center text-small text-muted-foreground">
            <Loader2 className="mr-2 inline h-4 w-4 animate-spin" /> 加载正文…
          </div>
        ) : (
          <div className="space-y-2">
            {source === "chunks" ? (
              <p className="text-caption text-faint-foreground">
                磁盘原文不可用，已按切片顺序拼接（相邻切片可能有重叠）。
              </p>
            ) : source === "empty" ? (
              <p className="text-caption text-warning">没有可显示的正文。</p>
            ) : null}
            <Textarea
              className="min-h-[280px] w-full font-mono text-small"
              rows={14}
              value={content}
              readOnly={mode === "view"}
              onChange={(e) => setContent(e.target.value)}
              placeholder="文档正文"
            />
          </div>
        )}
      </Modal>
    </Card>
  );
}
