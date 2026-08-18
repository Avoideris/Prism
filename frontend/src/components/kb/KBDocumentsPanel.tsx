"use client";

import { useRef, useState } from "react";
import { Upload, Trash2, Loader2, FileText } from "lucide-react";
import { Button, Card, EmptyState } from "@/components/ui";
import { useKBDocuments, uploadKBDocument, deleteKBDocument } from "@/lib/hooks";

/** 知识库文档管理面板：上传 / 列出 / 删除 文档。

 * 选中某知识库后渲染。后端 knowledge.py 上传→向量化链路与本面板的三个 hook 已就绪，
 * 此前无前端入口，导致知识库无内容可检索——本组件闭合该环。
 */
export function KBDocumentsPanel({ kbId }: { kbId: number }) {
  const { data: docs, isLoading } = useKBDocuments(kbId);
  const fileRef = useRef<HTMLInputElement>(null);
  const [uploading, setUploading] = useState(false);

  async function handleUpload(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file) return;
    setUploading(true);
    try {
      await uploadKBDocument(kbId, file);
    } catch (err) {
      alert("上传失败:" + (err instanceof Error ? err.message : "未知错误"));
    } finally {
      setUploading(false);
      e.target.value = "";
    }
  }

  async function handleDelete(docId: number, name: string) {
    if (!confirm(`删除文档「${name}」及其切片？`)) return;
    try {
      await deleteKBDocument(kbId, docId);
    } catch {
      alert("删除失败");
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
              <button
                onClick={() => handleDelete(d.id, d.filename)}
                className="shrink-0 text-faint-foreground transition-colors hover:text-destructive"
                aria-label="删除"
              >
                <Trash2 className="h-3.5 w-3.5" />
              </button>
            </div>
          ))}
        </div>
      )}
    </Card>
  );
}
