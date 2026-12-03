"use client";

import { useEffect, useState } from "react";
import { Search, RotateCcw, ScrollText, ShieldAlert, Download } from "lucide-react";
import {
  PageHeader,
  Button,
  Card,
  Input,
  Select,
  Table,
  Pagination,
  EmptyState,
  ErrorBanner,
  Modal,
  type Column,
} from "@/components/ui";
import { BulkCheckbox, useBulkSelection } from "@/components/ui/BulkActions";
import { DEFAULT_PAGE_SIZE } from "@/lib/swr";
import { apiErrorMessage } from "@/lib/api";
import { cn, formatDateTime } from "@/lib/utils";
import {
  useAuditLogs,
  useUrlFilters,
  outcomeLabel,
  actorLabel,
  actorTypeLabel,
  targetLabel,
  activeFilterCount,
  buildAuditExportUrl,
  buildSelectedAuditExportUrl,
  downloadCsv,
  type ExportFormat,
  toIsoFromLocalInput,
  AUDIT_OUTCOMES,
  AUDIT_ACTOR_TYPES,
  type AuditFilters,
  type AuditLogItem,
} from "@/lib/hooks";

/**
 * 操作审计（§1.12e · PRD `OBS-01`）。
 *
 * ## 这个页面为什么必须存在
 *
 * §1.12b 把后端做完了：`GET /api/v1/audit-logs`（分页 + 十一个过滤参数）、
 * `audit:view` 权限点、`audit_logs` 表、中间件兜底 + 端点标注。
 * 但当时**没有菜单也没有页面** —— 管理员在角色页勾得到 `audit:view`，
 * 勾完却没有任何入口能点进去，审计数据只能连库敲 SQL 才看得到。
 * 后端能力齐备、UI 够不到，等于这个功能不存在。
 *
 * ## 三个刻意的界面决定
 *
 * **① 无权限不是"空列表"。** 这个页面对非超管是"菜单里不出现"，但直连 URL
 * 仍会进来 —— 那时接口回 403。若按"没数据"渲染，用户看到的是"一条审计都没有"，
 * 与"你没有权限看"是完全不同的两件事（前者意味着系统没有发生过任何写操作）。
 * 所以错误一律走 `ErrorBanner` 显示后端那句「无权限：audit:view」。
 *
 * **② 空结果要区分"库里没有"与"筛选没匹配"。** 审计页的误读代价特别高：
 * 筛了个拼错的 `action` 得到空列表，看上去就是"这段时间没人做过这个动作"，
 * 于是放心了。所以空态会把**已应用的筛选条件**列出来。
 *
 * **③ 时间筛选必须转成带时区的 ISO。** `<input type="datetime-local">` 给的是
 * 不带偏移量的本地时间串，后端按 **UTC** 解释它 —— 直接发出去就是 8 小时时差，
 * "今天 10 点之后"变成"今天 18 点之后"，查出来空一片。转换收口在
 * `toIsoFromLocalInput`。
 *
 * ## 过滤条件用「查询」按钮而不是即时生效
 *
 * 八个筛选项里六个是文本，即时生效会在打字过程中连发请求（"admin" 六个字母
 * 六次查询）。草稿态 + 一次提交更可预测；提交时**必须回第 1 页** ——
 * 换了筛选条件还停在第 5 页，用户会看到一片空白并以为"没有记录"。
 */
export default function AuditPage() {
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState<number>(DEFAULT_PAGE_SIZE);

  // 草稿（表单里的值）与已生效的筛选条件分开：见上面第 4 段。
  // `useUrlFilters` 额外把草稿同步进 URL（刷新/分享不丢条件，见 hooks/urlFilters.ts）。
  const { draft, setDraft, filters, apply: applyFilters, reset: resetFilters } =
    useUrlFilters({
      emptyDraft: {
        outcome: "",
        actor_type: "",
        method: "",
        action: "",
        path: "",
        request_id: "",
        startLocal: "",
        endLocal: "",
      },
      emptyFilters: {},
      toFilters: (d): AuditFilters => ({
        outcome: d.outcome,
        actor_type: d.actor_type,
        method: d.method,
        action: d.action,
        path: d.path,
        request_id: d.request_id,
        // 空输入框 → undefined（整个条件不出现），不是空串
        start: toIsoFromLocalInput(d.startLocal),
        end: toIsoFromLocalInput(d.endLocal),
      }),
    });
  const { data: pageData, error, isLoading } = useAuditLogs(filters, page, pageSize);
  const selection = useBulkSelection(pageData?.items ?? [], JSON.stringify([filters, page, pageSize]));

  // 越界自动回退：在末页改窄筛选条件后 `page` 会指向空页。
  // 后端**刻意**不报 404（翻到最后一页后又删了几条，报错比空列表更让人困惑），
  // 所以按它给的 `pages` 把页码拉回来，而不是把空页当成"没有数据"。
  useEffect(() => {
    if (!pageData) return;
    if (pageData.pages > 0 && page > pageData.pages) setPage(pageData.pages);
  }, [pageData, page]);

  function apply() {
    applyFilters();
    setPage(1);
  }

  function reset() {
    resetFilters();
    setPage(1);
  }

  const appliedCount = activeFilterCount(filters);
  const [detail, setDetail] = useState<AuditLogItem | null>(null);

  // 导出（§1.12h）。与列表**共用同一个 `filters`** —— 导出的就是"当前筛选"，
  // 而不是全表；这也让"导出与列表筛出来的不是同一批"这类不一致不可能发生。
  const [exporting, setExporting] = useState(false);
  const [exportErr, setExportErr] = useState("");

  async function exportFile(format: ExportFormat, selected = false) {
    setExportErr("");
    setExporting(true);
    try {
      const url = selected
        ? buildSelectedAuditExportUrl(selection.rows.map((row) => row.id), format)
        : buildAuditExportUrl(filters, format);
      await downloadCsv(url, `${selected ? "audit-selected" : "audit-logs"}.${format}`);
    } catch (e) {
      // 失败原因（**超上限要缩小范围**、没权限）全在后端那句 message 里 ——
      // 这正是 `downloadCsv` 刻意走 fetch 而不是 axios 的原因。
      setExportErr(e instanceof Error ? e.message : "导出失败");
    } finally {
      setExporting(false);
    }
  }

  const columns: Column<AuditLogItem>[] = [
    {
      key: "select",
      title: "",
      width: "44px",
      render: (r) => (
        <BulkCheckbox checked={selection.selected.has(r.id)} onChange={() => selection.toggle(r.id)} label={`选择审计记录 #${r.id}`} disabled={exporting} />
      ),
    },
    {
      key: "created_at",
      title: "时间",
      width: "160px",
      render: (r) => (
        <span className="tnum text-caption text-muted-foreground">
          {formatDateTime(r.created_at)}
        </span>
      ),
    },
    {
      key: "outcome",
      title: "结果",
      width: "92px",
      render: (r) => <OutcomeBadge outcome={r.outcome} />,
    },
    {
      key: "actor",
      title: "操作者",
      width: "130px",
      render: (r) => (
        <span className="text-foreground" title={actorTypeLabel(r.actor_type)}>
          {actorLabel(r)}
        </span>
      ),
    },
    {
      key: "action",
      title: "动作",
      width: "150px",
      render: (r) =>
        r.action ? (
          <span className="font-mono text-caption text-foreground">{r.action}</span>
        ) : (
          <span className="text-caption text-faint-foreground">—</span>
        ),
    },
    {
      key: "target",
      title: "目标",
      width: "140px",
      render: (r) => {
        const text = targetLabel(r);
        return text ? (
          <span className="font-mono text-caption text-muted-foreground">{text}</span>
        ) : (
          <span className="text-caption text-faint-foreground">—</span>
        );
      },
    },
    {
      key: "request",
      title: "请求",
      render: (r) => (
        <span className="flex items-baseline gap-2">
          <span className="shrink-0 font-mono text-caption text-muted-foreground">
            {r.method}
          </span>
          {/* 路径可能很长（含查询串），截断但留 title —— 排查时要看全路径 */}
          <span className="truncate font-mono text-caption text-foreground" title={r.path}>
            {r.path}
          </span>
        </span>
      ),
    },
    {
      key: "status_code",
      title: "状态",
      width: "70px",
      render: (r) => (
        <span
          className={cn(
            "tnum",
            r.status_code >= 500
              ? "text-destructive"
              : r.status_code >= 400
                ? "text-warning"
                : "text-muted-foreground"
          )}
        >
          {r.status_code}
        </span>
      ),
    },
    {
      key: "ip",
      title: "来源",
      width: "130px",
      render: (r) => (
        <span className="font-mono text-caption text-muted-foreground">{r.ip ?? "—"}</span>
      ),
    },
    {
      key: "detail",
      title: "详情",
      width: "70px",
      render: (r) => (
        <Button size="sm" variant="ghost" title="查看这一行的明细" onClick={() => setDetail(r)}>
          <ScrollText className="h-3.5 w-3.5 text-muted-foreground" />
        </Button>
      ),
    },
  ];

  return (
    <div className="space-y-10 lg:space-y-14">
      <PageHeader
        eyebrow="06 / 系统"
        title="操作审计"
        description="谁在什么时候改了什么、谁被拒了。读这张表本身就是受控动作（audit:view）"
      />

      {/* 过滤条件。`Select` 的选项来自 `AUDIT_OUTCOMES` / `AUDIT_ACTOR_TYPES` ——
          与后端 `core/audit.py` 的取值域有跨端守卫钉着集合相等。
          这两个字段后端会**校验**取值域（域外直接 400），所以前端选项抄错不是
          "少一个选项"，而是"选它就报错"。 */}
      <Card className="space-y-4 p-4">
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <LabeledSelect
            label="结果"
            value={draft.outcome}
            onChange={(v) => setDraft((d) => ({ ...d, outcome: v }))}
            options={AUDIT_OUTCOMES.map((v) => ({ value: v, label: outcomeLabel(v) }))}
          />
          <LabeledSelect
            label="操作者类型"
            value={draft.actor_type}
            onChange={(v) => setDraft((d) => ({ ...d, actor_type: v }))}
            options={AUDIT_ACTOR_TYPES.map((v) => ({ value: v, label: actorTypeLabel(v) }))}
          />
          {/* method 刻意用自由输入而不是下拉：能出现在审计里的方法不是封闭集合
              （写方法由 AUDIT_METHODS 兜底，但端点可以 mark_audit 强制记录只读请求）。
              写死一份清单就是第二份 `AUDIT_METHODS`，后端加一个方法时前端筛不到。
              拼错的风险由下面的"已应用筛选条件"兜住。 */}
          <LabeledInput
            label="方法"
            placeholder="如 POST，留空不限"
            value={draft.method}
            onChange={(v) => setDraft((d) => ({ ...d, method: v }))}
          />
          <LabeledInput
            label="动作（精确）"
            placeholder="如 user.create"
            value={draft.action}
            onChange={(v) => setDraft((d) => ({ ...d, action: v }))}
          />
          <LabeledInput
            label="路径（子串）"
            placeholder="如 /api/v1/system/roles"
            value={draft.path}
            onChange={(v) => setDraft((d) => ({ ...d, path: v }))}
          />
          <LabeledInput
            label="请求 id（精确）"
            placeholder="把一次请求的全部审计捞出来"
            value={draft.request_id}
            onChange={(v) => setDraft((d) => ({ ...d, request_id: v }))}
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
          <Button onClick={apply}>
            <Search className="h-4 w-4" /> 查询
          </Button>
          <Button variant="default" onClick={reset} disabled={appliedCount === 0 && !Object.values(draft).some(Boolean)}>
            <RotateCcw className="h-4 w-4" /> 重置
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
        // 导出失败**单独一条**：它与"读列表失败"是两件事（前者多半是"匹配太多、
        // 请缩小范围"），混进列表错误里会让人以为列表也坏了。
        <ErrorBanner>
          <span className="inline-flex items-center gap-1.5">
            <ShieldAlert className="h-3.5 w-3.5" />
            {exportErr}
          </span>
        </ErrorBanner>
      )}

      {error ? (
        // 403（无 audit:view）走这里。**不能**渲染成空列表：那看起来就是
        // "一条审计都没有"，与"你没有权限看"是两件完全不同的事。
        <ErrorBanner>
          <span className="inline-flex items-center gap-1.5">
            <ShieldAlert className="h-3.5 w-3.5" />
            {apiErrorMessage(error, "读取审计失败")}
          </span>
        </ErrorBanner>
      ) : isLoading ? (
        <Card className="p-10 text-center text-small text-muted-foreground">加载中…</Card>
      ) : (pageData?.total ?? 0) === 0 ? (
        // 判据是**全量**条数而不是本页条数：分页之后"本页为空"与"库里没有"
        // 是两件事。文案还要区分"有筛选条件" —— 见组件 docstring 第 ② 条。
        <EmptyState
          title={
            appliedCount > 0
              ? `没有匹配的审计记录（已应用 ${appliedCount} 个筛选条件）`
              : "还没有审计记录"
          }
          action={
            appliedCount > 0 ? (
              <Button variant="default" onClick={reset}>
                <RotateCcw className="h-4 w-4" /> 清空筛选条件
              </Button>
            ) : undefined
          }
        />
      ) : (
        <>
          <div className="flex flex-wrap items-center gap-3 border-b border-border pb-3 text-small">
            <label className="inline-flex items-center gap-2">
              <BulkCheckbox checked={selection.all} partial={selection.partial} onChange={selection.toggleAll} label="选择当前页全部审计记录" disabled={exporting} />
              全选当前页
            </label>
            <span aria-live="polite">已选 {selection.rows.length} 条</span>
            <Button size="sm" variant="default" disabled={exporting || !selection.rows.length} onClick={() => void exportFile("csv", true)}>
              <Download className="h-4 w-4" /> 导出所选 CSV
            </Button>
            <Button size="sm" variant="default" disabled={exporting || !selection.rows.length} onClick={() => void exportFile("json", true)}>
              <Download className="h-4 w-4" /> 导出所选 JSON
            </Button>
            <Button size="sm" variant="ghost" disabled={exporting || !selection.rows.length} onClick={selection.clear}>取消选择</Button>
          </div>
          <Table columns={columns} data={pageData?.items ?? []} />
          <Pagination
            page={pageData?.page ?? page}
            pageSize={pageData?.page_size ?? pageSize}
            total={pageData?.total ?? 0}
            pages={pageData?.pages ?? 0}
            onPageChange={setPage}
            onPageSizeChange={(n) => {
              // 改每页条数必须回第 1 页，理由同筛选条件。
              setPageSize(n);
              setPage(1);
            }}
          />
        </>
      )}

      <Modal
        open={detail !== null}
        onClose={() => setDetail(null)}
        title="审计明细"
        width="max-w-3xl"
        footer={<Button onClick={() => setDetail(null)}>关闭</Button>}
      >
        {detail && (
          <div className="space-y-3">
            <div className="grid grid-cols-1 gap-x-6 gap-y-2 rounded-lg bg-muted/50 p-3 text-small sm:grid-cols-2">
              <DetailRow label="时间" value={formatDateTime(detail.created_at)} />
              <DetailRow label="结果" value={outcomeLabel(detail.outcome)} />
              <DetailRow label="操作者" value={actorLabel(detail)} />
              <DetailRow label="动作" value={detail.action ?? "—"} />
              <DetailRow label="目标" value={targetLabel(detail) || "—"} />
              <DetailRow label="请求" value={`${detail.method} ${detail.path}`} />
              <DetailRow label="状态码" value={String(detail.status_code)} />
              <DetailRow label="耗时" value={`${detail.duration_ms} ms`} />
              <DetailRow label="来源 IP" value={detail.ip ?? "—"} />
              <DetailRow label="请求 id" value={detail.request_id ?? "—"} mono />
              <DetailRow label="链路 id" value={detail.trace_id ?? "—"} mono />
              <DetailRow label="User-Agent" value={detail.user_agent ?? "—"} />
            </div>
            {detail.summary && (
              <p className="rounded-lg border border-border bg-muted/30 p-3 text-small text-foreground">
                {detail.summary}
              </p>
            )}
            <div>
              <p className="mb-1.5 text-caption text-muted-foreground">
                明细（后端存的是原始 JSON 文本；被截断时会带 _truncated 标记）
              </p>
              <pre className="max-h-72 overflow-auto rounded-lg border border-border bg-muted/30 p-3 font-mono text-caption leading-relaxed text-foreground">
                {formatDetail(detail.detail)}
              </pre>
            </div>
          </div>
        )}
      </Modal>
    </div>
  );
}

/**
 * 结果徽标。文案与配色都在这里，**认不出的取值原样显示**（见 `outcomeLabel`）——
 * 后端将来加一个 outcome 时，界面上看得见那个值，而不是一个空白格。
 */
function OutcomeBadge({ outcome }: { outcome: string }) {
  const tone =
    outcome === "success"
      ? "border-success/30 bg-success/10 text-success"
      : outcome === "denied"
        ? "border-warning/30 bg-warning/10 text-warning"
        : outcome === "failure"
          ? "border-destructive/30 bg-destructive/10 text-destructive"
          : "border-border bg-muted/40 text-muted-foreground";
  return (
    <span className={cn("inline-flex whitespace-nowrap rounded border px-1.5 py-0.5 text-caption", tone)}>
      {outcomeLabel(outcome)}
    </span>
  );
}

/**
 * 明细的展示形态。
 *
 * `detail` 是后端存的**原始 JSON 文本**（`schemas/audit.py` 刻意不解析，因为
 * 这一列允许是 `{"_truncated": true, ...}` 这种标记）。这里为了可读性美化缩进，
 * 但**解析失败时原样显示**而不是显示空 —— 展示层把库里存的东西吞掉，
 * 排查时就会以为"这条没有明细"。
 */
function formatDetail(detail: string | null): string {
  if (!detail) return "（无明细）";
  try {
    return JSON.stringify(JSON.parse(detail), null, 2);
  } catch {
    return detail;
  }
}

function DetailRow({ label, value, mono }: { label: string; value: string; mono?: boolean }) {
  return (
    <div className="flex gap-2">
      <span className="shrink-0 text-muted-foreground">{label}</span>
      <span className={cn("min-w-0 break-all text-foreground", mono && "font-mono text-caption")}>
        {value}
      </span>
    </div>
  );
}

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
