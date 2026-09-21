"use client";

/**
 * 产物预览渲染器（共享）：xlsx / xmind / pdf / docx(html) 的**展示体**，
 * 供两个消费方使用——Skills 产物库的 PreviewModal 与聊天导出弹框的
 * ExportPreviewDialog。此前两处各自实现，docx 的内联样式与 PDF object URL
 * 生命周期已经各写一份并开始漂移（padding 8px vs 10px），这里收成单源。
 *
 * 渲染器是"数据进、JSX 出"的纯展示层：bytes/HTML 字符串怎么来（落库文件、
 * 试转换、前端现造）与它无关。
 */
import { useEffect, useRef, useState } from "react";
import { XlsxPreview } from "./XlsxPreview";
import { XmindPreview } from "./XmindPreview";

/** base64 → 字节。导出预览端点回的是 base64，产物库走 blob.arrayBuffer()——两条路在此汇合。 */
export function base64ToBytes(b64: string): Uint8Array {
  const bin = atob(b64);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

/** PDF 预览的 object URL 生命周期钩子：bytes 进、URL 出，卸载自动 revoke。 */
export function usePdfObjectUrl(bytes: Uint8Array | null, mime = "application/pdf"): string | null {
  const [url, setUrl] = useState<string | null>(null);
  const prevRef = useRef<string | null>(null);
  useEffect(() => {
    if (!bytes) {
      setUrl(null);
      return;
    }
    // TS 严格 lib 下 Uint8Array 不是 BlobPart（buffer 可能是 SharedArrayBuffer），
    // 复制一份纯 ArrayBuffer 再包 Blob。
    const ab = new ArrayBuffer(bytes.byteLength);
    new Uint8Array(ab).set(bytes);
    const objectUrl = URL.createObjectURL(new Blob([ab], { type: mime }));
    prevRef.current = objectUrl;
    setUrl(objectUrl);
    return () => {
      if (prevRef.current) {
        URL.revokeObjectURL(prevRef.current);
        prevRef.current = null;
      }
    };
  }, [bytes, mime]);
  return url;
}

/** docx 预览的统一外壳：段落/表格样式只写这一份（此前两处漂移的根源）。 */
export function docxPreviewSrcDoc(html: string): string {
  return `<html><head><meta charset="utf-8"><style>`
    + `body{font-family:system-ui,-apple-system,'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif;`
    + `color:#1f2328;line-height:1.65;padding:10px}`
    + `table{width:100%;border-collapse:collapse}`
    + `td,th{border:1px solid #d0d7de;padding:5px 8px;font-size:13px;white-space:pre-wrap;vertical-align:top}`
    + `th{background:#ddebf7}h1,h2,h3,h4,h5,h6{margin:.6em 0 .3em}p{margin:.4em 0;white-space:pre-wrap}`
    + `</style></head><body>${html}</body></html>`;
}

/** docx 沙箱 iframe（两个消费方同款容器）。 */
export function DocxPreviewFrame({ html, filename }: { html: string; filename?: string }) {
  return (
    <div className="mx-auto h-full max-w-4xl overflow-auto bg-white p-6 shadow-sm">
      {/* html 由后端从 docx 抽取并做过转义，sandbox iframe 再兜一道 */}
      <iframe
        title={`${filename ?? "Word"} 预览`}
        sandbox=""
        srcDoc={docxPreviewSrcDoc(html)}
        className="min-h-[24rem] w-full border-0"
      />
    </div>
  );
}

/** 共享渲染器的输入：二进制类给 bytes，docx 给 html。 */
export interface ArtifactPreviewInput {
  kind: "xlsx" | "xmind" | "pdf" | "docx";
  bytes?: Uint8Array | null;
  html?: string | null;
  mime?: string | null;
  filename?: string;
  onDownload?: () => void;
}

/** 按格式渲染预览体（不含加载/错误外壳——那是各弹框自己的状态语义）。 */
export function ArtifactPreviewBody({ kind, bytes, html, mime, filename, onDownload }: ArtifactPreviewInput) {
  const pdfUrl = usePdfObjectUrl(kind === "pdf" ? bytes ?? null : null, mime ?? "application/pdf");
  switch (kind) {
    case "xlsx":
      return bytes ? <XlsxPreview bytes={bytes} onDownload={onDownload} /> : null;
    case "xmind":
      return bytes ? <XmindPreview bytes={bytes} onDownload={onDownload} /> : null;
    case "pdf":
      return pdfUrl ? (
        <embed title={`${filename ?? "PDF"} 预览`} src={pdfUrl} type="application/pdf" className="h-full w-full" />
      ) : null;
    case "docx":
      return html ? <DocxPreviewFrame html={html} filename={filename} /> : null;
    default:
      return null;
  }
}
