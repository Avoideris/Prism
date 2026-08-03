"use client";

import { useRef, useState } from "react";
import { Download, FileArchive, Search, Trash2, Upload, Loader2, FileText } from "lucide-react";
import { PageHeader, Button, Card, EmptyState } from "@/components/ui";
import {
  useSkillArtifacts,
  deleteSkillArtifact,
  uploadSkillArtifact,
  downloadSkillArtifact,
} from "@/lib/hooks";

function humanSize(bytes: number) {
  if (!bytes) return "—";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(2)} MB`;
}

function iconFor(filename: string, contentType: string | null) {
  if (contentType?.includes("zip") || /\.(zip|tar|gz)$/i.test(filename))
    return <FileArchive className="h-4 w-4 text-muted-foreground" />;
  if (/\.(json|md|txt|csv|yml|yaml)$/i.test(filename))
    return <FileText className="h-4 w-4 text-warning" />;
  return <FileArchive className="h-4 w-4 text-muted-foreground" />;
}

/** Skills 产物库：管理 Skills 运行产物，支持上传/下载/删除 —— 对接后端真实 API。 */
export default function SkillsArtifactsPage() {
  const { data: artifacts, isLoading } = useSkillArtifacts();
  const [keyword, setKeyword] = useState("");
  const [downloadingId, setDownloadingId] = useState<number | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  async function handleUpload(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      await uploadSkillArtifact(file);
    } catch (e) {
      alert("上传失败：" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      e.target.value = "";
    }
  }

  async function handleDownload(id: number, filename: string) {
    setDownloadingId(id);
    try {
      await downloadSkillArtifact(id, filename);
    } catch (e) {
      alert("下载失败：" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setDownloadingId(null);
    }
  }

  async function handleDelete(id: number, filename: string) {
    if (!confirm(`删除产物「${filename}」？`)) return;
    try {
      await deleteSkillArtifact(id);
    } catch {
      alert("删除失败");
    }
  }

  const filtered = (artifacts ?? []).filter((a) =>
    keyword ? a.filename.toLowerCase().includes(keyword.toLowerCase()) : true
  );

  return (
    <div className="space-y-8">
      <PageHeader
        eyebrow="03 / AI"
        title="Skills 产物库"
        description="管理 Skills 生成的产物文件，支持上传/下载/删除"
        actions={
          <>
            <div className="relative">
              <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-faint-foreground" />
              <input
                value={keyword}
                onChange={(e) => setKeyword(e.target.value)}
                placeholder="搜索产物"
                className="h-9 w-52 rounded-md border border-input bg-card pl-9 pr-3 text-body text-foreground outline-none transition-colors placeholder:text-faint-foreground focus:border-ring focus:ring-2 focus:ring-ring/20"
              />
            </div>
            <Button variant="default" onClick={() => fileRef.current?.click()}>
              <Upload className="h-4 w-4" />
              上传产物
            </Button>
            <input ref={fileRef} type="file" className="hidden" onChange={handleUpload} />
          </>
        }
      />

      {isLoading ? (
        <div className="flex items-center justify-center py-20 text-muted-foreground">
          <Loader2 className="mr-2 h-5 w-5 animate-spin" />
          加载中…
        </div>
      ) : filtered.length === 0 ? (
        <EmptyState title="暂无产物，点击右上角上传或由 Skills 运行自动生成" />
      ) : (
        <Card className="overflow-hidden p-0">
          <div className="overflow-x-auto">
            <table className="w-full text-body">
              <thead>
                <tr className="border-b border-border text-left text-caption font-medium uppercase tracking-wide text-muted-foreground">
                  <th className="px-4 py-3">产物名称</th>
                  <th className="px-4 py-3">所属 Skill</th>
                  <th className="px-4 py-3">大小</th>
                  <th className="px-4 py-3">生成时间</th>
                  <th className="px-4 py-3 text-right">操作</th>
                </tr>
              </thead>
              <tbody>
                {filtered.map((a) => (
                  <tr
                    key={a.id}
                    className="border-b border-border/60 transition-colors last:border-0 hover:bg-muted/40"
                  >
                    <td className="px-4 py-3">
                      <span className="flex items-center gap-2.5 font-medium text-foreground">
                        {iconFor(a.filename, a.content_type)}
                        {a.filename}
                      </span>
                    </td>
                    <td className="px-4 py-3 text-muted-foreground">
                      {a.skill_id ? `skill#${a.skill_id}` : a.session_id ? `会话#${a.session_id}` : "—"}
                    </td>
                    <td className="px-4 py-3 tnum text-muted-foreground">{humanSize(a.size_bytes)}</td>
                    <td className="px-4 py-3 text-muted-foreground">{a.created_at ?? "—"}</td>
                    <td className="px-4 py-3 text-right">
                      <div className="flex items-center justify-end gap-3">
                        <button
                          onClick={() => handleDownload(a.id, a.filename)}
                          disabled={downloadingId === a.id}
                          className="text-muted-foreground transition-colors hover:text-foreground disabled:opacity-40"
                          title="下载"
                        >
                          {downloadingId === a.id ? (
                            <Loader2 className="h-4 w-4 animate-spin" />
                          ) : (
                            <Download className="h-4 w-4" />
                          )}
                        </button>
                        <button
                          onClick={() => handleDelete(a.id, a.filename)}
                          className="text-muted-foreground transition-colors hover:text-destructive"
                          title="删除"
                        >
                          <Trash2 className="h-4 w-4" />
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      )}
    </div>
  );
}
