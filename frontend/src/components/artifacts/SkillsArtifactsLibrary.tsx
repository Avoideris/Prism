"use client";

import { useBulkSelection, BulkToolbar, BulkCheckbox } from "@/components/ui/BulkActions";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import {
  Download,
  FileArchive,
  Search,
  Trash2,
  Upload,
  Loader2,
  FileText,
  Eye,
  X,
} from "lucide-react";
import { PageHeader, Button, Card, EmptyState, Modal } from "@/components/ui";
import {
  humanSize,
  humanDuration,
} from "@/components/artifacts/PreviewModal";
import { DocumentWorkspace } from "@/components/artifacts/DocumentWorkspace";
import {
  useSkillArtifacts,
  deleteSkillArtifact,
  uploadSkillArtifact,
  downloadSkillArtifact,
  getSkillArtifact,
  type SkillArtifactItem,
  type SkillArtifactDetail,
} from "@/lib/hooks";
import { formatDateTime } from "@/lib/utils";
import { error as toastError } from "@/lib/toast";

function iconFor(filename: string, contentType: string | null) {
  if (contentType?.includes("zip") || /\.(zip|tar|gz)$/i.test(filename))
    return <FileArchive className="h-4 w-4 text-muted-foreground" />;
  if (/\.(json|md|txt|csv|yml|yaml|py|js|ts|sh|sql)$/i.test(filename))
    return <FileText className="h-4 w-4 text-warning" />;
  return <FileArchive className="h-4 w-4 text-muted-foreground" />;
}

/** Skills 产物库：管理 Skills 运行产物，支持查看/上传/下载/删除 —— 对接后端真实 API。 */
export function SkillsArtifactsLibrary({
  mode = "page",
  onClose = () => {},
}: {
  mode?: "page" | "dialog";
  onClose?: () => void;
}) {
  const router = useRouter();
  const { data: artifacts, isLoading } = useSkillArtifacts();
  const [keyword, setKeyword] = useState("");
  const [downloadingId, setDownloadingId] = useState<number | null>(null);
  const [previewing, setPreviewing] = useState<SkillArtifactDetail | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  /** 待确认删除的那一条（null = 确认框关着） */
  const [deleting, setDeleting] = useState<SkillArtifactItem | null>(null);
  /** 正在删哪一种：record = 只删记录，both = 连源文件一起 */
  const [deleteBusy, setDeleteBusy] = useState<"record" | "both" | null>(null);
  /** 删完的回执文案。两个分支的结果不同，不说清楚人就不知道源文件还在不在。 */
  const [notice, setNotice] = useState<string | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  // 回执自己退场：留着不走会一直占着表格上方那条，而它只对刚做完的那次删除有意义。
  useEffect(() => {
    if (!notice) return;
    const timer = setTimeout(() => setNotice(null), 8000);
    return () => clearTimeout(timer);
  }, [notice]);

  async function handleUpload(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      await uploadSkillArtifact(file);
    } catch (err) {
      toastError("上传失败：" + (err instanceof Error ? err.message : "未知错误"));
    } finally {
      e.target.value = "";
    }
  }

  async function handleDownload(id: number, filename: string) {
    setDownloadingId(id);
    try {
      await downloadSkillArtifact(id, filename);
    } catch (err) {
      toastError("下载失败：" + (err instanceof Error ? err.message : "未知错误"));
    } finally {
      setDownloadingId(null);
    }
  }

  /**
   * 删除只负责把确认框叫出来。**刻意不用 `confirm()`**：原生 confirm 只有确定/取消两个格子，
   * 装不下「记录和源文件是两件事」这个选择，而这里问的恰恰是那件事。
   */
  async function confirmDelete(withFile: boolean) {
    if (!deleting) return;
    setDeleteBusy(withFile ? "both" : "record");
    try {
      // 后端回的 message 已经写明了到底发生了什么（源文件删了/留了/本来就不在），
      // 直接原样展示——前端另写一套文案，两边就会在"删文件失败"那种边角情形上漂开。
      const res = await deleteSkillArtifact(deleting.id, withFile);
      invalidateArtifactPreview(deleting.id);
      if (artifactViewRef.current.previewing?.id === deleting.id) setPreviewing(null);
      setNotice(res.message);
      setDeleting(null);
    } catch (err) {
      toastError("删除失败：" + (err instanceof Error ? err.message : "未知错误"));
    } finally {
      setDeleteBusy(null);
    }
  }

  const previewRequestRef = useRef({ generation: 0, key: null as number | null });
  const deletedArtifactIds = useRef(new Set<number>());
  function invalidateArtifactPreview(id: number) {
    deletedArtifactIds.current.add(id);
    if (previewRequestRef.current.key === id) { previewRequestRef.current.generation++; previewRequestRef.current.key = null; setPreviewLoading(false); }
  }
  async function handlePreview(a: SkillArtifactItem) {
    if (deletedArtifactIds.current.has(a.id)) return;
    const generation = ++previewRequestRef.current.generation; previewRequestRef.current.key = a.id;
    setPreviewLoading(true);
    try {
      const detail = await getSkillArtifact(a.id);
      if (generation === previewRequestRef.current.generation && !deletedArtifactIds.current.has(a.id)) setPreviewing(detail);
    } catch (err) {
      if (generation === previewRequestRef.current.generation) toastError("查看失败：" + (err instanceof Error ? err.message : "未知错误"));
    } finally {
      if (generation === previewRequestRef.current.generation) { previewRequestRef.current.key = null; setPreviewLoading(false); }
    }
  }

  function continueEditing(id: number) {
    setPreviewing(null);
    router.push(`/ai/chat?continueArtifact=${id}`);
  }

  const filtered = (artifacts ?? []).filter((a) =>
    keyword ? a.filename.toLowerCase().includes(keyword.toLowerCase()) : true
  );

  const bulk = useBulkSelection(filtered, `skill-artifacts:${keyword}`);
  const artifactViewRef = useRef({ previewing, deleting }); artifactViewRef.current = { previewing, deleting };
  async function finishBulkArtifactDelete(a: SkillArtifactItem, withFile: boolean) {
    const res = withFile ? await deleteSkillArtifact(a.id, true) : await deleteSkillArtifact(a.id, false);
    invalidateArtifactPreview(a.id);
    if (artifactViewRef.current.previewing?.id === a.id) setPreviewing(null);
    if (artifactViewRef.current.deleting?.id === a.id) setDeleting(null);
    setNotice(res.message);
    return res;
  }
  const libraryContent = (
    <div className={mode === "dialog" ? "flex min-h-0 flex-1 flex-col gap-4 overflow-hidden" : "space-y-8"}>
      <PageHeader
        eyebrow="03 / AI"
        title="AI 产物"
        description="集中查看对话导出、Skill 运行和人工上传的 AI 文件"
        actions={
          <>
            <div className="relative">
              <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-faint-foreground" />
              <input
                data-ui-control="field"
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

      <BulkToolbar selection={bulk} actions={[
        { label: "批量仅删除记录", danger: true, confirm: "仅删除所选产物的数据库记录？源文件将保留在磁盘，不会删除。", run: (a) => finishBulkArtifactDelete(a, false) },
        { label: "批量删除记录及源文件", danger: true, confirm: "删除所选产物记录及源文件？磁盘文件会被永久删除，无法恢复；源文件不存在的产物只删除记录。", run: (a) => finishBulkArtifactDelete(a, true) },
      ]} />
      {notice && (
        <div
          role="status"
          data-artifact-notice
          className="flex items-start justify-between gap-3 rounded-md border border-border bg-muted/50 px-4 py-2.5 text-small text-foreground"
        >
          <span>{notice}</span>
          <button
            onClick={() => setNotice(null)}
            aria-label="关闭提示"
            className="shrink-0 text-muted-foreground transition-colors hover:text-foreground"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
      )}

      <div className={mode === "dialog" ? "min-h-0 flex-1 overflow-auto" : ""}>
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
                  <th className="px-4 py-3">选择</th>
                  <th className="px-4 py-3">产物名称</th>
                  <th className="px-4 py-3">关联来源</th>
                  <th className="px-4 py-3">来源</th>
                  <th className="px-4 py-3">大小</th>
                  <th className="px-4 py-3">生成耗时</th>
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
                    <td className="px-4 py-3"><BulkCheckbox checked={bulk.selected.has(a.id)} onChange={() => bulk.toggle(a.id)} label={"选择" + a.filename} disabled={bulk.busy} /></td>
                    <td className="px-4 py-3">
                      <span className="flex items-center gap-2.5 font-medium text-foreground">
                        {iconFor(a.filename, a.content_type)}
                        {a.filename}
                      </span>
                    </td>
                    <td className="px-4 py-3 text-muted-foreground">
                      {a.skill_name ?? (a.skill_id ? `Skill #${a.skill_id}` : a.session_id ? `对话 #${a.session_id}` : "人工上传")}
                    </td>
                    <td className="px-4 py-3">
                      <span
                        className={
                          a.source === "auto"
                            ? "inline-flex rounded bg-accent/10 px-2 py-0.5 text-caption font-medium text-foreground"
                            : "inline-flex rounded bg-muted px-2 py-0.5 text-caption font-medium text-muted-foreground"
                        }
                      >
                        {a.source === "auto" ? "Skill 运行" : "人工上传"}
                      </span>
                    </td>
                    <td className="px-4 py-3 tnum text-muted-foreground">{humanSize(a.size_bytes)}</td>
                    <td className="px-4 py-3 tnum text-muted-foreground">
                      {humanDuration(a.generation_duration_ms)}
                    </td>
                    <td className="px-4 py-3 text-muted-foreground">{formatDateTime(a.created_at)}</td>
                    <td className="px-4 py-3 text-right">
                      <div className="flex items-center justify-end gap-3">
                        <button
                          onClick={() => handlePreview(a)}
                          disabled={previewLoading}
                          className="text-muted-foreground transition-colors hover:text-foreground disabled:opacity-40"
                          title="查看"
                        >
                          {previewLoading ? (
                            <Loader2 className="h-4 w-4 animate-spin" />
                          ) : (
                            <Eye className="h-4 w-4" />
                          )}
                        </button>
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
                          onClick={() => setDeleting(a)}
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

      {deleting && (
        <Modal
          open
          // 删除请求在飞的时候不许关：点了「同时删除源文件」再关掉窗口，人就看不到
          // 那条写着源文件到底删没删的回执了。
          onClose={() => deleteBusy === null && setDeleting(null)}
          title="删除产物"
          width="max-w-md"
          footer={
            <>
              <Button
                variant="default"
                onClick={() => setDeleting(null)}
                disabled={deleteBusy !== null}
              >
                取消
              </Button>
              {deleting.file_exists ? (
                <>
                  <Button
                    variant="default"
                    onClick={() => confirmDelete(false)}
                    disabled={deleteBusy !== null}
                  >
                    {deleteBusy === "record" && (
                      <Loader2 className="h-4 w-4 animate-spin" />
                    )}
                    仅删除记录
                  </Button>
                  <Button
                    variant="danger"
                    onClick={() => confirmDelete(true)}
                    disabled={deleteBusy !== null}
                  >
                    {deleteBusy === "both" ? (
                      <Loader2 className="h-4 w-4 animate-spin" />
                    ) : (
                      <Trash2 className="h-4 w-4" />
                    )}
                    同时删除源文件
                  </Button>
                </>
              ) : (
                /* 源文件已经不在磁盘上：这时候还摆两个按钮就是让人在一个假选择上纠结 */
                <Button
                  variant="danger"
                  onClick={() => confirmDelete(false)}
                  disabled={deleteBusy !== null}
                >
                  {deleteBusy !== null ? (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  ) : (
                    <Trash2 className="h-4 w-4" />
                  )}
                  删除记录
                </Button>
              )}
            </>
          }
        >
          <div className="space-y-3">
            <p className="text-body text-foreground">
              确定删除产物「
              <span className="font-medium">{deleting.filename}</span>」（
              {humanSize(deleting.size_bytes)}）？
            </p>
            {deleting.file_exists ? (
              <p className="text-small text-muted-foreground">
                产物库里的<strong className="font-medium text-foreground">记录</strong>和服务器磁盘上的
                <strong className="font-medium text-foreground">源文件</strong>是两份东西：
                选「仅删除记录」，源文件会留在服务器的产物目录里（之后只能手工清理）；
                选「同时删除源文件」，两份一起消失，<strong className="font-medium text-foreground">不可恢复</strong>。
              </p>
            ) : (
              <p className="text-small text-muted-foreground">
                磁盘上已经找不到这个产物的源文件了（早先被清理过，或产物目录被搬走），
                所以这次只会删掉库里的记录，没有「源文件一起删」这个选项。
              </p>
            )}
          </div>
        </Modal>
      )}

      {previewing && (
        <DocumentWorkspace detail={previewing} onClose={() => setPreviewing(null)} onContinue={continueEditing} />
      )}
    </div>
  );
  return mode === "dialog" ? (
    <Modal open title="Skills 产物" width="max-w-7xl" fill onClose={onClose}>
      {libraryContent}
    </Modal>
  ) : libraryContent;
}
