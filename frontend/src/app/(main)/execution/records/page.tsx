"use client";

import { useBulkSelection, BulkToolbar } from "@/components/ui/BulkActions";

import { useEffect, useRef, useState } from "react";
import { Play, Trash2, Loader2, CheckCircle2, XCircle, MinusCircle, Eye, ZoomIn, FileText, FileWarning, Download } from "lucide-react";
import {
  PageHeader,
  Button,
  Card,
  Modal,
  Select,
  Segmented,
  Input,
  Table,
  Pagination,
  StatusBadge,
  EmptyState,
  // 状态中文文案唯一来源（StatusBadge 那张表）：筛选框与列表共用，别再写第二张。
  statusLabel,
  type Column,
} from "@/components/ui";
import { DEFAULT_PAGE_SIZE } from "@/lib/swr";
import {
  useExecRecords,
  activeExecFilterCount,
  buildRecordsExportUrl,
  downloadCsv,
  type ExportFormat,
  EXEC_STATUS_OPTIONS,
  EXEC_TARGET_TYPE_OPTIONS,
  EXEC_TRIGGERED_BY_OPTIONS,
  type ExecRecordFilters,
  // 本地时间 → 带时区 ISO：用 hooks/audit.ts 那份，别再写第二份（否则 8 小时时差、查出空）。
  toIsoFromLocalInput,
  invalidateExecRecords,
  useProjects,
  useUrlFilters,
  useCases,
  useEnvironments,
  useDefaultEnv,
  useSuites,
  runTestsAsync,
  streamExecRecord,
  type ExecStreamEvent,
  deleteExecRecord,
  getExecRecord,
  type ExecRecord,
  type SuiteItem,
} from "@/lib/hooks";
import { useDeepLinkParam } from "@/lib/deepLink";
import { NoProjectGuide } from "@/components/project/NoProjectGuide";
import { formatDateTime, triggerLabel } from "@/lib/utils";
import { error as toastError, apiError } from "@/lib/toast";
import { fetchAuthenticatedScreenshot } from "@/lib/authenticatedScreenshot";
import { fetchAuthenticatedReport, prepareReportSrcDoc } from "@/lib/authenticatedReport";

interface StepResult {
  name: string;
  status: string;
  duration_ms: number;
  error?: string;
  /** 后端 pytest_driver 一直在落这三个字段，前端此前只用了 name/status/error。 */
  action?: string;
  locator?: string;
  value?: string;
  artifacts?: Array<{ type: string; name: string; url: string }>;
}
interface CaseResult {
  case_id: number;
  name: string;
  status: string;
  duration_ms: number;
  steps: StepResult[];
  error?: string;
  // 参数化 xfail 记账（§3.7）：预期失败的行实际失败按 skipped 记，实际通过用 param_note 提示撤标记。
  param_xfail?: boolean;
  param_xpass?: boolean;
  param_note?: string;
  // 用例级前置被跳过（§5.52，未知语言/未装 quickjs）：用例仍 passed，不透出就是"脚本没跑却绿了"。
  pre_skipped?: string;
}

function AuthenticatedScreenshot({ sourceUrl, alt, className }: {
  sourceUrl: string;
  alt: string;
  className?: string;
}) {
  const [src, setSrc] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let active = true;
    let objectUrl: string | null = null;
    setSrc(null);
    setFailed(false);
    fetchAuthenticatedScreenshot(sourceUrl)
      .then((blob) => {
        objectUrl = URL.createObjectURL(blob);
        if (active) setSrc(objectUrl);
        else URL.revokeObjectURL(objectUrl);
      })
      .catch(() => { if (active) setFailed(true); });
    return () => {
      active = false;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [sourceUrl]);

  if (!src) return <span className={className}>{failed ? "截图加载失败" : "加载截图…"}</span>;
  return <img src={src} alt={alt} className={className} />;
}
export default function ExecutionRecordsPage() {
  // 分页（§1.12d）。execution_records 只增不减，此前固定回最近 50 条且无提示。
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState<number>(DEFAULT_PAGE_SIZE);

  // 过滤（§1.12g）。草稿与已生效条件分开（文本项即时生效会连发请求）；useUrlFilters 把草稿同步进 URL。
  const { draft, setDraft, filters, apply: applyDraft, reset: resetDraft } =
    useUrlFilters({
      emptyDraft: {
        status: "",
        target_type: "",
        triggered_by: "",
        name: "",
        startLocal: "",
        endLocal: "",
      },
      emptyFilters: {},
      toFilters: (d): ExecRecordFilters => ({
        status: d.status,
        target_type: d.target_type,
        triggered_by: d.triggered_by,
        name: d.name,
        // 空输入框 → undefined（整个条件不出现），不是空串。
        // `datetime-local` 给的是不带偏移量的本地串，后端按 UTC 解释 —— 不转换就是 8 小时时差。
        start: toIsoFromLocalInput(d.startLocal),
        end: toIsoFromLocalInput(d.endLocal),
      }),
    });

  const { data: pageData, isLoading } = useExecRecords(filters, page, pageSize);
  const records = pageData?.items;
  const bulk = useBulkSelection<ExecRecord>(isLoading ? [] : records ?? [], `execution-records:${JSON.stringify(filters)}:${page}:${pageSize}`);

  function applyFilters() {
    applyDraft();
    // 换了筛选条件必须回第 1 页：停在第 5 页会看到一片空白并以为"没有记录"。
    setPage(1);
  }

  function resetFilters() {
    resetDraft();
    setPage(1);
  }

  const appliedCount = activeExecFilterCount(filters);

  // 导出（§1.12h）。与列表**共用同一个 `filters`** —— 导出的就是"当前筛选"。
  const [exporting, setExporting] = useState(false);
  const [exportErr, setExportErr] = useState("");

  async function exportFile(format: ExportFormat) {
    setExportErr("");
    setExporting(true);
    try {
      await downloadCsv(buildRecordsExportUrl(filters, format), `exec-records.${format}`);
    } catch (e) {
      setExportErr(e instanceof Error ? e.message : "导出失败");
    } finally {
      setExporting(false);
    }
  }
  // 越界自动回退：末页删剩后 page 会指向空页；后端刻意不报 404，按它给的 pages 拉回页码。
  useEffect(() => {
    if (!pageData) return;
    if (pageData.pages > 0 && page > pageData.pages) setPage(pageData.pages);
  }, [pageData, page]);
  const { data: projects } = useProjects();

  const [runOpen, setRunOpen] = useState(false);
  const [projectId, setProjectId] = useState<number | null>(null);
  const activeProject = projectId ?? projects?.[0]?.id ?? null;
  const [runMode, setRunMode] = useState<"case" | "suite">("case");
  const { data: cases } = useCases(activeProject);
  const { data: envs } = useEnvironments(activeProject);
  const { data: suites } = useSuites(activeProject);

  const [selectedCases, setSelectedCases] = useState<number[]>([]);
  const [selectedSuite, setSelectedSuite] = useState<number | null>(null);
  // 选用例时的二级类型过滤：接口用例 / UI 用例（需求 §3.13 分类选择器）
  const [caseFilter, setCaseFilter] = useState<"api" | "ui">("api");
  // 环境默认选第一个（与套件/性能计划共用 hook）：默认「不指定」没有 base_url，相对路径拼不出地址。
  const [envId, setEnvId] = useDefaultEnv(activeProject, envs);
  const [runName, setRunName] = useState("");
  const [workers, setWorkers] = useState(1);
  const [running, setRunning] = useState(false);

  // 实时执行面板。live 为 null 表示没有正在跟的执行。
  const [live, setLive] = useState<{
    recordId: number;
    total: number;
    done: number;
    passed: number;
    failed: number;
    skipped: number;
    /** 逐条到达的用例结果，倒序展示（最新在上） */
    cases: { name: string; status: string; error?: string; duration_ms?: number }[];
    notes: string[];
    finished: boolean;
    error?: string;
  } | null>(null);
  // 关窗/卸载要能掐断 fetch 流，否则后端总线上挂着没人读的队列
  const liveAbort = useRef<AbortController | null>(null);

  useEffect(() => () => liveAbort.current?.abort(), []);


  const [resultOpen, setResultOpen] = useState(false);
  const [previewImage, setPreviewImage] = useState<string | null>(null);
  const [reportPreview, setReportPreview] = useState<{ html: string; url: string; title: string } | null>(null);
  const [reportPreviewLoading, setReportPreviewLoading] = useState(false);
  const [lastResult, setLastResult] = useState<{
    status: string;
    total: number;
    passed: number;
    failed: number;
    // 参数化后跳过是常态（行未启用 / 预期失败 / 空数据集），不显出来会让 通过+失败≠总数
    skipped?: number;
    results: CaseResult[];
    // 参数化数据集展开/截断提示（§3.7）；历史记录回看时后端不返回，故可选
    notes?: string[];
    // HTML 报告（§3.14）：URL + 来源（xhtml=真 pytest-xhtml / builtin=平台自绘）
    report_html?: string | null;
    report_html_kind?: string | null;
  } | null>(null);

  function toggleCase(id: number) {
    setSelectedCases((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]
    );
  }

  /** SSE 帧 → 面板状态。放在组件外层是为了让 handleRun 与将来的"跟随已有执行"共用。 */
  function applyLiveEvent(evt: ExecStreamEvent) {
    setLive((prev) => {
      if (!prev) return prev;
      if (evt.event === "started" || evt.event === "accepted") {
        return {
          ...prev,
          total: evt.total ?? prev.total,
          notes: evt.notes?.length ? evt.notes : prev.notes,
        };
      }
      if (evt.event === "step") {
        const c = evt.case ?? {};
        return {
          ...prev,
          // 计数一律用后端下发的累计值，不在前端自增：断线重连会重放历史帧，自增会翻倍
          done: evt.index ?? prev.done,
          total: evt.total ?? prev.total,
          passed: evt.passed ?? prev.passed,
          failed: evt.failed ?? prev.failed,
          skipped: evt.skipped ?? prev.skipped,
          cases: [
            {
              name: c.name ?? "(未命名)",
              status: c.status ?? "unknown",
              error: c.error,
              duration_ms: c.duration_ms,
            },
            ...prev.cases,
          ],
        };
      }
      if (evt.event === "done") {
        return {
          ...prev,
          finished: true,
          total: evt.total ?? prev.total,
          passed: evt.passed ?? prev.passed,
          failed: evt.failed ?? prev.failed,
          skipped: evt.skipped ?? prev.skipped,
          error: evt.error,
        };
      }
      return prev;
    });
  }

  async function handleRun() {
    if (runMode === "suite" ? !selectedSuite : selectedCases.length === 0) return;
    setRunning(true);
    try {
      // 走异步端点：先拿 record_id 再连流。同步 runTests 要等整场跑完，连上来只剩一帧 done。
      const started = await runTestsAsync({
        name: runName || undefined,
        case_ids: runMode === "case" ? selectedCases : undefined,
        suite_id: runMode === "suite" ? selectedSuite ?? undefined : undefined,
        env_id: envId ?? undefined,
        workers,
      });

      setLive({
        recordId: started.record_id,
        total: started.total,
        done: 0,
        passed: 0,
        failed: 0,
        skipped: 0,
        cases: [],
        notes: [],
        finished: false,
      });
      setRunOpen(false);
      setSelectedCases([]);
      setSelectedSuite(null);
      setRunName("");

      liveAbort.current?.abort();
      const ac = new AbortController();
      liveAbort.current = ac;

      // 不 await：让弹窗先渲染出来，流在后台喂事件
      streamExecRecord(started.record_id, applyLiveEvent, ac.signal)
        .catch((e) => {
          if (ac.signal.aborted) return; // 用户自己关的，不算错误
          setLive((prev) =>
            prev ? { ...prev, finished: true, error: e instanceof Error ? e.message : "实时日志中断" } : prev
          );
        })
        .finally(() => {
          // 收尾/断流都刷新列表。必须走 invalidateExecRecords：分页 key 带 ?query，裸 mutate 匹配不上。
          void invalidateExecRecords();
        });
    } catch (e) {
      toastError("执行失败：" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setRunning(false);
    }
  }

  async function openReportPreview(url: string, title: string) {
    setReportPreviewLoading(true);
    try {
      const html = await fetchAuthenticatedReport(url);
      setReportPreview({ html, url, title });
    } catch (error) {
      toastError("读取报告失败：" + (error instanceof Error ? error.message : "未知错误"));
    } finally {
      setReportPreviewLoading(false);
    }
  }

  async function openResult(recordId: number) {
    try {
      const detail = await getExecRecord(recordId);
      setLastResult(detail as unknown as typeof lastResult);
      setResultOpen(true);
    } catch (error) {
      toastError("读取执行结果失败：" + (error instanceof Error ? error.message : "未知错误"));
    }
  }

  async function handleDelete(record: ExecRecord) {
    if (!confirm(`删除执行记录「${record.name}」？报告与截图会一并清除，且不可恢复。`)) return;
    try {
      await deleteExecRecord(record.id);
      // 删的可能是本页最后一条：留在空页会一直显示"暂无数据"，回退一页。
      if (pageData && pageData.items.length === 1 && page > 1) setPage(page - 1);
    } catch (e) {
      apiError(e, "删除失败");
    }
  }

  // 深链：铃铛里点一条执行通知就带着 ?record=<id> 进来，直接展开那次结果。
  // 用 ref 记已处理过的值，免得 openResult 里的 setState 重跑 effect 把弹窗反复重开。
  const deepRecord = useDeepLinkParam("record");
  const handledRecordRef = useRef<string | null>(null);
  useEffect(() => {
    if (!deepRecord || handledRecordRef.current === deepRecord) return;
    handledRecordRef.current = deepRecord;
    const id = Number(deepRecord);
    if (Number.isFinite(id) && id > 0) void openResult(id);
    // openResult 是组件内的稳定闭包，只依赖参数值变化触发
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [deepRecord]);

  const columns: Column<ExecRecord>[] = [
    {
      key: "name",
      title: "执行名称",
      render: (r) => <span className="font-medium text-foreground">{r.name}</span>,
    },
    {
      key: "target_type",
      title: "类型",
      width: "80px",
      render: (r) => (
        <span className="rounded bg-muted px-2 py-0.5 text-small text-muted-foreground">
          {r.target_type === "suite" ? "套件" : "用例"}
        </span>
      ),
    },
    { key: "status", title: "状态", width: "110px", render: (r) => <StatusBadge status={r.status} /> },
    {
      key: "result",
      title: "结果",
      render: (r) => (
        <span className="text-small tnum">
          <span className="text-success">{r.passed} 通过</span>
          {r.failed > 0 && <span className="ml-2 text-destructive">{r.failed} 失败</span>}
          {r.skipped > 0 && <span className="ml-2 text-muted-foreground">{r.skipped} 跳过</span>}
          <span className="ml-2 text-muted-foreground">/ 共 {r.total}</span>
        </span>
      ),
    },
    {
      key: "duration_ms",
      title: "耗时",
      width: "90px",
      render: (r) => <span className="tnum text-muted-foreground">{(r.duration_ms / 1000).toFixed(2)}s</span>,
    },
    {
      key: "triggered_by",
      title: "触发",
      width: "80px",
      render: (r) => <span className="text-muted-foreground">{triggerLabel(r.triggered_by)}</span>,
    },
    {
      key: "created_at",
      title: "执行时间",
      width: "160px",
      render: (r) => (
        <span className="tnum text-caption text-muted-foreground">{formatDateTime(r.created_at)}</span>
      ),
    },
    {
      key: "actions",
      title: "操作",
      width: "150px",
      render: (r) => (
        <div className="flex items-center gap-1">
          {/* HTML 报告（§3.14）。只在真有文件时出现（老记录没有报告，画死链更糟）。builtin 用 FileWarning 图标区分「平台自绘」与「pytest 真报告」。 */}
          {r.report_html && (
            <button
              type="button"
              onClick={() => void openReportPreview(r.report_html!, r.report_html_kind === "builtin" ? "平台自绘报告" : "pytest-xhtml 报告")}
              disabled={reportPreviewLoading}
              title={
                r.report_html_kind === "builtin"
                  ? "平台自绘报告（本次执行未走 pytest，非 pytest-xhtml 产物）"
                  : "打开 pytest-xhtml 报告"
              }
              className="inline-flex h-7 w-7 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-muted/50 hover:text-foreground disabled:opacity-50"
              aria-label={r.report_html_kind === "builtin" ? "打开平台自绘报告" : "打开 pytest-xhtml 报告"}
            >
              {r.report_html_kind === "builtin" ? (
                <FileWarning className="h-3.5 w-3.5 text-warning" />
              ) : (
                <FileText className="h-3.5 w-3.5" />
              )}
            </button>
          )}
          <Button size="sm" variant="ghost" title="查看结果" onClick={() => openResult(r.id)}>
            <Eye className="h-3.5 w-3.5 text-muted-foreground" />
          </Button>
          <Button size="sm" variant="ghost" title="删除" onClick={() => handleDelete(r)}>
            <Trash2 className="h-3.5 w-3.5 text-destructive" />
          </Button>
        </div>
      ),
    },
  ];

  return (
    <div className="space-y-10 lg:space-y-14">
      <PageHeader
        eyebrow="02 / 执行"
        title="执行记录"
        description="选择用例真实执行，查看执行历史与结果"
        actions={
          <Button onClick={() => setRunOpen(true)}>
            <Play className="h-4 w-4" /> 新建执行
          </Button>
        }
      />

      {projects && projects.length === 0 ? (
        <NoProjectGuide feature="执行记录" />
      ) : (
      <>
      {/* 过滤（§1.12g）。分页解决了"看不到全部"，但"找某条特定记录"仍要靠翻页 ——
          这张表只增不减，翻页找一条几周前的执行是不现实的。
          取值域用 `Select` 而不是自由输入：后端会**校验**它们（域外直接 400），
          自由输入抄错一个值不是"少一个选项"，而是"选它就报错"。
          `name` 是开放集合（子串匹配）→ 自由输入。 */}
      <Card className="space-y-4 p-4">
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <LabeledSelect
            label="状态"
            value={draft.status}
            onChange={(v) => setDraft((d) => ({ ...d, status: v }))}
            options={EXEC_STATUS_OPTIONS.map((v) => ({ value: v, label: statusLabel(v) }))}
          />
          <LabeledSelect
            label="目标类型"
            value={draft.target_type}
            onChange={(v) => setDraft((d) => ({ ...d, target_type: v }))}
            options={EXEC_TARGET_TYPE_OPTIONS.map((v) => ({
              value: v,
              label: v === "case" ? "用例" : "套件",
            }))}
          />
          <LabeledSelect
            label="触发方式"
            value={draft.triggered_by}
            onChange={(v) => setDraft((d) => ({ ...d, triggered_by: v }))}
            // 文案复用 `lib/utils.ts::triggerLabel`（与列表那一列同源）
            options={EXEC_TRIGGERED_BY_OPTIONS.map((v) => ({ value: v, label: triggerLabel(v) }))}
          />
          <LabeledInput
            label="名称（子串）"
            placeholder="如 登录，留空不限"
            value={draft.name}
            onChange={(v) => setDraft((d) => ({ ...d, name: v }))}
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

      <BulkToolbar selection={bulk} actions={[{
        label: "批量删除", danger: true,
        eligible: (row) => !["pending", "queued", "running"].includes(row.status),
        confirm: (rows) => `确定删除当前页所选 ${rows.length} 条执行记录？关联报告与截图会一并清除，排队中及运行中的记录不参与删除，且不可恢复。`,
        run: (row) => deleteExecRecord(row.id),
      }]} />

      {isLoading ? (
        <Card className="p-10 text-center text-small text-muted-foreground">加载中…</Card>
      ) : (pageData?.total ?? 0) === 0 ? (
        // 判据用全量条数而非本页条数：分页后"本页为空"≠"库里没有"（末页删光时说"还没有记录"是假话）。
        <EmptyState
          // 有筛选条件时不能说"还没有执行记录"：真相是条件没匹配上，别让用户以为库空了。
          title={
            appliedCount > 0
              ? `没有匹配的执行记录（已应用 ${appliedCount} 个筛选条件）`
              : "还没有执行记录"
          }
          action={
            appliedCount > 0 ? (
              <Button variant="default" onClick={resetFilters}>
                清空筛选条件
              </Button>
            ) : (
              <Button onClick={() => setRunOpen(true)}>
                <Play className="h-4 w-4" /> 新建执行
              </Button>
            )
          }
        />
      ) : (
        <>
          <Table columns={columns} data={records ?? []} selection={bulk} />
          <Pagination
            page={pageData?.page ?? page}
            pageSize={pageData?.page_size ?? pageSize}
            total={pageData?.total ?? 0}
            pages={pageData?.pages ?? 0}
            onPageChange={setPage}
            onPageSizeChange={(n) => {
              // 改每页条数必须回第 1 页：留在第 5 页换页大小会显示无关数据。
              setPageSize(n);
              setPage(1);
            }}
          />
        </>
      )}

      {/* 新建执行 */}
      <Modal
        open={runOpen}
        onClose={() => setRunOpen(false)}
        title="新建执行"
        width="max-w-2xl"
        footer={
          <>
            <Button variant="default" onClick={() => setRunOpen(false)}>
              取消
            </Button>
            <Button
              onClick={handleRun}
              disabled={running || (runMode === "suite" ? !selectedSuite : selectedCases.length === 0)}
            >
              {running ? (
                <>
                  <Loader2 className="h-4 w-4 animate-spin" /> 执行中…
                </>
              ) : (
                <>
                  <Play className="h-4 w-4" />{" "}
                  {runMode === "suite"
                    ? selectedSuite
                      ? "执行套件"
                      : "选择套件"
                    : `执行 (${selectedCases.length})`}
                </>
              )}
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">执行名称</label>
            <Input
              className="w-full"
              value={runName}
              onChange={(e) => setRunName(e.target.value)}
              placeholder="可选，默认自动命名"
            />
          </div>
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <div>
              <label className="mb-1.5 block text-small text-muted-foreground">项目</label>
              <Select
                className="w-full"
                value={activeProject ?? ""}
                onChange={(e) => {
                  setProjectId(Number(e.target.value));
                  setSelectedCases([]);
                  setSelectedSuite(null);
                  setEnvId(null);
                }}
              >
                {projects?.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
              </Select>
            </div>
            <div>
              <label className="mb-1.5 block text-small text-muted-foreground">环境</label>
              <Select
                className="w-full"
                value={envId ?? ""}
                onChange={(e) => setEnvId(e.target.value ? Number(e.target.value) : null)}
              >
                <option value="">不指定</option>
                {envs?.map((en) => (
                  <option key={en.id} value={en.id}>
                    {en.name}
                  </option>
                ))}
              </Select>
              {envId === null && (
                <p className="mt-1 text-caption text-faint-foreground">
                  不指定环境时没有 base_url，接口的相对路径拼不出完整地址。
                </p>
              )}
            </div>
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">并发线程</label>
            <Select className="w-full" value={workers} onChange={(e) => setWorkers(Number(e.target.value))}>
              {[1, 2, 4, 8, 16].map((count) => (
                <option key={count} value={count}>{count} {count === 1 ? "（顺序执行）" : "个 worker"}</option>
              ))}
            </Select>
            <p className="mt-1 text-caption text-faint-foreground">
              跨用例传递全局变量时请选择 1；并发模式适用于相互独立的用例，单个用例内部步骤仍按顺序执行。
            </p>
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">执行对象</label>
            <Segmented
              className="w-full"
              options={[
                { value: "case", label: "用例（可多选）" },
                { value: "suite", label: "用例套件" },
              ]}
              value={runMode}
              onChange={(v) => {
                setRunMode(v);
                setSelectedCases([]);
                setSelectedSuite(null);
              }}
            />
          </div>
          {runMode === "case" ? (
            <div>
              <div className="mb-1.5 flex items-center justify-between">
                <label className="text-small text-muted-foreground">
                  选择用例（已选 {selectedCases.length}）
                </label>
              </div>
              {/* 二级类型选择器：按用例类型分桶（接口用例 / UI 用例） */}
              <div className="mb-2">
                <Segmented
                  className="w-full"
                  options={[
                    { value: "api", label: "接口用例" },
                    { value: "ui", label: "UI 用例" },
                  ]}
                  value={caseFilter}
                  onChange={(v) => setCaseFilter(v as "api" | "ui")}
                />
              </div>
              <div className="max-h-56 space-y-0.5 overflow-y-auto rounded-lg border border-border p-2">
                {(() => {
                  const filtered = (cases ?? []).filter((c) =>
                    caseFilter === "ui" ? c.case_type === "ui" : c.case_type !== "ui",
                  );
                  if ((cases ?? []).length === 0) {
                    return <div className="py-6 text-center text-small text-muted-foreground">该项目暂无用例</div>;
                  }
                  if (filtered.length === 0) {
                    return (
                      <div className="py-6 text-center text-small text-muted-foreground">
                        该项目下无{caseFilter === "ui" ? "UI" : "接口"}用例
                      </div>
                    );
                  }
                  return filtered.map((c) => (
                    <label
                      key={c.id}
                      className="flex cursor-pointer items-center gap-2.5 rounded px-2 py-1.5 transition-colors hover:bg-muted/50"
                    >
                      <input
                        type="checkbox"
                        checked={selectedCases.includes(c.id)}
                        onChange={() => toggleCase(c.id)}
                        className="accent-foreground"
                      />
                      <span className="text-body text-foreground">{c.name}</span>
                      <span className="rounded bg-muted px-1.5 py-0.5 text-caption text-muted-foreground">
                        {c.case_type === "ui" ? "UI" : "API"}
                      </span>
                      {c.method && (
                        <span className="ml-auto font-mono text-caption text-muted-foreground">
                          {c.method} {c.url}
                        </span>
                      )}
                    </label>
                  ));
                })()}
              </div>
            </div>
          ) : (
            <div>
              <label className="mb-1.5 block text-small text-muted-foreground">选择套件</label>
              <div className="max-h-56 space-y-0.5 overflow-y-auto rounded-lg border border-border p-2">
                {!suites || suites.length === 0 ? (
                  <div className="py-6 text-center text-small text-muted-foreground">该项目暂无套件</div>
                ) : (
                  suites.map((s: SuiteItem) => (
                    <label
                      key={s.id}
                      className="flex cursor-pointer items-center gap-2.5 rounded px-2 py-1.5 transition-colors hover:bg-muted/50"
                    >
                      <input
                        type="radio"
                        name="suite"
                        checked={selectedSuite === s.id}
                        onChange={() => setSelectedSuite(s.id)}
                        className="accent-foreground"
                      />
                      <span className="text-body text-foreground">{s.name}</span>
                      <span className="ml-auto text-caption text-muted-foreground">{s.case_count} 用例</span>
                    </label>
                  ))
                )}
              </div>
            </div>
          )}
        </div>
      </Modal>

      {/* 实时执行日志。执行一开始就弹出来，逐条追加，done 后原地变成汇总 */}
      <Modal
        open={live !== null}
        onClose={() => {
          // 关掉面板就掐断流：后端总线的历史缓存还在，回头点记录能看到完整结果
          liveAbort.current?.abort();
          setLive(null);
        }}
        title={live?.finished ? "执行完成" : "正在执行"}
        width="max-w-2xl"
        footer={
          <div className="flex items-center gap-2">
            {live?.finished && (
              <Button
                variant="primary"
                onClick={() => {
                  const id = live.recordId;
                  setLive(null);
                  void openResult(id);
                }}
              >
                查看完整结果
              </Button>
            )}
            <Button
              onClick={() => {
                liveAbort.current?.abort();
                setLive(null);
              }}
            >
              {live?.finished ? "关闭" : "后台继续执行"}
            </Button>
          </div>
        }
      >
        {live && (
          <div className="space-y-3">
            <div className="flex items-center gap-2 text-small">
              {live.finished ? (
                live.failed > 0 || live.error ? (
                  <XCircle className="h-4 w-4 text-destructive" />
                ) : (
                  <CheckCircle2 className="h-4 w-4 text-success" />
                )
              ) : (
                <Loader2 className="h-4 w-4 animate-spin text-foreground" />
              )}
              <span className="font-mono">
                {live.done} / {live.total}
              </span>
              <span className="text-success">通过 {live.passed}</span>
              <span className="text-destructive">失败 {live.failed}</span>
              {live.skipped > 0 && <span className="text-faint-foreground">跳过 {live.skipped}</span>}
              <span className="ml-auto text-caption text-faint-foreground">记录 #{live.recordId}</span>
            </div>

            {/* 进度条：总数为 0 时不画，免得出现一条永远满的假进度 */}
            {live.total > 0 && (
              <div className="h-1.5 w-full overflow-hidden rounded-full bg-faint">
                <div
                  className="h-full rounded-full bg-accent transition-all duration-300"
                  style={{ width: `${Math.min(100, (live.done / live.total) * 100)}%` }}
                />
              </div>
            )}

            {live.error && (
              <div className="rounded-lg border border-destructive/40 bg-destructive/10 p-2 text-caption text-destructive">
                {live.error}
              </div>
            )}

            {live.notes.length > 0 && (
              <ul className="space-y-1 text-caption text-muted-foreground">
                {live.notes.map((n, i) => (
                  <li key={i}>· {n}</li>
                ))}
              </ul>
            )}

            <div className="max-h-80 space-y-1 overflow-y-auto">
              {live.cases.length === 0 ? (
                <p className="py-4 text-center text-caption text-faint-foreground">
                  {live.finished ? "本次执行没有产生用例结果" : "等待第一条用例结果…"}
                </p>
              ) : (
                live.cases.map((c, i) => (
                  <div
                    key={`${live.cases.length - i}-${c.name}`}
                    className="flex items-start gap-2 rounded-lg px-2 py-1.5 text-small odd:bg-faint/40"
                  >
                    {c.status === "passed" ? (
                      <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-success" />
                    ) : c.status === "skipped" ? (
                      <MinusCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-faint-foreground" />
                    ) : (
                      <XCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-destructive" />
                    )}
                    <div className="min-w-0 flex-1">
                      <div className="flex items-baseline gap-2">
                        <span className="truncate">{c.name}</span>
                        {typeof c.duration_ms === "number" && (
                          <span className="shrink-0 text-caption text-faint-foreground">
                            {c.duration_ms}ms
                          </span>
                        )}
                      </div>
                      {c.error && (
                        <p className="break-all text-caption text-destructive">{c.error}</p>
                      )}
                    </div>
                  </div>
                ))
              )}
            </div>
          </div>
        )}
      </Modal>


      {/* 结果详情 */}
      <Modal
        open={resultOpen}
        onClose={() => setResultOpen(false)}
        title="执行结果"
        width="max-w-2xl"
        footer={<Button onClick={() => setResultOpen(false)}>关闭</Button>}
      >
        {lastResult && (
          <div className="space-y-4">
            <div className="flex flex-wrap items-center gap-4 rounded-lg bg-muted/50 p-3 text-body">
              <StatusBadge status={lastResult.status} />
              <span className="tnum text-success">{lastResult.passed} 通过</span>
              <span className="tnum text-destructive">{lastResult.failed} 失败</span>
              {!!lastResult.skipped && (
                <span className="tnum text-muted-foreground">{lastResult.skipped} 跳过</span>
              )}
              <span className="tnum text-muted-foreground">共 {lastResult.total}</span>
            </div>
            {/* 计划期提示：参数化展开条数 / 数据集截断 / 装载了几个接口夹具，都不静默。
                这些提示随记录落库（execution_records.notes），所以事后点开历史记录、
                或从铃铛深链进来，同样看得到。 */}
            {lastResult.notes && lastResult.notes.length > 0 && (
              <ul className="space-y-1 rounded-lg border border-border bg-muted/30 p-3 text-small text-muted-foreground">
                {lastResult.notes.map((n, i) => (
                  <li key={i}>· {n}</li>
                ))}
              </ul>
            )}
            {/* HTML 报告入口（§3.14）。来源必须写在脸上：pytest-xhtml 只在
                workers=1 且装了插件时产出，其余路径是平台自绘，字段与样式都不一样。 */}
            {lastResult.report_html && (
              <div className="flex flex-wrap items-center gap-2.5 rounded-lg border border-border bg-muted/30 p-3 text-small">
                <button
                  type="button"
                  onClick={() => void openReportPreview(lastResult.report_html!, lastResult.report_html_kind === "builtin" ? "平台自绘报告" : "pytest-xhtml 报告")}
                  disabled={reportPreviewLoading}
                  data-ui-control="segmented"
                  className="inline-flex items-center gap-1.5 rounded-md border border-border px-2.5 py-1 text-foreground transition-colors hover:bg-muted/50 disabled:opacity-50"
                >
                  {lastResult.report_html_kind === "builtin" ? (
                    <FileWarning className="h-3.5 w-3.5 text-warning" />
                  ) : (
                    <FileText className="h-3.5 w-3.5" />
                  )}
                  打开 HTML 报告
                </button>
                <span className="text-muted-foreground">
                  {lastResult.report_html_kind === "builtin"
                    ? "平台自绘（本次执行未走 pytest，非 pytest-xhtml 产物）"
                    : "pytest-xhtml 执行期产出"}
                </span>
              </div>
            )}
            <div className="max-h-72 space-y-2 overflow-y-auto">
              {lastResult.results.map((r, ri) => (
                // 参数化展开后同一 case_id 会出现多条，key 必须带序号
                <div key={`${r.case_id}-${ri}`} className="rounded-lg border border-border p-3">
                  <div className="flex items-center gap-2">
                    {r.status === "passed" ? (
                      <CheckCircle2 className="h-4 w-4 text-success" />
                    ) : r.status === "skipped" ? (
                      // 跳过不是失败：行未启用/预期失败/空数据集都会走到这里，画红叉会让人误以为炸了。
                      <MinusCircle className="h-4 w-4 text-muted-foreground" />
                    ) : (
                      <XCircle className="h-4 w-4 text-destructive" />
                    )}
                    <span className="font-medium text-foreground">{r.name}</span>
                    {r.param_xpass && (
                      <span
                        className="inline-flex shrink-0 rounded bg-warning/15 px-1.5 py-0.5 text-caption text-warning"
                        title="标了预期失败却通过了"
                      >
                        XPASS
                      </span>
                    )}
                    <span className="ml-auto tnum text-caption text-muted-foreground">
                      {(r.duration_ms / 1000).toFixed(2)}s
                    </span>
                  </div>
                  {r.error && (
                    <div
                      className={
                        r.status === "skipped"
                          ? "mt-1.5 whitespace-pre-line text-small text-muted-foreground"
                          : "mt-1.5 whitespace-pre-line text-small text-destructive"
                      }
                    >
                      {r.error}
                    </div>
                  )}
                  {r.param_note && (
                    <div className="mt-1.5 whitespace-pre-line text-small text-warning">
                      {r.param_note}
                    </div>
                  )}
                  {/* 前置被跳过：挂在步骤之前（前置跑在用例本体之前，位置跟时序走）。
                      用琥珀而不是红——用例是真通过了，画成红的会让人以为炸了。 */}
                  {r.pre_skipped && (
                    <div className="mt-1.5 whitespace-pre-line text-small text-warning">
                      前置脚本被跳过：{r.pre_skipped}
                    </div>
                  )}
                  {r.steps?.map((s, i) => (
                    <div key={i} className="mt-1 pl-6 text-small text-muted-foreground">
                      {s.status === "passed" ? "✓" : s.status === "skipped" ? "○" : "✗"} {s.name}
                      {typeof s.duration_ms === "number" && s.duration_ms > 0 && (
                        <span className="ml-1.5 text-muted-foreground/60">{s.duration_ms}ms</span>
                      )}
                      {/* 定位器与入参：排查时真正要看的是用的哪个表达式、填进去什么值（xpath 写错 / 变量没取到值只能从这两行看出）。成功步骤也显示，作对照。 */}
                      {(s.locator || s.value) && (
                        <span className="mt-0.5 block pl-4 font-mono text-[11px] leading-relaxed text-muted-foreground/70">
                          {s.locator && <span className="block break-all">定位器: {s.locator}</span>}
                          {s.value && <span className="block break-all">值: {s.value}</span>}
                        </span>
                      )}
                      {/* UI 步骤的失败原因是多行的（超时 + 定位器 + 现场诊断），
                          挤成一行会把「为什么失败」埋掉，所以按原样换行显示。 */}
                      {s.error && (
                        <span className="mt-0.5 block whitespace-pre-line pl-4 text-destructive">
                          {s.error}
                        </span>
                      )}
                      {s.artifacts?.filter((artifact) => artifact.type === "screenshot").map((artifact) => (
                        <button
                          key={artifact.url}
                          type="button"
                          onClick={() => setPreviewImage(artifact.url)}
                          className="group relative ml-6 mt-2 block h-20 w-32 overflow-hidden rounded-md border border-border bg-muted focus:outline-none focus:ring-2 focus:ring-ring"
                          aria-label="放大执行截图"
                          title="点击放大"
                        >
                          <AuthenticatedScreenshot
                            sourceUrl={artifact.url}
                            alt="执行截图缩略图"
                            className="h-full w-full object-cover transition-transform group-hover:scale-105"
                          />
                          <span className="absolute inset-0 flex items-center justify-center bg-black/0 text-white opacity-0 transition group-hover:bg-black/30 group-hover:opacity-100">
                            <ZoomIn className="h-4 w-4" />
                          </span>
                        </button>
                      ))}
                    </div>
                  ))}
                </div>
              ))}
            </div>
          </div>
        )}
      </Modal>

      <Modal
        open={!!previewImage}
        onClose={() => setPreviewImage(null)}
        title="执行截图预览"
        width="max-w-6xl"
        footer={<Button onClick={() => setPreviewImage(null)}>关闭</Button>}
      >
        {previewImage ? (
          <div className="flex max-h-[72vh] items-center justify-center overflow-auto rounded-lg bg-black/90 p-3">
            <AuthenticatedScreenshot
              sourceUrl={previewImage}
              alt="放大的执行截图"
              className="max-h-[68vh] max-w-full object-contain"
            />
          </div>
        ) : null}
      </Modal>

      <Modal
        open={!!reportPreview}
        onClose={() => setReportPreview(null)}
        title={reportPreview?.title ?? "HTML报告预览"}
        width="max-w-7xl"
        footer={<Button onClick={() => setReportPreview(null)}>关闭</Button>}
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
      </>
      )}

    </div>
  );
}


/** 带标签的输入框。与审计页 / 计量页那份同形 —— 全站列表页的过滤表单共用一种写法。 */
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
