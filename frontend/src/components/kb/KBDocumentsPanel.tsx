"use client";

import { useBulkSelection, BulkToolbar, BulkCheckbox } from "@/components/ui/BulkActions";
import { useEffect, useRef, useState } from "react";
import dynamic from "next/dynamic";
import type { JSONContent } from "@tiptap/react";
import type { WorkbookJson } from "@/lib/kb/sheetUniver";
import {
  Eye,
  Pencil,
  Upload,
  FolderUp,
  Trash2,
  Loader2,
  FileText,
  FileType2,
  Sheet,
  Plus,
  RefreshCw,
  Download,
  ChevronDown,
} from "lucide-react";
import { Button, Card, EmptyState, Modal, Pagination, Textarea } from "@/components/ui";
import { apiErrorMessage } from "@/lib/api";
import { DEFAULT_PAGE_SIZE } from "@/lib/swr";
import { error as toastError } from "@/lib/toast";
import {
  useKBDocuments,
  uploadKBDocument,
  deleteKBDocument,
  getKBDocument,
  updateKBDocument,
  createKBDocument,
  reindexKBDocument,
  getKBDocumentContent,
  saveKBDocumentContent,
  importDocxDocument,
  exportKBDocumentDocx,
  importXlsxDocument,
  exportKBDocumentXlsx,
  type KBDocumentItem,
  type KBDocumentAuthoring,
} from "@/lib/hooks";

/** doc_type → 图标：一眼区分 Markdown / Word / Excel / 纯文本。 */
function DocTypeIcon({ docType }: { docType: KBDocumentItem["doc_type"] }) {
  if (docType === "xlsx") return <Sheet className="h-4 w-4 shrink-0 text-success" />;
  if (docType === "docx") return <FileType2 className="h-4 w-4 shrink-0 text-info" />;
  if (docType === "md") return <FileText className="h-4 w-4 shrink-0 text-accent-foreground" />;
  return <FileText className="h-4 w-4 shrink-0 text-muted-foreground" />;
}

/** 索引新鲜度徽标：stale/failed 必须显式可见——不能让检索「悄悄跟不上」。 */
function IndexStatusBadge({ status }: { status: KBDocumentItem["index_status"] }) {
  if (!status || status === "fresh") return null;
  const cls =
    status === "failed"
      ? "bg-destructive/10 text-destructive"
      : "bg-warning/10 text-warning";
  const label = status === "failed" ? "索引失败" : "索引待更新";
  return <span className={"shrink-0 rounded px-1.5 py-0.5 text-caption " + cls}>{label}</span>;
}

const NEW_DOC_TYPES: { type: "md" | "docx" | "xlsx"; label: string }[] = [
  { type: "md", label: "Markdown 文档" },
  { type: "docx", label: "Word 文档" },
  { type: "xlsx", label: "Excel 表格" },
];

/** Markdown 编辑器懒加载：ProseMirror 命中 window，必须 ssr:false。 */
const MarkdownEditor = dynamic(() => import("./editor/MarkdownEditor"), {
  ssr: false,
  loading: () => (
    <div className="min-h-[360px] rounded-md border border-border p-4 text-small text-muted-foreground">
      编辑器加载中…
    </div>
  ),
});

/** Excel 表格编辑器懒加载：Univer 构造期命中 window，必须 ssr:false。 */
const SheetEditor = dynamic(() => import("./editor/SheetEditor"), {
  ssr: false,
  loading: () => (
    <div className="min-h-[480px] rounded-md border border-border p-4 text-small text-muted-foreground">
      表格编辑器加载中…
    </div>
  ),
});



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
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(DEFAULT_PAGE_SIZE);
  const { data: pageData, isLoading } = useKBDocuments(kbId, page, pageSize);
  const docs = pageData?.items;
  useEffect(() => { setPage(1); }, [kbId]);
  useEffect(() => {
    if (pageData && page > Math.max(1, pageData.pages)) setPage(Math.max(1, pageData.pages));
  }, [page, pageData]);
  const fileRef = useRef<HTMLInputElement>(null);
  const folderRef = useRef<HTMLInputElement | null>(null);
  const docxInputRef = useRef<HTMLInputElement>(null);
  const xlsxInputRef = useRef<HTMLInputElement>(null);
  const [uploading, setUploading] = useState(false);
  const [parseNote, setParseNote] = useState<string | null>(null);
  const [folderProgress, setFolderProgress] = useState<{ done: number; total: number } | null>(null);
  const [folderReport, setFolderReport] = useState<string | null>(null);
  const [uploadNotice, setUploadNotice] = useState<string | null>(null);
  const [open, setOpen] = useState(false);
  const [mode, setMode] = useState<"view" | "edit">("view");
  const [docId, setDocId] = useState<number | null>(null);
  const [filename, setFilename] = useState("");
  const [content, setContent] = useState("");
  const [source, setSource] = useState<string>("");
  const [loadingDoc, setLoadingDoc] = useState(false);
  const [saving, setSaving] = useState(false);
  const [newMenuOpen, setNewMenuOpen] = useState(false);
  const [creating, setCreating] = useState(false);
  const [reindexingId, setReindexingId] = useState<number | null>(null);

  // —— 在线编辑（Markdown / Notion 编辑器，content_json 真相源）——
  const [authoringOpen, setAuthoringOpen] = useState(false);
  const [authoring, setAuthoring] = useState<KBDocumentAuthoring | null>(null);
  const [authoringDoc, setAuthoringDoc] = useState<JSONContent | null>(null);
  // xlsx 走 Univer，正文形状是 WorkbookJson（与 PM JSON 不同），单独存。
  const [authoringWorkbook, setAuthoringWorkbook] = useState<WorkbookJson | null>(null);
  const [authoringLoading, setAuthoringLoading] = useState(false);
  const [authoringSaving, setAuthoringSaving] = useState(false);
  const [authoringErr, setAuthoringErr] = useState<string | null>(null);
  const [importingDocx, setImportingDocx] = useState(false);
  const [importingXlsx, setImportingXlsx] = useState(false);
  const [exportingId, setExportingId] = useState<number | null>(null);


  async function handleCreate(docType: "md" | "docx" | "xlsx") {
    setNewMenuOpen(false);
    setCreating(true);
    setParseNote(null);
    try {
      const created = await createKBDocument(kbId, docType);
      // md/docx 走 TipTap 编辑器；xlsx 走 Univer 表格编辑器。
      await openAuthoring(created.id);
    } catch (err) {
      toastError("新建失败：" + apiErrorMessage(err, "未知错误"));
    } finally {
      setCreating(false);
    }
  }

  const authoringRequestRef = useRef({ generation: 0, key: null as string | null });
  const docRequestRef = useRef({ generation: 0, key: null as string | null });
  const deletedDocumentIds = useRef(new Set<string>());
  function invalidateDocumentLoads(id: number) {
    const key = `${kbId}:${id}`; deletedDocumentIds.current.add(key);
    if (authoringRequestRef.current.key === key) { authoringRequestRef.current.generation++; authoringRequestRef.current.key = null; setAuthoringLoading(false); if (documentViewRef.current.kbId === kbId) { setAuthoringOpen(false); setAuthoring(null); } }
    if (docRequestRef.current.key === key) { docRequestRef.current.generation++; docRequestRef.current.key = null; setLoadingDoc(false); if (documentViewRef.current.kbId === kbId) { setOpen(false); setDocId(null); } }
  }

  /** 打开在线编辑器：拉结构化正文（content_json 真相源）。 */
  async function openAuthoring(id: number) {
    const key = `${kbId}:${id}`; if (deletedDocumentIds.current.has(key)) return;
    const generation = ++authoringRequestRef.current.generation; authoringRequestRef.current.key = key;
    setAuthoringOpen(true);
    setAuthoringLoading(true);
    setAuthoring(null);
    setAuthoringDoc(null);
    setAuthoringWorkbook(null);
    setAuthoringErr(null);
    try {
      const data = await getKBDocumentContent(id);
      if (generation !== authoringRequestRef.current.generation || documentViewRef.current.kbId !== kbId || deletedDocumentIds.current.has(key)) return;
      setAuthoring(data);
      if (data.doc_type === "xlsx") {
        setAuthoringWorkbook((data.content_json as WorkbookJson | null) ?? null);
      } else {
        setAuthoringDoc((data.content_json as JSONContent | null) ?? null);
      }
    } catch (err) {
      if (generation !== authoringRequestRef.current.generation || documentViewRef.current.kbId !== kbId || deletedDocumentIds.current.has(key)) return;
      setAuthoringOpen(false);
      toastError("打开编辑器失败：" + apiErrorMessage(err, "未知错误"));
    } finally {
      if (generation === authoringRequestRef.current.generation) { authoringRequestRef.current.key = null; setAuthoringLoading(false); }
    }
  }

  /** 保存：乐观锁 base_version → 成功后重新索引让检索跟上。409 提示刷新。 */
  async function handleAuthoringSave() {
    if (!authoring) return;
    // xlsx 存 WorkbookJson，md/docx 存 PM JSON；取对应真相源。
    const payload = authoring.doc_type === "xlsx" ? authoringWorkbook : authoringDoc;
    if (!payload) return;
    setAuthoringSaving(true);
    setAuthoringErr(null);
    try {
      const saved = await saveKBDocumentContent(authoring.id, payload, authoring.content_version);
      // 保存成功后同步基线版本，允许连续保存；并重切片 + 向量化。
      setAuthoring({ ...authoring, content_version: saved.content_version, index_status: saved.index_status });
      await reindexKBDocument(kbId, authoring.id);
      setAuthoringOpen(false);
    } catch (err) {
      const msg = apiErrorMessage(err, "未知错误");
      // 乐观锁冲突：别用 alert 吞掉，留在面板上提示刷新。
      setAuthoringErr(
        msg.includes("409") || msg.includes("冲突") || msg.includes("version")
          ? "正文已被其他人修改，请关闭后重新打开再编辑（避免覆盖对方改动）。"
          : "保存失败：" + msg
      );
    } finally {
      setAuthoringSaving(false);
    }
  }


  async function handleReindex(id: number) {
    setReindexingId(id);
    try {
      await reindexKBDocument(kbId, id);
    } catch (err) {
      toastError("重新索引失败：" + apiErrorMessage(err, "未知错误"));
    } finally {
      setReindexingId(null);
    }
  }


  async function handleUpload(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file) return;
    setUploading(true);
    setParseNote(null);
    setFolderReport(null);
    setUploadNotice(null);
    try {
      await uploadKBDocument(kbId, file);
      setUploadNotice(`${file.name} 已接收，服务器将继续后台解析和建索引。现在可以关闭页面。`);
    } catch (err) {
      toastError("上传失败：" + apiErrorMessage(err, "未知错误"));
    } finally {
      setUploading(false);
      e.target.value = "";
    }
  }

  async function handleFolderUpload(e: React.ChangeEvent<HTMLInputElement>) {
    const files = Array.from(e.target.files ?? []);
    if (!files.length) return;
    setUploading(true);
    setParseNote(null);
    setFolderReport(null);
    setUploadNotice(null);
    setFolderProgress({ done: 0, total: files.length });
    const failures: string[] = [];
    let accepted = 0;
    try {
      for (const [index, file] of files.entries()) {
        try {
          await uploadKBDocument(kbId, file);
          accepted++;
        } catch (err) {
          failures.push(`${file.webkitRelativePath || file.name}: ${apiErrorMessage(err, "上传失败")}`);
        }
        setFolderProgress({ done: index + 1, total: files.length });
      }
      setFolderReport(`文件传输已结束：服务器已接收 ${accepted} 个，传输失败 ${failures.length} 个。已接收的文件将在后台解析和建索引，现在可以关闭页面。${failures.length ? ` 失败文件：${failures.slice(0, 3).join("；").slice(0, 500)}${failures.length > 3 ? "等" : ""}` : ""}`);
    } finally {
      setUploading(false);
      setFolderProgress(null);
      e.target.value = "";
    }
  }

  /** 导入 .docx：后端 python-docx 解析成可编辑文档，解析完直接打开编辑器。 */
  async function handleImportDocx(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file) return;
    setImportingDocx(true);
    setParseNote(null);
    try {
      const data = await importDocxDocument(kbId, file);
      // notes = 丢失的高级排版（页眉页脚/图片/批注等），诚实告知
      const bits: string[] = [];
      if (data.notes) bits.push(data.notes);
      if (data.index_note) bits.push(data.index_note);
      if (bits.length) setParseNote(`${file.name}：${bits.join("；")}`);
      await openAuthoring(data.id);
    } catch (err) {
      toastError("导入 Word 失败：" + apiErrorMessage(err, "未知错误"));
    } finally {
      setImportingDocx(false);
      e.target.value = "";
    }
  }

  /** 导出为 .docx：content_json → Word 文件并触发下载。 */
  async function handleExportDocx(id: number, name: string) {
    setExportingId(id);
    try {
      await exportKBDocumentDocx(id, name);
    } catch (err) {
      toastError("导出 Word 失败：" + apiErrorMessage(err, "未知错误"));
    } finally {
      setExportingId(null);
    }
  }

  /** 导入 .xlsx：后端 openpyxl 解析成可编辑表格，解析完直接打开编辑器。 */
  async function handleImportXlsx(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file) return;
    setImportingXlsx(true);
    setParseNote(null);
    try {
      const data = await importXlsxDocument(kbId, file);
      const bits: string[] = [];
      if (data.notes) bits.push(data.notes);
      if (data.index_note) bits.push(data.index_note);
      if (bits.length) setParseNote(`${file.name}：${bits.join("；")}`);
      await openAuthoring(data.id);
    } catch (err) {
      toastError("导入 Excel 失败：" + apiErrorMessage(err, "未知错误"));
    } finally {
      setImportingXlsx(false);
      e.target.value = "";
    }
  }

  /** 导出为 .xlsx：content_json → Excel 文件并触发下载。 */
  async function handleExportXlsx(id: number, name: string) {
    setExportingId(id);
    try {
      await exportKBDocumentXlsx(id, name);
    } catch (err) {
      toastError("导出 Excel 失败：" + apiErrorMessage(err, "未知错误"));
    } finally {
      setExportingId(null);
    }
  }


  const documentViewRef = useRef({ docId, authoring, kbId }); documentViewRef.current = { docId, authoring, kbId };
  async function bulkDeleteDocument(d: KBDocumentItem) {
    await deleteKBDocument(kbId, d.id);
    invalidateDocumentLoads(d.id);
    if (documentViewRef.current.kbId === kbId && documentViewRef.current.docId === d.id) { setOpen(false); setDocId(null); }
    if (documentViewRef.current.kbId === kbId && documentViewRef.current.authoring?.id === d.id) { setAuthoringOpen(false); setAuthoring(null); }
    setParseNote(null);
  }
  const docEligible = (d: KBDocumentItem) => d.status !== "pending" && d.status !== "processing" && reindexingId !== d.id;
  const bulk = useBulkSelection((docs ?? []).filter(docEligible), `kb-docs:${kbId}`);

  async function handleDelete(id: number, name: string) {
    if (!confirm(`删除文档「${name}」及其切片？`)) return;
    try {
      await bulkDeleteDocument({ id } as KBDocumentItem);
      setParseNote(null);
    } catch {
      toastError("删除失败");
    }
  }

  async function openDoc(id: number, nextMode: "view" | "edit") {
    const key = `${kbId}:${id}`; if (deletedDocumentIds.current.has(key)) return;
    const generation = ++docRequestRef.current.generation; docRequestRef.current.key = key;
    setDocId(id);
    setMode(nextMode);
    setOpen(true);
    setLoadingDoc(true);
    setContent("");
    setFilename("");
    setSource("");
    try {
      const data = await getKBDocument(kbId, id);
      if (generation !== docRequestRef.current.generation || documentViewRef.current.kbId !== kbId || deletedDocumentIds.current.has(key)) return;
      setFilename(data.filename);
      setContent(data.content ?? "");
      setSource(data.source);
    } catch (err) {
      if (generation !== docRequestRef.current.generation || documentViewRef.current.kbId !== kbId || deletedDocumentIds.current.has(key)) return;
      setOpen(false);
      toastError("打开文档失败：" + apiErrorMessage(err, "未知错误"));
    } finally {
      if (generation === docRequestRef.current.generation) { docRequestRef.current.key = null; setLoadingDoc(false); }
    }
  }

  async function handleSave() {
    if (docId == null) return;
    const text = content.trim();
    if (!text) {
      toastError("文档内容不能为空");
      return;
    }
    setSaving(true);
    try {
      await updateKBDocument(kbId, docId, { content: text });
      setOpen(false);
    } catch (err) {
      toastError("保存失败：" + apiErrorMessage(err, "未知错误"));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Card className="p-5">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-h2 tracking-tight text-foreground">文档管理</h2>
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative">
            <Button
              size="sm"
              variant="default"
              onClick={() => setNewMenuOpen((v) => !v)}
              disabled={creating}
            >
              {creating ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Plus className="h-3.5 w-3.5" />
              )}
              新建
              <ChevronDown className="h-3 w-3" />
            </Button>
            {newMenuOpen ? (
              <>
                <div
                  className="fixed inset-0 z-10"
                  onClick={() => setNewMenuOpen(false)}
                  aria-hidden
                />
                <div data-surface="overlay" className="absolute right-0 z-20 mt-1 w-40 overflow-hidden rounded-md border border-border bg-background shadow-lg">
                  {NEW_DOC_TYPES.map((t) => (
                    <button
                      key={t.type}
                      type="button"
                      onClick={() => handleCreate(t.type)}
                      className="flex w-full items-center gap-2 px-3 py-2 text-left text-small text-foreground transition-colors hover:bg-muted"
                    >
                      <DocTypeIcon docType={t.type} />
                      {t.label}
                    </button>
                  ))}
                </div>
              </>
            ) : null}
          </div>
          <input ref={fileRef} type="file" className="hidden" onChange={handleUpload} />
          <input
            ref={(node) => { folderRef.current = node; node?.setAttribute("webkitdirectory", ""); }}
            type="file"
            multiple
            className="hidden"
            onChange={handleFolderUpload}
          />
          <input
            ref={docxInputRef}
            type="file"
            accept=".docx"
            className="hidden"
            onChange={handleImportDocx}
          />
          <Button
            size="sm"
            variant="default"
            onClick={() => docxInputRef.current?.click()}
            disabled={importingDocx}
            title="导入 .docx 并转成可在线编辑的 Word 文档"
          >
            {importingDocx ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <FileType2 className="h-3.5 w-3.5" />
            )}
            导入 Word
          </Button>
          <input
            ref={xlsxInputRef}
            type="file"
            accept=".xlsx"
            className="hidden"
            onChange={handleImportXlsx}
          />
          <Button
            size="sm"
            variant="default"
            onClick={() => xlsxInputRef.current?.click()}
            disabled={importingXlsx}
            title="导入 .xlsx 并转成可在线编辑的表格"
          >
            {importingXlsx ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Sheet className="h-3.5 w-3.5" />
            )}
            导入 Excel
          </Button>
          <Button size="sm" variant="default" onClick={() => folderRef.current?.click()} disabled={uploading} title="递归上传文件夹中的文件">
            <FolderUp className="h-3.5 w-3.5" /> 上传文件夹
          </Button>
          <Button size="sm" onClick={() => fileRef.current?.click()} disabled={uploading}>
            {uploading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Upload className="h-3.5 w-3.5" />}
            上传文档
          </Button>
        </div>
      </div>

      {uploadNotice ? (
        <p className="mb-3 break-words rounded-md border border-success/40 bg-success/10 px-3 py-2 text-small text-success" role="status">
          {uploadNotice}
        </p>
      ) : null}
      {folderProgress ? (
        <p className="mb-3 text-small text-muted-foreground" role="status">
          正在向服务器传输文件，请保持页面打开：{folderProgress.done} / {folderProgress.total}
        </p>
      ) : null}
      {folderReport ? (
        <p className="mb-3 break-words rounded-md border border-border px-3 py-2 text-small" role="status">
          {folderReport}
        </p>
      ) : null}
      {parseNote ? (
        <p
          className="mb-3 rounded-md border border-warning/40 bg-warning/10 px-3 py-2 text-small text-warning"
          data-kb-parse-note
        >
          {parseNote}
        </p>
      ) : null}

      <BulkToolbar selection={bulk} actions={[
        { label: "批量重建索引", eligible: docEligible, confirm: "重建所选文档索引？处理中的文档不会执行。", run: (d) => reindexKBDocument(kbId, d.id) },
        { label: "批量删除文档", danger: true, eligible: docEligible, confirm: "删除所选文档及其切片？此操作不可恢复。", run: bulkDeleteDocument },
      ]} />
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
                <BulkCheckbox checked={bulk.selected.has(d.id)} onChange={() => bulk.toggle(d.id)} label={"选择" + d.filename} disabled={bulk.busy || !docEligible(d)} />
                <DocTypeIcon docType={d.doc_type} />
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
                  {d.status === "done" ? "已向量化" : d.status === "failed" ? "失败" : d.status === "pending" ? "已接收，排队中" : d.status === "processing" ? "解析建索引中" : d.status}
                </span>
                <IndexStatusBadge status={d.index_status} />
                {d.status === "failed" && d.ingest_error ? <span className="max-w-48 truncate text-caption text-destructive" title={d.ingest_error}>{d.ingest_error}</span> : null}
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
                  onClick={() =>
                    d.doc_type === "md" || d.doc_type === "docx" || d.doc_type === "xlsx"
                      ? openAuthoring(d.id)
                      : openDoc(d.id, "edit")
                  }
                  className="text-faint-foreground transition-colors hover:text-foreground"
                  aria-label="编辑"
                  title="编辑"
                >
                  <Pencil className="h-3.5 w-3.5" />
                </button>
                {d.index_status && d.index_status !== "fresh" ? (
                  <button
                    type="button"
                    onClick={() => handleReindex(d.id)}
                    disabled={reindexingId === d.id}
                    className="text-faint-foreground transition-colors hover:text-foreground disabled:opacity-50"
                    aria-label="重新索引"
                    title="重新切片并向量化，让检索跟上最新正文"
                  >
                    {reindexingId === d.id ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <RefreshCw className="h-3.5 w-3.5" />
                    )}
                  </button>
                ) : null}
                {d.doc_type === "docx" ? (
                  <button
                    type="button"
                    onClick={() => handleExportDocx(d.id, d.filename)}
                    disabled={exportingId === d.id}
                    className="text-faint-foreground transition-colors hover:text-foreground disabled:opacity-50"
                    aria-label="导出 Word"
                    title="导出为 .docx（Word 可继续编辑）"
                  >
                    {exportingId === d.id ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <Download className="h-3.5 w-3.5" />
                    )}
                  </button>
                ) : null}
                {d.doc_type === "xlsx" ? (
                  <button
                    type="button"
                    onClick={() => handleExportXlsx(d.id, d.filename)}
                    disabled={exportingId === d.id}
                    className="text-faint-foreground transition-colors hover:text-foreground disabled:opacity-50"
                    aria-label="导出 Excel"
                    title="导出为 .xlsx（Excel 可继续编辑）"
                  >
                    {exportingId === d.id ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <Download className="h-3.5 w-3.5" />
                    )}
                  </button>
                ) : null}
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

      <Pagination
        page={pageData?.page ?? page}
        pageSize={pageData?.page_size ?? pageSize}
        total={pageData?.total ?? 0}
        pages={pageData?.pages ?? 0}
        onPageChange={setPage}
        onPageSizeChange={(size) => { setPageSize(size); setPage(1); }}
        disabled={isLoading}
      />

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

      {/* 在线编辑器（Markdown / Notion）。xlsx 的 Univer 编辑器在阶段4。 */}
      <Modal
        open={authoringOpen}
        onClose={() => !authoringSaving && setAuthoringOpen(false)}
        title={`编辑：${authoring?.filename ?? "…"}`}
        width={authoring?.doc_type === "xlsx" ? "max-w-6xl" : "max-w-4xl"}
        footer={
          <>
            <Button variant="default" onClick={() => setAuthoringOpen(false)} disabled={authoringSaving}>
              取消
            </Button>
            <Button onClick={handleAuthoringSave} disabled={authoringSaving || authoringLoading || !authoring}>
              {authoringSaving ? "保存中…" : "保存并索引"}
            </Button>
          </>
        }
      >
        {authoringLoading ? (
          <div className="py-8 text-center text-small text-muted-foreground">
            <Loader2 className="mr-2 inline h-4 w-4 animate-spin" /> 加载正文…
          </div>
        ) : authoring ? (
          <div className="space-y-2">
            {authoring.doc_type === "docx" ? (
              <p className="text-caption text-faint-foreground">
                Word 文档以 A4 纸张视图编辑，可导出为 .docx 用 Word 继续编辑。注意：分栏、页眉页脚、批注、修订、文本框与浮动绕排不在本期保真范围。
              </p>
            ) : null}
            {authoring.doc_type === "xlsx" ? (
              <p className="text-caption text-faint-foreground">
                表格以在线电子表格方式编辑，支持公式、多工作表。注意：图表、数据透视表、条件格式与单元格样式不在本期保真范围，保存后仅保留值与公式。
              </p>
            ) : null}
            {authoringErr ? (
              <p className="rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-small text-destructive">
                {authoringErr}
              </p>
            ) : null}
            {authoring.doc_type === "xlsx" ? (
              <SheetEditor
                value={authoringWorkbook}
                onChange={setAuthoringWorkbook}
              />
            ) : (
              <MarkdownEditor
                value={authoringDoc}
                onChange={setAuthoringDoc}
                paper={authoring.doc_type === "docx"}
              />
            )}
          </div>
        ) : null}
      </Modal>
    </Card>
  );
}
