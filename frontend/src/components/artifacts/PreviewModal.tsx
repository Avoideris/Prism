/** 产物预览的公共实现：Skills 产物库与 AI 对话共用同一套渲染，避免两处分叉。
 *
 * 从 app/(main)/ai/skills-artifacts/page.tsx 原样搬来，预览逻辑一行未改。
 */

import { useEffect, useState } from "react";
import { Download, ExternalLink, Loader2, Eye, X, AlertTriangle } from "lucide-react";
import { Button } from "@/components/ui";
import { XlsxPreview } from "./XlsxPreview";
import { XmindPreview } from "./XmindPreview";
import { docxPreviewSrcDoc } from "./renderers";
import { humanDuration, humanSize } from "@/lib/utils";

// 兼容旧引用：humanSize/humanDuration 单源在 lib/utils
export { humanDuration, humanSize };
import { isExcelFile } from "./xlsxParse";
import { isXmindFile } from "./xmindParse";
import { prepareHtmlArtifact } from "./htmlArtifact";
import {
  downloadSkillArtifact,
  getSkillArtifactBlob,
  type SkillArtifactDetail,
} from "@/lib/hooks";


/** 产物预览弹窗：HTML 隔离渲染、PDF/Excel/XMind/Word 在线预览、图片展示、文本内联、二进制提示下载。 */
export function PreviewModal({
  detail,
  onClose,
}: {
  detail: SkillArtifactDetail;
  onClose: () => void;
}) {
  const ct = detail.content_type || "";
  const isHtml = /html/i.test(ct) || /\.html?$/i.test(detail.filename);
  const isExcel = isExcelFile(detail.filename, ct);
  const isXmind = detail.kind === "xmind" || isXmindFile(detail.filename);
  const isPdf = detail.kind === "pdf" || /\.pdf$/i.test(detail.filename);
  const isDocx = detail.kind === "docx" || /\.docx$/i.test(detail.filename);
  const isWide = isHtml || isExcel || isXmind || isPdf || isDocx;
  const [htmlUrl, setHtmlUrl] = useState<string | null>(null);
  const [htmlError, setHtmlError] = useState<string | null>(null);
  const [binBytes, setBinBytes] = useState<Uint8Array | null>(null);
  const [binError, setBinError] = useState<string | null>(null);

  // Excel 与 XMind 都是 zip 容器，前端解析器要完整二进制；PDF 用 object URL 喂 <embed>。
  const needsBinary = isExcel || isXmind || isPdf;

  useEffect(() => {
    if (!needsBinary) return;
    let active = true;
    let objectUrl: string | null = null;
    setBinBytes(null);
    setBinError(null);
    setHtmlUrl(null);
    getSkillArtifactBlob(detail.id)
      .then(async (blob) => {
        if (!active) return;
        const buf = await blob.arrayBuffer();
        if (!active) return;
        setBinBytes(new Uint8Array(buf));
        if (isPdf) {
          objectUrl = URL.createObjectURL(new Blob([buf], { type: "application/pdf" }));
          setHtmlUrl(objectUrl);
        }
      })
      .catch(() => {
        if (active) setBinError("文件载入失败，请下载完整内容查看。");
      });
    return () => {
      active = false;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [detail.id, needsBinary, isPdf]);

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
          data-surface="overlay"
          className={`flex w-full flex-col rounded-lg border border-border bg-background shadow-xl ${
            isWide ? "h-[90vh] max-h-[90vh] max-w-6xl" : "max-h-[85vh] max-w-3xl"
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
          <button data-ui-control="button" onClick={onClose} className="text-muted-foreground transition-colors hover:text-foreground">
            <X className="h-5 w-5" />
          </button>
        </div>
        <div className={isWide ? "min-h-0 flex-1 overflow-hidden" : "overflow-auto p-5"}>
          {isPdf ? (
            htmlError ? (
              <PreviewFallback message={htmlError} detail={detail} label="下载完整 PDF" />
            ) : htmlUrl ? (
              <embed
                title={`${detail.filename} PDF 预览`}
                src={htmlUrl}
                type="application/pdf"
                className="h-full min-h-[24rem] w-full"
              />
            ) : (
              <div className="flex h-full min-h-[24rem] items-center justify-center gap-2 text-muted-foreground">
                <Loader2 className="h-5 w-5 animate-spin" /> 正在加载 PDF…
              </div>
            )
          ) : isDocx ? (
            detail.content_html ? (
              <div className="mx-auto h-full max-w-4xl overflow-auto bg-white p-6 shadow-sm">
                {/* content_html 由后端从 docx 抽取并做 HTML 转义，沙箱 iframe 再兜一道 */}
                <iframe
                  title={`${detail.filename} Word 预览`}
                  sandbox=""
                  srcDoc={docxPreviewSrcDoc(detail.content_html)}
                  className="min-h-[24rem] w-full border-0"
                />
              </div>
            ) : (
              <PreviewFallback message="Word 内容抽取失败，请下载查看。" detail={detail} label="下载完整 Word" />
            )
          ) : isExcel ? (
            binError ? (
              <PreviewFallback message={binError} detail={detail} label="下载完整 Excel" />
            ) : binBytes ? (
              <XlsxPreview bytes={binBytes} onDownload={() => downloadSkillArtifact(detail.id, detail.filename)} />
            ) : (
              <div className="flex h-full min-h-[24rem] items-center justify-center gap-2 text-muted-foreground">
                <Loader2 className="h-5 w-5 animate-spin" /> 正在解析 Excel…
              </div>
            )
          ) : isXmind ? (
            binError ? (
              <PreviewFallback message={binError} detail={detail} label="下载完整 XMind" />
            ) : binBytes ? (
              <XmindPreview bytes={binBytes} onDownload={() => downloadSkillArtifact(detail.id, detail.filename)} />
            ) : (
              <div className="flex h-full min-h-[24rem] items-center justify-center gap-2 text-muted-foreground">
                <Loader2 className="h-5 w-5 animate-spin" /> 正在解析 XMind…
              </div>
            )
          ) : isHtml ? (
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
                <button data-ui-control="button"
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

/** 二进制预览解析/载入失败时的统一降级：给明话 + 下载出路。 */
function PreviewFallback({
  message,
  detail,
  label,
}: {
  message: string;
  detail: SkillArtifactDetail;
  label: string;
}) {
  return (
    <div className="flex h-full min-h-[24rem] flex-col items-center justify-center gap-4 p-8 text-center text-muted-foreground">
      <AlertTriangle className="h-8 w-8 text-amber-500" />
      <p>{message}</p>
      <Button onClick={() => downloadSkillArtifact(detail.id, detail.filename)}>
        <Download className="h-4 w-4" /> {label}
      </Button>
    </div>
  );
}
