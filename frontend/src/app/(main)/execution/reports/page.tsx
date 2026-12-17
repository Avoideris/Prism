"use client";

import { useBulkSelection, BulkToolbar } from "@/components/ui/BulkActions";

import { useEffect, useState } from "react";
import {
  FileBarChart,
  Plus,
  Trash2,
  Eye,
  ExternalLink,
  Download,
  Package,
  CheckCircle2,
  AlertCircle,
} from "lucide-react";
import {
  Button,
  Card,
  Column,
  EmptyState,
  Input,
  Modal,
  PageHeader,
  Pagination,
  Select,
  StatusBadge,
  Table,
} from "@/components/ui";
import { DEFAULT_PAGE_SIZE } from "@/lib/swr";
import {
  ReportItem,
  deleteReport,
  downloadReport,
  generateAllure,
  type AllureInfo,
  generateReport,
  getReportDetail,
  useExecRecords,
  useReports,
  useUrlFilters,
  activeReportFilterCount,
  buildReportsExportUrl,
  downloadCsv,
  type ExportFormat,
  REPORT_TYPE_OPTIONS,
  type ReportFilters,
  // 本地时间 → 带时区 ISO：复用 `hooks/audit.ts` 那份，别再写第二份。
  toIsoFromLocalInput,
} from "@/lib/hooks";
import { apiErrorMessage } from "@/lib/api";
import { formatDateTime } from "@/lib/utils";
import { fetchAuthenticatedReport, prepareReportSrcDoc } from "@/lib/authenticatedReport";

interface FailedCase {
  case_id?: number;
  name?: string;
  status?: string;
  error?: string;
}

/** 「生成报告」弹窗里"选择执行记录"下拉一次列多少条。
 *  下拉是选择器不是列表页，全量铺开在记录几千条时会变成几千项的 <select>；界面上写明只列最近多少条。 */
const RECORD_PICKER_SIZE = 100;

/** 报告管理：基于执行记录生成报告摘要，查看通过率与失败明细。 */
export default function ReportsPage() {
  // 分页（§1.12d）：test_reports 只增不减，此前固定回最近 50 条且无提示。
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState<number>(DEFAULT_PAGE_SIZE);
  // 过滤（§1.12g）。草稿与已生效条件分开：文本项即时生效会边打字边发请求。
  // `useUrlFilters` 额外把草稿同步进 URL（刷新/分享不丢条件，见 hooks/urlFilters.ts）。
  const { draft, setDraft, filters, apply: applyDraft, reset: resetDraft } =
    useUrlFilters({
      emptyDraft: { report_type: "", recordId: "", startLocal: "", endLocal: "" },
      emptyFilters: {},
      toFilters: (d): ReportFilters => ({
        report_type: d.report_type,
        // 记录 id 是数字：空串 → undefined（整个条件不出现），非法输入也当没填
        record_id: /^\d+$/.test(d.recordId.trim()) ? Number(d.recordId.trim()) : undefined,
        start: toIsoFromLocalInput(d.startLocal),
        end: toIsoFromLocalInput(d.endLocal),
      }),
    });
  const { data: pageData, isLoading } = useReports(filters, page, pageSize);
  const reports = pageData?.items;
  const bulk = useBulkSelection<ReportItem>(isLoading ? [] : reports ?? [], `execution-reports:${JSON.stringify(filters)}:${page}:${pageSize}`);

  function applyFilters() {
    applyDraft();
    setPage(1); // 换条件必须回第 1 页，否则看到一片空白还以为"没有记录"
  }

  function resetFilters() {
    resetDraft();
    setPage(1);
  }

  const appliedCount = activeReportFilterCount(filters);

  // 导出（§1.12h）。与列表**共用同一个 `filters`** —— 导出的就是"当前筛选"。
  const [exporting, setExporting] = useState(false);
  const [exportErr, setExportErr] = useState("");

  async function exportFile(format: ExportFormat) {
    setExportErr("");
    setExporting(true);
    try {
      await downloadCsv(buildReportsExportUrl(filters, format), `reports.${format}`);
    } catch (e) {
      setExportErr(e instanceof Error ? e.message : "导出失败");
    } finally {
      setExporting(false);
    }
  }
  // 在末页删掉最后几条后 `page` 会指向空页；后端刻意不报 404，这里按 `pages` 拉回来。
  useEffect(() => {
    if (!pageData) return;
    if (pageData.pages > 0 && page > pageData.pages) setPage(pageData.pages);
  }, [pageData, page]);

  // 记录下拉用**自己的**分页参数，与列表页互不影响：一个 hook 实例一份 key，
  // 各页各自缓存（`useExecRecords` 的 key 里带 page/page_size）。
  const [pickerPage, setPickerPage] = useState(1);
  // 记录下拉不带过滤（filters-first 签名，第一个参数是过滤条件）
  const { data: recordPicker } = useExecRecords({}, pickerPage, RECORD_PICKER_SIZE);
  const records = recordPicker?.items;

  const [genOpen, setGenOpen] = useState(false);
  const [recordId, setRecordId] = useState<number>(0);
  const [saving, setSaving] = useState(false);
  const [err, setErr] = useState("");
  // 下载回执单独一个位：它不是错误，不能跟 err 共用那个红框（错误框里写「已下载」是两回事）
  const [notice, setNotice] = useState("");
  const [downloadingId, setDownloadingId] = useState<number | null>(null);

  const [detailOpen, setDetailOpen] = useState(false);
  const [detail, setDetail] = useState<Record<string, unknown> | null>(null);
  const [reportPreview, setReportPreview] = useState<{ html: string; url: string; title: string } | null>(null);
  const [previewingReportId, setPreviewingReportId] = useState<number | null>(null);

  // Allure 报告生成结果（含可访问 HTML 链接 / 降级说明）
  const [allureResult, setAllureResult] = useState<{
    info: AllureInfo;
    message: string;
  } | null>(null);

  async function handleGenerateAllure() {
    if (!recordId) return;
    setSaving(true);
    setErr("");
    try {
      const res = await generateAllure(recordId);
      // 用后端据实分档的文案（官方 / 非官方预览 / 日志重建 vs 执行期兜底），别在前端另编一套
      setAllureResult({ info: res.allure, message: res.message });
      setGenOpen(false);
      setRecordId(0);
    } catch (e) {
      setErr(apiErrorMessage(e, "生成 Allure 失败"));
    } finally {
      setSaving(false);
    }
  }

  function reportUrl(r: ReportItem): string | null {
    // report_path 存的是**可访问 URL**：allure 走 /allure-reports/record-N/html/index.html，
    // pytest-xhtml / 平台自绘走 /html-reports/record-N/report.html。
    // allure 降级时存的是 results_dir（本地磁盘路径，浏览器打不开），所以按前缀判而不是判非空。
    // 执行记录没了，报告的磁盘产物也跟着被删了（execution.delete_record 清整棵
    // allure/record-N 与 html/record-N）。这种孤儿行还画一个「打开报告」就是骗人：
    // 点开必然 404。record_exists 由后端如实给，别在前端拿记录列表比对——
    // 那个接口默认只回最近 50 条，会把「老但仍在」的记录误判成已删。
    if (r.record_exists === false) return null;
    if (!r.report_path) return null;
    return r.report_path.startsWith("/allure-reports/") ||
      r.report_path.startsWith("/html-reports/")
      ? r.report_path
      : null;
  }

  // 下载能力跟**产物形态**走，与后端 services/report_package 同一套口径：
  //   单文件 HTML → 两个都行；json → 只能导出摘要；allure → 只能打包
  //   （index.html 只是壳，单独下下来打开是空白页）。
  // 前端不提供那些后端会拒的按钮：点了必错的按钮不是能力，是坑。
  const SINGLE_FILE_TYPES = ["xhtml", "builtin", "native_html"];
  // 记录被删时磁盘产物一起走了，所以"要磁盘产物"的按钮对孤儿报告一律不给。
  // json 例外：它的数据就在报告行的 summary 里，记录没了照样导得出。
  const orphan = (r: ReportItem) => r.record_exists === false;
  const canDownloadFile = (r: ReportItem) =>
    r.report_type === "json" ||
    (SINGLE_FILE_TYPES.includes(r.report_type) && !orphan(r));
  const canPackage = (r: ReportItem) =>
    !orphan(r) &&
    (r.report_type === "allure" || SINGLE_FILE_TYPES.includes(r.report_type));

  /** 下载 / 打包下载。回执要**把没跟来的截图说出口**，不能只报一句「已下载」。 */
  async function handleDownload(r: ReportItem, mode: "file" | "package") {
    setErr("");
    setNotice("");
    setDownloadingId(r.id);
    try {
      const res = await downloadReport(r.id, mode);
      if (mode !== "package") {
        setNotice(`已下载 ${res.filename}`);
      } else if (res.shotsMissing > 0) {
        setNotice(
          `已下载 ${res.filename}；截图本地化 ${res.shotsCopied} 张，另有 ${res.shotsMissing} ` +
            "处截图未能随包带走（包内 prism-README.txt 写了原因）",
        );
      } else {
        setNotice(
          `已下载 ${res.filename}` +
            (res.shotsCopied ? `；截图本地化 ${res.shotsCopied} 张` : "") +
            (res.entry ? `；解压后打开 ${res.entry}` : ""),
        );
      }
    } catch (e) {
      setErr(apiErrorMessage(e, mode === "package" ? "打包下载失败" : "下载报告失败"));
    } finally {
      setDownloadingId(null);
    }
  }

  async function handlePreviewReport(report: ReportItem, url: string) {
    setErr("");
    setPreviewingReportId(report.id);
    try {
      const html = await fetchAuthenticatedReport(url);
      setReportPreview({ html, url, title: report.name ?? `报告 #${report.id}` });
    } catch (e) {
      setErr(apiErrorMessage(e, "读取报告失败"));
    } finally {
      setPreviewingReportId(null);
    }
  }

  // 报告类型 → 人话。builtin 必须写明「非 pytest-xhtml」，否则会被当成 pytest 产物读。
  const TYPE_LABEL: Record<string, string> = {
    json: "JSON 摘要",
    allure: "Allure",
    xhtml: "pytest-xhtml",
    builtin: "平台自绘",
    native_html: "平台 HTML",
  };
  const TYPE_HINT: Record<string, string> = {
    xhtml: "执行期由 pytest-xhtml 直接产出",
    builtin: "本次执行未走 pytest，由平台按结果自绘，非 pytest-xhtml 产物",
    native_html: "平台原生 HTML 报告：从执行日志现画，可随时重画",
  };

  /** 生成平台原生 HTML 报告（native_html）：只吃 logs，任何记录都能生成、可重画。 */
  async function handleGenerateNative() {
    if (!recordId) return;
    setSaving(true);
    setErr("");
    try {
      await generateReport(recordId, "native_html");
      setGenOpen(false);
      setRecordId(0);
    } catch (e) {
      setErr(apiErrorMessage(e, "生成 HTML 报告失败"));
    } finally {
      setSaving(false);
    }
  }

  /** 把执行期已产出的 HTML 报告收编成一条报告记录（不是「生成」——见下方说明）。 */
  async function handleAdoptHtml() {
    if (!recordId) return;
    setSaving(true);
    setErr("");
    try {
      await generateReport(recordId, "html");
      setGenOpen(false);
      setRecordId(0);
    } catch (e) {
      setErr(apiErrorMessage(e, "收编 HTML 报告失败"));
    } finally {
      setSaving(false);
    }
  }

  async function handleGenerate() {
    if (!recordId) return;
    setSaving(true);
    setErr("");
    try {
      await generateReport(recordId);
      setGenOpen(false);
      setRecordId(0);
    } catch (e) {
      setErr(apiErrorMessage(e, "生成失败"));
    } finally {
      setSaving(false);
    }
  }

  async function openDetail(id: number) {
    try {
      const res = await getReportDetail(id);
      setDetail(res.data.summary);
      setDetailOpen(true);
    } catch {
      setErr("获取报告详情失败");
    }
  }

  const columns: Column<ReportItem>[] = [
    {
      key: "name",
      title: "报告名称",
      render: (r) => (
        <div className="flex items-center gap-2.5">
          <FileBarChart className="h-4 w-4 shrink-0 text-muted-foreground" />
          <span className="font-medium text-foreground">{r.name ?? `报告 #${r.id}`}</span>
        </div>
      ),
    },
    {
      key: "report_type",
      title: "类型",
      render: (r) => (
        <span
          className={
            r.report_type === "builtin"
              ? "rounded bg-warning/15 px-2 py-0.5 text-caption text-warning"
              : "rounded bg-muted px-2 py-0.5 text-caption text-muted-foreground"
          }
          title={TYPE_HINT[r.report_type] ?? undefined}
        >
          {TYPE_LABEL[r.report_type] ?? r.report_type}
        </span>
      ),
    },
    {
      key: "status",
      title: "状态",
      render: (r) => <StatusBadge status={r.status ?? "—"} />,
    },
    {
      key: "pass_rate",
      title: "通过率",
      render: (r) => (
        <div className="flex items-center gap-2.5">
          <div className="h-1 w-16 overflow-hidden rounded-full bg-muted">
            <div
              className={
                r.pass_rate >= 90
                  ? "h-full rounded-full bg-success"
                  : r.pass_rate >= 60
                  ? "h-full rounded-full bg-warning"
                  : "h-full rounded-full bg-destructive"
              }
              style={{ width: `${r.pass_rate}%` }}
            />
          </div>
          <span className="tnum text-small font-medium text-foreground">{r.pass_rate}%</span>
        </div>
      ),
    },
    {
      key: "counts",
      title: "用例数",
      render: (r) => (
        <span className="tnum text-small">
          <span className="text-success">{r.passed}</span>
          <span className="text-muted-foreground"> / </span>
          <span className="text-destructive">{r.failed}</span>
          <span className="text-muted-foreground"> / </span>
          <span className="text-muted-foreground">{r.total}</span>
        </span>
      ),
    },
    {
      key: "duration_ms",
      title: "耗时",
      render: (r) => <span className="tnum text-small text-muted-foreground">{(r.duration_ms / 1000).toFixed(2)}s</span>,
    },
    {
      key: "created_at",
      title: "生成时间",
      render: (r) => (
        <span className="text-caption text-muted-foreground">
          {formatDateTime(r.created_at)}
        </span>
      ),
    },
    {
      key: "actions",
      title: "操作",
      render: (r) => (
        <div className="flex items-center gap-3">
          {/* 按钮少了要说清为什么。不写这一句，用户看到的是"这行怎么没按钮"，
              而不是"这条报告的执行记录已经被删了"。 */}
          {orphan(r) && (
            <span
              className="text-caption text-muted-foreground"
              title="对应的执行记录已被删除，报告文件也随之清掉了，只剩这条摘要"
            >
              记录已删除
            </span>
          )}
          {reportUrl(r) && (reportUrl(r)!.startsWith("/html-reports/") ? (
            <button
              type="button"
              onClick={() => void handlePreviewReport(r, reportUrl(r)!)}
              disabled={previewingReportId === r.id}
              title={TYPE_HINT[r.report_type] ? `预览报告 · ${TYPE_HINT[r.report_type]}` : `预览 ${TYPE_LABEL[r.report_type] ?? r.report_type} 报告`}
              aria-label="预览报告"
              className="text-muted-foreground transition-colors hover:text-foreground disabled:opacity-50"
            >
              <ExternalLink className="h-4 w-4" />
            </button>
          ) : (
            <a
              href={reportUrl(r)!}
              target="_blank"
              rel="noreferrer"
              title={TYPE_HINT[r.report_type] ? `打开报告 · ${TYPE_HINT[r.report_type]}` : `打开 ${TYPE_LABEL[r.report_type] ?? r.report_type} 报告`}
              className="text-muted-foreground transition-colors hover:text-foreground"
            >
              <ExternalLink className="h-4 w-4" />
            </a>
          ))}
          {canDownloadFile(r) && (
            <button
              onClick={() => handleDownload(r, "file")}
              disabled={downloadingId === r.id}
              title={
                r.report_type === "json"
                  ? "下载摘要 JSON（这一类没有 HTML 产物）"
                  : "下载报告 HTML 单文件"
              }
              className="text-muted-foreground transition-colors hover:text-foreground disabled:opacity-40"
              aria-label="下载报告"
            >
              <Download className="h-4 w-4" />
            </button>
          )}
          {canPackage(r) && (
            <button
              onClick={() => handleDownload(r, "package")}
              disabled={downloadingId === r.id}
              title={
                r.report_type === "allure"
                  ? "打包下载 zip：Allure 必须整目录一起（index.html 只是壳）"
                  : "打包下载 zip：报告 + 摘要 + 截图，离线也看得见图"
              }
              className="text-muted-foreground transition-colors hover:text-foreground disabled:opacity-40"
              aria-label="打包下载"
            >
              <Package className="h-4 w-4" />
            </button>
          )}
          <button
            onClick={() => openDetail(r.id)}
            className="text-muted-foreground transition-colors hover:text-foreground"
            aria-label="查看详情"
          >
            <Eye className="h-4 w-4" />
          </button>
          <button
            onClick={async () => {
              if (!confirm("删除该报告？")) return;
              setErr("");
              try {
                await deleteReport(r.id);
              } catch (e) {
                // 裸 await 的 rejection 谁也接不到：点了没反应、页面上没有一个字。
                setErr(apiErrorMessage(e, "删除报告失败"));
              }
            }}
            className="text-muted-foreground transition-colors hover:text-destructive"
            aria-label="删除"
          >
            <Trash2 className="h-4 w-4" />
          </button>
        </div>
      ),
    },
  ];

  const failedCases = (detail?.failed_cases as FailedCase[] | undefined) ?? [];
  const selectedRecord = (records ?? []).find((r) => r.id === recordId) ?? null;

  return (
    <div className="space-y-10 lg:space-y-14">
      <PageHeader
        eyebrow="02 / 执行"
        title="报告管理"
        description="基于执行记录生成测试报告，查看通过率与失败用例明细"
        actions={
          <Button
            onClick={() => {
              setErr("");
              setGenOpen(true);
            }}
          >
            <Plus className="h-4 w-4" />
            生成报告
          </Button>
        }
      />

      {/* 过滤（§1.12g）。`test_reports` 只增不减，翻页找一份几周前的报告不现实。
          `report_type` 用 `Select`：后端**校验**它（域外 400），自由输入抄错
          不是"少一个选项"而是"选它就报错"。取值域是**落库那一套**（5 个），
          与「生成报告」时可传的 `html` 不是一回事 —— 库里没有 `html`。 */}
      <Card className="space-y-4 p-4">
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <LabeledSelect
            label="报告类型"
            value={draft.report_type}
            onChange={(v) => setDraft((d) => ({ ...d, report_type: v }))}
            options={REPORT_TYPE_OPTIONS.map((v) => ({ value: v, label: v }))}
          />
          <LabeledInput
            label="执行记录 id"
            placeholder="如 42，留空不限"
            value={draft.recordId}
            onChange={(v) => setDraft((d) => ({ ...d, recordId: v }))}
          />
          <LabeledInput
            label="起始时间"
            type="datetime-local"
            value={draft.startLocal}
            onChange={(v) => setDraft((d) => ({ ...d, startLocal: v }))}
          />
          <LabeledInput
            label="结束时间"
            type="datetime-local"
            value={draft.endLocal}
            onChange={(v) => setDraft((d) => ({ ...d, endLocal: v }))}
          />
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button onClick={applyFilters}>查询</Button>
          <Button
            variant="default"
            onClick={resetFilters}
            disabled={appliedCount === 0 && !Object.values(draft).some(Boolean)}
          >
            重置
          </Button>
          <Button variant="default" onClick={() => exportFile("csv")} disabled={exporting}>
            <Download className="h-4 w-4" /> {exporting ? "导出中…" : "导出 CSV"}
          </Button>
          <Button variant="default" onClick={() => exportFile("json")} disabled={exporting}>
            <Download className="h-4 w-4" /> 导出 JSON
          </Button>
          {appliedCount > 0 && (
            <span className="text-caption text-muted-foreground">
              已应用 {appliedCount} 个筛选条件
            </span>
          )}
        </div>
      </Card>

      {exportErr && (
        // 导出失败**单独一条**：它多半是"匹配太多、请缩小范围"，与"列表加载失败"是两件事。
        <div className="rounded-md border border-destructive/30 bg-destructive/5 px-3 py-2 text-small text-destructive">
          {exportErr}
        </div>
      )}

      {err && (
        <div className="rounded-md border border-destructive/30 bg-destructive/5 px-3 py-2 text-small text-destructive">
          {err}
        </div>
      )}

      {notice && (
        <div className="rounded-md border border-border bg-muted/30 px-3 py-2 text-small text-muted-foreground">
          {notice}
        </div>
      )}

      <BulkToolbar selection={bulk} actions={[{
        label: "批量删除", danger: true,
        confirm: (rows) => `确定删除当前页所选 ${rows.length} 条报告？此操作删除报告摘要记录，无法撤销；执行记录不受影响。`,
        run: (row) => deleteReport(row.id),
      }]} />

      {isLoading ? (
        <div className="py-16 text-center text-small text-muted-foreground">加载中…</div>
      ) : (pageData?.total ?? 0) === 0 ? (
        // 判据是全量条数而不是本页条数：分页之后"本页为空"与"库里没有"是两件事。
        <EmptyState
          title={
            appliedCount > 0
              ? `没有匹配的报告（已应用 ${appliedCount} 个筛选条件）`
              : "暂无报告，先执行测试后点击右上角生成"
          }
          action={
            appliedCount > 0 ? (
              <Button variant="default" onClick={resetFilters}>
                清空筛选条件
              </Button>
            ) : undefined
          }
        />
      ) : (
        <>
          <Table columns={columns} data={reports ?? []} selection={bulk} />
          <Pagination
            page={pageData?.page ?? page}
            pageSize={pageData?.page_size ?? pageSize}
            total={pageData?.total ?? 0}
            pages={pageData?.pages ?? 0}
            onPageChange={setPage}
            onPageSizeChange={(n) => {
              // 改每页条数回到第 1 页：留在第 5 页而每页从 20 变 100，
              // 看到的是与刚才完全无关的一段数据。
              setPageSize(n);
              setPage(1);
            }}
          />
        </>
      )}

      {/* 生成报告弹窗 */}
      <Modal
        open={genOpen}
        onClose={() => setGenOpen(false)}
        title="生成测试报告"
        footer={
          <>
            <Button variant="default" onClick={() => setGenOpen(false)}>
              取消
            </Button>
            <Button onClick={handleGenerate} disabled={saving || !recordId}>
              {saving ? "生成中…" : "生成摘要"}
            </Button>
            <Button onClick={handleGenerateNative} disabled={saving || !recordId}>
              {saving ? "生成中…" : "生成 HTML 报告"}
            </Button>
            <Button onClick={handleGenerateAllure} disabled={saving || !recordId}>
              {saving ? "生成中…" : "生成 Allure"}
            </Button>
            <Button
              variant="default"
              onClick={handleAdoptHtml}
              disabled={saving || !recordId || !selectedRecord?.report_html}
            >
              {saving ? "处理中…" : "收编执行期报告"}
            </Button>
          </>
        }
      >
        <label className="mb-1.5 block text-small text-muted-foreground">选择执行记录</label>
        <Select
          className="w-full"
          value={String(recordId || "")}
          onChange={(e) => setRecordId(Number(e.target.value))}
        >
          <option value="">请选择…</option>
          {(records ?? []).map((r) => (
            <option key={r.id} value={r.id}>
              #{r.id} {r.name}（{r.passed}/{r.total} 通过）
            </option>
          ))}
        </Select>
        {/* 下拉也要能翻页：执行记录只增不减，只给"最近 N 条"会让更早的记录变成找不到的死角。
            复用列表页同一个 Pagination（不传 onPageSizeChange，选择器里页大小档位没意义）。 */}
        {(recordPicker?.total ?? 0) > 0 && (
          <Pagination
            className="pt-2"
            page={recordPicker?.page ?? pickerPage}
            pageSize={recordPicker?.page_size ?? RECORD_PICKER_SIZE}
            total={recordPicker?.total ?? 0}
            pages={recordPicker?.pages ?? 0}
            onPageChange={setPickerPage}
          />
        )}
        {/* 两条 HTML 路径措辞不能含糊，就地说清各自吃什么：
            · 「生成 HTML 报告」= 平台原生报告，只吃执行日志，任何记录随时能画、可重画；
            · 「收编执行期报告」= 把执行时 pytest-xhtml（或并发/降级的自绘兜底页）已落盘的
              那份文件登记进来。执行时没产出就没有——pytest-xhtml 是执行期插件、事后补不出来，
              这时改用「生成 HTML 报告」即可，不再是死路。 */}
        {selectedRecord && (
          <div className="mt-3 space-y-1.5 rounded-lg border border-border bg-muted/30 p-3 text-small text-muted-foreground">
            <p>
              <b className="text-foreground">生成 HTML 报告</b>
              ：平台原生报告，只按执行日志现画，任何记录随时可生成、可重画。
            </p>
            <p>
              <b className="text-foreground">收编执行期报告</b>：
              {selectedRecord.report_html ? (
                <>
                  本记录已有（
                  {selectedRecord.report_html_kind === "builtin"
                    ? "平台自绘，本次执行未走 pytest"
                    : "pytest-xhtml 执行期产出"}
                  ），收编只是把它登记成一条报告记录，不重新生成文件。
                </>
              ) : (
                <>
                  本记录没有执行期报告。pytest-xhtml 只能在 pytest
                  跑时产出、事后补不出来；想要 HTML 报告请用左侧「生成 HTML 报告」。
                </>
              )}
            </p>
          </div>
        )}
      </Modal>

      {/* 报告详情弹窗 */}
      <Modal
        open={detailOpen}
        onClose={() => setDetailOpen(false)}
        title="报告详情"
        width="max-w-2xl"
        footer={
          <Button variant="default" onClick={() => setDetailOpen(false)}>
            关闭
          </Button>
        }
      >
        {detail && (
          <div className="space-y-5">
            <div className="grid grid-cols-2 gap-4 sm:grid-cols-4">
              {[
                { label: "总用例", value: detail.total, cls: "text-foreground" },
                { label: "通过", value: detail.passed, cls: "text-success" },
                { label: "失败", value: detail.failed, cls: "text-destructive" },
                { label: "通过率", value: `${detail.pass_rate}%`, cls: "text-foreground" },
              ].map((s) => (
                <Card key={s.label} className="p-4">
                  <div className={`text-h2 tnum font-semibold ${s.cls}`}>{String(s.value)}</div>
                  <div className="mt-1 text-caption text-muted-foreground">{s.label}</div>
                </Card>
              ))}
            </div>

            <div className="grid grid-cols-1 gap-3 rounded-lg bg-muted/50 p-4 text-body sm:grid-cols-3">
              <div>
                <span className="text-muted-foreground">总耗时 </span>
                <span className="tnum font-medium text-foreground">
                  {((detail.duration_ms as number) / 1000).toFixed(2)}s
                </span>
              </div>
              <div>
                <span className="text-muted-foreground">平均用例 </span>
                <span className="tnum font-medium text-foreground">{String(detail.avg_case_ms)}ms</span>
              </div>
              <div>
                <span className="text-muted-foreground">最慢用例 </span>
                <span className="tnum font-medium text-foreground">{String(detail.max_case_ms)}ms</span>
              </div>
            </div>

            {failedCases.length > 0 && (
              <div>
                <h4 className="mb-2 text-body font-medium text-foreground">
                  失败用例（{failedCases.length}）
                </h4>
                <div className="max-h-64 space-y-2 overflow-y-auto">
                  {failedCases.map((c, i) => (
                    <div
                      key={i}
                      className="rounded-lg border border-destructive/20 bg-destructive/5 px-3 py-2"
                    >
                      <div className="flex items-center gap-2">
                        <StatusBadge status={c.status ?? "failed"} />
                        <span className="text-body font-medium text-foreground">
                          {c.name ?? `用例 #${c.case_id}`}
                        </span>
                      </div>
                      {c.error && (
                        <p className="mt-1.5 font-mono text-small text-destructive">{c.error}</p>
                      )}
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>
        )}
      </Modal>

      <Modal
        open={!!reportPreview}
        onClose={() => setReportPreview(null)}
        title={reportPreview?.title ?? "HTML报告预览"}
        width="max-w-7xl"
        footer={<Button variant="default" onClick={() => setReportPreview(null)}>关闭</Button>}
      >
        {reportPreview && (
          <iframe
            title={reportPreview.title}
            srcDoc={prepareReportSrcDoc(reportPreview.html, reportPreview.url)}
            sandbox="allow-scripts"
            className="h-[75vh] w-full border border-border bg-white"
          />
        )}
      </Modal>

      {/* Allure 生成结果 */}
      <Modal
        open={!!allureResult}
        onClose={() => setAllureResult(null)}
        title="Allure 报告"
        footer={<Button variant="default" onClick={() => setAllureResult(null)}>关闭</Button>}
      >
        {allureResult && (
          <div className="space-y-4">
            <div className="flex items-start gap-2.5">
              {allureResult.info.html_official ? (
                <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-success" />
              ) : (
                <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-warning" />
              )}
              <div className="space-y-1">
                <div className="text-body text-foreground">{allureResult.message}</div>
                {allureResult.info.source && (
                  <div className="text-small text-muted-foreground">
                    数据源：
                    {allureResult.info.source === "pytest-results"
                      ? "执行期结果兜底（日志缺失时）"
                      : "按执行日志重建"}
                    （{allureResult.info.result_count ?? 0} 条用例）
                  </div>
                )}
                {!allureResult.info.html_official && (
                  <div className="text-small text-muted-foreground">
                    {allureResult.info.html_reason || "未检测到 allure CLI / Java 运行环境"}
                    ；当前为非官方结果预览页。装好 Java 运行环境（JRE）后再次生成即为官方
                    Allure 报告。
                  </div>
                )}
              </div>
            </div>
            {allureResult.info.html_generated && allureResult.info.html_url && (
              <a
                href={allureResult.info.html_url}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1.5 rounded-md border border-border px-3 py-2 text-body text-foreground transition-colors hover:bg-muted/50"
              >
                <ExternalLink className="h-4 w-4" />{" "}
                {allureResult.info.html_official ? "打开 Allure 报告" : "打开结果预览（非官方）"}
              </a>
            )}
          </div>
        )}
      </Modal>
    </div>
  );
}


/** 带标签的输入框（与审计页 / 计量页 / 执行记录页同形）。 */
function LabeledInput({
  label,
  value,
  onChange,
  placeholder,
  type = "text",
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  placeholder?: string;
  type?: string;
}) {
  return (
    <label className="block">
      <span className="mb-1.5 block text-caption text-muted-foreground">{label}</span>
      <Input
        className="w-full"
        type={type}
        value={value}
        placeholder={placeholder}
        onChange={(e) => onChange(e.target.value)}
      />
    </label>
  );
}

/** 带标签的下拉。**只用于封闭取值域**（后端会校验，选错就 400）。 */
function LabeledSelect({
  label,
  value,
  onChange,
  options,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  options: { value: string; label: string }[];
}) {
  return (
    <label className="block">
      <span className="mb-1.5 block text-caption text-muted-foreground">{label}</span>
      <Select className="w-full" value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">全部</option>
        {options.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label}
          </option>
        ))}
      </Select>
    </label>
  );
}
