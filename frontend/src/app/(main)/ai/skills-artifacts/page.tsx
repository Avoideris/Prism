"use client";

import { useEffect, useRef, useState } from "react";
import {
  Download,
  ExternalLink,
  FileArchive,
  Search,
  Trash2,
  Upload,
  Loader2,
  FileText,
  Eye,
  X,
} from "lucide-react";
import { PageHeader, Button, Card, EmptyState } from "@/components/ui";
import {
  useSkillArtifacts,
  deleteSkillArtifact,
  uploadSkillArtifact,
  downloadSkillArtifact,
  getSkillArtifact,
  getSkillArtifactBlob,
  type SkillArtifactItem,
  type SkillArtifactDetail,
} from "@/lib/hooks";

function humanSize(bytes: number) {
  if (!bytes) return "—";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(2)} MB`;
}

function humanDuration(durationMs: number | null | undefined) {
  if (durationMs == null) return "—";
  if (durationMs < 1000) return `${durationMs} ms`;
  if (durationMs < 60_000) return `${(durationMs / 1000).toFixed(1)} 秒`;
  const minutes = Math.floor(durationMs / 60_000);
  const seconds = Math.round((durationMs % 60_000) / 1000);
  return `${minutes} 分 ${seconds} 秒`;
}

function iconFor(filename: string, contentType: string | null) {
  if (contentType?.includes("zip") || /\.(zip|tar|gz)$/i.test(filename))
    return <FileArchive className="h-4 w-4 text-muted-foreground" />;
  if (/\.(json|md|txt|csv|yml|yaml|py|js|ts|sh|sql)$/i.test(filename))
    return <FileText className="h-4 w-4 text-warning" />;
  return <FileArchive className="h-4 w-4 text-muted-foreground" />;
}

const ARTIFACT_STORAGE_SHIM = `<script>
var __prismArtifactStorage = window.__prismArtifactStorage = (function () {
  var values = Object.create(null);
  return {
    getItem: function (key) {
      key = String(key);
      return Object.prototype.hasOwnProperty.call(values, key) ? values[key] : null;
    },
    setItem: function (key, value) {
      values[String(key)] = String(value);
    },
    removeItem: function (key) {
      delete values[String(key)];
    },
    clear: function () {
      values = Object.create(null);
    },
    key: function (index) {
      return Object.keys(values)[index] ?? null;
    },
    get length() {
      return Object.keys(values).length;
    }
  };
})();
</script>`;

function prepareHtmlArtifact(source: string) {
  const rewritten = source.replace(
    /(<script\b[^>]*>)([\s\S]*?)(<\/script\s*>)/gi,
    (scriptTag, openingTag: string, scriptBody: string, closingTag: string) => {
      if (/\bsrc\s*=/i.test(openingTag)) return scriptTag;

      const storageSafeBody = scriptBody
        .replace(
          /\b(?:window|globalThis|self)\s*\.\s*localStorage\b/g,
          "window.__prismArtifactStorage"
        )
        .replace(
          /(^|[^\w$.])localStorage\b/g,
          "$1__prismArtifactStorage"
        );
      return `${openingTag}${storageSafeBody}${closingTag}`;
    }
  );

  const firstScript = rewritten.search(/<script\b/i);
  if (firstScript >= 0) {
    return `${rewritten.slice(0, firstScript)}${ARTIFACT_STORAGE_SHIM}${rewritten.slice(firstScript)}`;
  }

  const headEnd = rewritten.search(/<\/head\s*>/i);
  if (headEnd >= 0) {
    return `${rewritten.slice(0, headEnd)}${ARTIFACT_STORAGE_SHIM}${rewritten.slice(headEnd)}`;
  }

  return `${ARTIFACT_STORAGE_SHIM}${rewritten}`;
}

/** Skills 产物库：管理 Skills 运行产物，支持查看/上传/下载/删除 —— 对接后端真实 API。 */
export default function SkillsArtifactsPage() {
  const { data: artifacts, isLoading } = useSkillArtifacts();
  const [keyword, setKeyword] = useState("");
  const [downloadingId, setDownloadingId] = useState<number | null>(null);
  const [previewing, setPreviewing] = useState<SkillArtifactDetail | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);

  async function handleUpload(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      await uploadSkillArtifact(file);
    } catch (err) {
      alert("上传失败：" + (err instanceof Error ? err.message : "未知错误"));
    } finally {
      e.target.value = "";
    }
  }

  async function handleDownload(id: number, filename: string) {
    setDownloadingId(id);
    try {
      await downloadSkillArtifact(id, filename);
    } catch (err) {
      alert("下载失败：" + (err instanceof Error ? err.message : "未知错误"));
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

  async function handlePreview(a: SkillArtifactItem) {
    setPreviewLoading(true);
    try {
      const detail = await getSkillArtifact(a.id);
      setPreviewing(detail);
    } catch (err) {
      alert("查看失败：" + (err instanceof Error ? err.message : "未知错误"));
    } finally {
      setPreviewLoading(false);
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
        description="管理 Skills 运行生成的产物文件，支持查看 / 上传 / 下载 / 删除"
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
                    <td className="px-4 py-3">
                      <span className="flex items-center gap-2.5 font-medium text-foreground">
                        {iconFor(a.filename, a.content_type)}
                        {a.filename}
                      </span>
                    </td>
                    <td className="px-4 py-3 text-muted-foreground">
                      {a.skill_name ?? (a.skill_id ? `skill#${a.skill_id}` : a.session_id ? `会话#${a.session_id}` : "—")}
                    </td>
                    <td className="px-4 py-3">
                      <span
                        className={
                          a.source === "auto"
                            ? "inline-flex rounded bg-accent/10 px-2 py-0.5 text-caption font-medium text-accent"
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
                    <td className="px-4 py-3 text-muted-foreground">{a.created_at ?? "—"}</td>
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

      {previewing && (
        <PreviewModal detail={previewing} onClose={() => setPreviewing(null)} />
      )}
    </div>
  );
}

/** 产物预览弹窗：HTML 隔离渲染、图片展示、文本内联、二进制提示下载。 */
function PreviewModal({
  detail,
  onClose,
}: {
  detail: SkillArtifactDetail;
  onClose: () => void;
}) {
  const ct = detail.content_type || "";
  const isHtml = /html/i.test(ct) || /\.html?$/i.test(detail.filename);
  const [htmlUrl, setHtmlUrl] = useState<string | null>(null);
  const [htmlError, setHtmlError] = useState<string | null>(null);

  useEffect(() => {
    if (!isHtml) return;
    let active = true;
    let objectUrl: string | null = null;
    setHtmlUrl(null);
    setHtmlError(null);
    getSkillArtifactBlob(detail.id)
      .then(async (blob) => {
        if (!active) return;
        const source = await blob.text();
        if (!active) return;
        const htmlBlob = new Blob([prepareHtmlArtifact(source)], {
          type: "text/html;charset=utf-8",
        });
        objectUrl = URL.createObjectURL(htmlBlob);
        setHtmlUrl(objectUrl);
      })
      .catch(() => {
        if (active) setHtmlError("HTML 载入失败，请下载完整文件查看。");
      });
    return () => {
      active = false;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [detail.id, isHtml]);

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-6" onClick={onClose}>
      <div
        className={`flex w-full flex-col rounded-lg border border-border bg-background shadow-xl ${
          isHtml ? "h-[90vh] max-h-[90vh] max-w-6xl" : "max-h-[85vh] max-w-3xl"
        }`}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between border-b border-border px-5 py-3">
          <div className="flex items-center gap-2.5">
            <Eye className="h-4 w-4 text-muted-foreground" />
            <span className="font-medium text-foreground">{detail.filename}</span>
            <span className="text-caption text-muted-foreground">
              {humanSize(detail.size_bytes)} · {ct || "未知类型"} · 生成耗时 {humanDuration(detail.generation_duration_ms)}
            </span>
          </div>
          <button onClick={onClose} className="text-muted-foreground transition-colors hover:text-foreground">
            <X className="h-5 w-5" />
          </button>
        </div>
        <div className={isHtml ? "min-h-0 flex-1 overflow-hidden" : "overflow-auto p-5"}>
          {isHtml ? (
            htmlError ? (
              <div className="flex h-full min-h-[24rem] flex-col items-center justify-center gap-4 p-8 text-center text-muted-foreground">
                <p>{htmlError}</p>
                <Button onClick={() => downloadSkillArtifact(detail.id, detail.filename)}>
                  <Download className="h-4 w-4" /> 下载完整 HTML
                </Button>
              </div>
            ) : htmlUrl ? (
              <div className="relative h-full min-h-[24rem] bg-white">
                <iframe
                  title={`${detail.filename} HTML 预览`}
                  src={htmlUrl}
                  sandbox="allow-scripts allow-forms allow-popups"
                  referrerPolicy="no-referrer"
                  className="h-full min-h-[24rem] w-full border-0"
                />
                <button
                  type="button"
                  // 不能直接 window.open(blob:…)：那样产物会以顶层文档跑在本站源上，
                  // localStorage 里的 token、同源 fetch 全都对它开放。改成打开我们自己的
                  // 壳页 /artifact-viewer.html，产物仍待在 sandbox iframe 里。
                  onClick={() =>
                    window.open(
                      `/artifact-viewer.html?src=${encodeURIComponent(htmlUrl)}&name=${encodeURIComponent(detail.filename)}`,
                      "_blank",
                      "noopener,noreferrer",
                    )
                  }
                  title="新窗口打开（沙箱隔离）"
                  aria-label="新窗口打开"
                  className="absolute right-3 top-3 rounded-md border border-slate-200 bg-white/95 p-2 text-slate-600 shadow-sm transition-colors hover:text-slate-950"
                >
                  <ExternalLink className="h-4 w-4" />
                </button>
              </div>
            ) : (
              <div className="flex h-full min-h-[24rem] items-center justify-center gap-2 text-muted-foreground">
                <Loader2 className="h-5 w-5 animate-spin" /> 正在加载 HTML…
              </div>
            )
          ) : detail.content !== undefined ? (
            <>
              <pre className="whitespace-pre-wrap break-words rounded-md bg-muted/50 p-4 font-mono text-small text-foreground">
                {detail.content}
              </pre>
              {detail.truncated && (
                <p className="mt-3 text-caption text-muted-foreground">
                  内容已截断预览（仅前 {Math.round((detail.content?.length ?? 0) / 1024)} KB），完整内容请下载查看。
                </p>
              )}
            </>
          ) : detail.preview_url ? (
            <div className="flex justify-center">
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img
                src={detail.preview_url}
                alt={detail.filename}
                className="max-h-[70vh] max-w-full rounded-md object-contain"
              />
            </div>
          ) : (
            <div className="py-10 text-center text-muted-foreground">
              该产物为二进制文件，无法直接预览，请点击「下载」查看完整内容。
              <div className="mt-4">
                <Button
                  onClick={() => downloadSkillArtifact(detail.id, detail.filename)}
                >
                  <Download className="h-4 w-4" /> 下载
                </Button>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
