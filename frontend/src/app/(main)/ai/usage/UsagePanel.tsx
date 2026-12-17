"use client";

import { useEffect, useMemo, useState } from "react";
import { Search, RotateCcw, ShieldAlert, CircleAlert, Download } from "lucide-react";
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
  type Column,
} from "@/components/ui";
import { DEFAULT_PAGE_SIZE } from "@/lib/swr";
import { apiErrorMessage } from "@/lib/api";
import { cn, formatDateTime } from "@/lib/utils";
import {
  useAiUsage,
  useAiUsageSummary,
  useAiUsageDaily,
  useUrlFilters,
  activeUsageFilterCount,
  buildUsageExportUrl,
  downloadCsv,
  type ExportFormat,
  formatTokens,
  isGap,
  modelLabel,
  toIsoFromLocalInput,
  type ChatUsageItem,
  type ChatUsageByModel,
  type DailyUsage,
  type UsageFilters,
} from "@/lib/hooks";
import {
  formatCompact,
  peakDay,
  sharePercent,
  windowRange,
  type UsageWindowPreset,
} from "@/lib/usageStats";
import {
  ModelRankChart,
  TokenCompositionBar,
  UsageHeatmap,
  UsageTrendChart,
} from "./stats-panels";

/**
 * AI 调用用量计量（§1.12c 的读侧 · §1.12f · PRD `AI-05`）。
 *
 * ## 这个页面为什么必须存在
 *
 * §1.12c 把 `prompt_tokens` / `completion_tokens` / `total_tokens` / `usage_note`
 * 四列落进了 `chat_messages`，但**没有任何查询入口** —— 想知道"这个月用了多少 token、
 * 哪家在漏计量"，只能自己连库敲 SQL。数据在、没有入口，等于这个能力不存在
 * （与审计页 §1.12e 是同一处境）。
 *
 * ## 四个刻意的界面决定
 *
 * **① token 为 NULL 显示「—」，绝不显示 0。**
 * 这是本页最要紧的一条。`total_tokens` 为 NULL 有两种完全不同的成因：
 * 「这轮压根没连上模型」（正常）与「连上了、但上游没回 usage」（**计量有洞**）。
 * 渲染成 0 会让两者与"真的用了 0 个"变成同一个数 —— 而这一列唯一的用途就是对账。
 * 收口在 `formatTokens`。
 *
 * **② 合计是对整个结果集的，不是本页的。**
 * 所以它走单独的 `/usage/summary` 而不是把 `items` 加起来：对账时"本页 20 条
 * 加起来多少"翻一页就变，没有意义。汇总里 `gap_rows` 也只数 `usage_note` 非空的行 ——
 * **"没连上模型"不算洞**（那是正常），把它算进去会让这个数虚高、失去排查价值。
 *
 * **③ 无权限不是"空列表"。** 这个页面对无权者是"菜单里不出现"，但直连 URL 仍会进来 ——
 * 那时接口回 403。若按"没数据"渲染，用户看到的是"一次调用都没有"，
 * 与"你没有权限看"是完全不同的两件事。
 *
 * **④ 空结果要区分"库里没有"与"筛选没匹配"。** 筛选条件用「查询」按钮提交
 * （不是即时生效）：文本筛选项即时生效会在打字过程中连发请求；提交时**必须回第 1 页** ——
 * 换了条件还停在第 5 页，用户会看到一片空白并以为"没有记录"。
 *
 * **⑤ 按模型 / 按天是同一筛选口径的两个切面。** 数据分别来自 `/usage/summary` 的
 * `by_model` 与 `/usage/daily`，与列表共用同一个 `filters` —— 改筛选三个视图一起收窄。
 * 注意 `day` 是 **UTC 日历日**（后端模块 docstring ⑨），与列表时间的本地时区显示
 * 不是同一口径，所以小节标题里写明，避免"9 月 2 日那行怎么算到 1 号去了"的错觉。
 *
 * **⑥ 统计面板（KPI/构成条/趋势/热点/模型排行）全部是既有数据的前端聚合。**
 * 峰值日、占窗口 %、月聚合、热点色深的算法都在 `lib/usageStats.ts`（纯函数、有单测），
 * 组件在 `./stats-panels.tsx`；本文件只做组装。时间窗快捷段只是往**草稿**里填起止时间，
 * 生效仍走「查询」按钮 —— 与手动输入同一条路径，不存在第二套生效逻辑。
 */

/** 时间窗快捷段（docstring ⑥）：顺序即展示顺序。 */
const WINDOW_PRESETS: { value: UsageWindowPreset; label: string }[] = [
  { value: "all", label: "全部" },
  { value: "7d", label: "近 7 天" },
  { value: "30d", label: "近 30 天" },
  { value: "month", label: "本月" },
];
export function AiUsagePanel({ embedded = false }: { embedded?: boolean }) {
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState<number>(DEFAULT_PAGE_SIZE);

  // 草稿（表单里的值）与已生效的筛选条件分开：见上面第 ④ 条。
  // `useUrlFilters` 额外把草稿同步进 URL（刷新/分享不丢条件，见 hooks/urlFilters.ts）。
  const { draft, setDraft, filters, apply: applyFilters, reset: resetFilters } =
    useUrlFilters({
      emptyDraft: { provider: "", model: "", gaps: "", startLocal: "", endLocal: "" },
      emptyFilters: {},
      toFilters: (d): UsageFilters => ({
        provider: d.provider,
        model: d.model,
        gaps: d.gaps === "" ? undefined : d.gaps === "true",
        // 空输入框 → undefined（整个条件不出现），不是空串。
        // `datetime-local` 给的是不带偏移量的本地串，后端按 UTC 解释 —— 不转换就是 8 小时时差。
        start: toIsoFromLocalInput(d.startLocal),
        end: toIsoFromLocalInput(d.endLocal),
      }),
    });
  const { data: pageData, error, isLoading } = useAiUsage(filters, page, pageSize);
  const { data: summary } = useAiUsageSummary(filters);
  const { data: daily } = useAiUsageDaily(filters);

  // Table 的行必须有 `id`（用它做 React key）。分组/按天行本身没有 id，
  // 用各自的天然唯一键补一个：(provider, model) 组合 / UTC 日期串。
  const modelRows = useMemo(
    () =>
      (summary?.by_model ?? []).map((g) => ({
        ...g,
        id: `${g.provider ?? "__none__"}/${g.model ?? "__none__"}`,
      })),
    [summary]
  );
  const dailyRows = useMemo(
    () => (daily ?? []).map((d) => ({ ...d, id: d.day })),
    [daily]
  );

  // 越界自动回退：在末页改窄筛选条件后 `page` 会指向空页。
  // 后端**刻意**不报 404（读接口宽容），所以按它给的 `pages` 把页码拉回来。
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

  const appliedCount = activeUsageFilterCount(filters);

  // 统计面板的派生值（docstring ⑥）：峰值日从 daily 算；窗口快捷段的锚是
  // **数据的最后一天**而不是今天（老库/演示库以打开那天为锚会圈出全空窗口，usageStats ④）。
  const peak = useMemo(() => peakDay(daily ?? []), [daily]);
  const windowAnchor = summary?.last_day ?? null;

  // 导出（§1.12h）。与列表**共用同一个 `filters`** —— 导出的就是"当前筛选"。
  // 对账要的是全部行，所以导出走服务端（前端只有一页）。
  const [exporting, setExporting] = useState(false);
  const [exportErr, setExportErr] = useState("");

  async function exportFile(format: ExportFormat) {
    setExportErr("");
    setExporting(true);
    try {
      await downloadCsv(buildUsageExportUrl(filters, format), `ai-usage.${format}`);
    } catch (e) {
      setExportErr(e instanceof Error ? e.message : "导出失败");
    } finally {
      setExporting(false);
    }
  }

  const columns: Column<ChatUsageItem>[] = [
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
      key: "model",
      title: "模型",
      width: "200px",
      render: (r) => (
        <span
          className={cn(
            "text-caption",
            r.model ? "text-foreground" : "text-faint-foreground"
          )}
        >
          {modelLabel(r)}
        </span>
      ),
    },
    {
      key: "prompt_tokens",
      title: "输入",
      width: "90px",
      render: (r) => <TokenCell value={r.prompt_tokens} />,
    },
    {
      key: "completion_tokens",
      title: "输出",
      width: "90px",
      render: (r) => <TokenCell value={r.completion_tokens} />,
    },
    {
      key: "total_tokens",
      title: "合计",
      width: "100px",
      render: (r) => <TokenCell value={r.total_tokens} strong />,
    },
    {
      key: "usage_note",
      title: "缺口",
      render: (r) =>
        isGap(r) ? (
          // 「计量有洞」必须显眼：它是这一页唯一需要人去动手的信号。
          <span
            className="inline-flex items-center gap-1 text-caption text-warning"
            title={r.usage_note ?? ""}
          >
            <CircleAlert className="h-3.5 w-3.5" />
            {r.usage_note}
          </span>
        ) : (
          <span className="text-caption text-faint-foreground">—</span>
        ),
    },
    {
      key: "duration_ms",
      title: "耗时",
      width: "90px",
      render: (r) => (
        <span className="tnum text-caption text-muted-foreground">
          {r.duration_ms === null ? "—" : `${r.duration_ms} ms`}
        </span>
      ),
    },
  ];

  // 「按模型」分组的列。token 列是 SUM 合计（不可能为 NULL），但仍走 formatTokens 收口。
  const modelColumns: Column<(ChatUsageByModel & { id: string })>[] = [
    {
      key: "model",
      title: "模型",
      render: (g) => (
        <span
          className={cn(
            "text-caption",
            g.model ? "text-foreground" : "text-faint-foreground"
          )}
        >
          {modelLabel(g)}
        </span>
      ),
    },
    {
      key: "rows",
      title: "轮次",
      width: "80px",
      render: (g) => (
        <span className="tnum text-caption text-muted-foreground">
          {g.rows.toLocaleString("zh-CN")}
        </span>
      ),
    },
    {
      key: "prompt_tokens",
      title: "输入",
      width: "100px",
      render: (g) => <TokenCell value={g.prompt_tokens} />,
    },
    {
      key: "completion_tokens",
      title: "输出",
      width: "100px",
      render: (g) => <TokenCell value={g.completion_tokens} />,
    },
    {
      key: "total_tokens",
      title: "合计",
      width: "110px",
      render: (g) => <TokenCell value={g.total_tokens} strong />,
    },
    {
      key: "cost",
      title: "费用",
      width: "100px",
      render: (g) => (
        <span className="tnum text-caption text-foreground">
          {g.cost > 0 ? g.cost.toLocaleString("zh-CN", { maximumFractionDigits: 4 }) : "—"}
        </span>
      ),
    },
    {
      key: "gap_rows",
      title: "缺口",
      width: "80px",
      render: (g) => <GapCountCell value={g.gap_rows} />,
    },
  ];

  // 「按天」的列。`day` 原样显示（YYYY-MM-DD），不做本地时区换算 —— 它是 UTC 日历日，
  // 换算成"本地日期"反而与后端的聚合口径错位（见组件 docstring 第 ⑤ 条）。
  const dailyColumns: Column<(DailyUsage & { id: string })>[] = [
    {
      key: "day",
      title: "日期（UTC）",
      width: "130px",
      render: (d) => (
        <span className="tnum text-caption text-foreground">{d.day}</span>
      ),
    },
    {
      key: "rows",
      title: "轮次",
      width: "80px",
      render: (d) => (
        <span className="tnum text-caption text-muted-foreground">
          {d.rows.toLocaleString("zh-CN")}
        </span>
      ),
    },
    {
      key: "prompt_tokens",
      title: "输入",
      width: "100px",
      render: (d) => <TokenCell value={d.prompt_tokens} />,
    },
    {
      key: "completion_tokens",
      title: "输出",
      width: "100px",
      render: (d) => <TokenCell value={d.completion_tokens} />,
    },
    {
      key: "total_tokens",
      title: "合计",
      width: "110px",
      render: (d) => <TokenCell value={d.total_tokens} strong />,
    },
    {
      key: "cost",
      title: "费用",
      width: "100px",
      render: (d) => (
        <span className="tnum text-caption text-foreground">
          {d.cost > 0 ? d.cost.toLocaleString("zh-CN", { maximumFractionDigits: 4 }) : "—"}
        </span>
      ),
    },
    {
      key: "gap_rows",
      title: "缺口",
      width: "80px",
      render: (d) => <GapCountCell value={d.gap_rows} />,
    },
  ];

  return (
    <div className="space-y-10 lg:space-y-14">
      {!embedded && (
        <PageHeader
          eyebrow="05 / AI"
          title="用量计量"
          description="每轮对话上游报的 token 用量与缺口。只统计真连上模型的轮次——没连上的不算洞"
        />
      )}

      {/* 合计条。**不是本页合计**：走 `/usage/summary` 对整个结果集求和。
          token 一律经 `formatTokens`（NULL → 「—」），见组件 docstring 第 ① 条。 */}
      {summary && (
        <Card className="space-y-3 p-4">
          {/* KPI 五卡：总 Token / 总费用 / 计量缺口 / 最高使用日 / 模型·天数。 */}
          <div className="grid grid-cols-2 gap-4 sm:grid-cols-5">
            <Stat
              label="总 Token"
              value={formatTokens(summary.total_tokens)}
              sub={`输入 ${formatTokens(summary.prompt_tokens)} · 输出 ${formatTokens(summary.completion_tokens)}`}
            />
            <Stat
              label="总费用"
              value={
                summary.cost > 0
                  ? summary.cost.toLocaleString("zh-CN", { maximumFractionDigits: 2 })
                  : "—"
              }
              sub={summary.cost > 0 ? "按模型单价（每 1M token）算" : "未配模型单价"}
            />
            <Stat
              label="计量缺口（轮）"
              value={summary.gap_rows.toLocaleString("zh-CN")}
              tone={summary.gap_rows > 0 ? "warn" : undefined}
              hint="连上了但上游没回 usage 的轮次"
            />
            <Stat
              label="最高使用日"
              value={peak ? `${formatCompact(peak.total_tokens)} token` : "—"}
              sub={
                peak
                  ? `${peak.day} · 占窗口 ${sharePercent(peak.total_tokens, summary.total_tokens)}%`
                  : "窗口内没有用量"
              }
            />
            <Stat
              label="模型 · 天数"
              value={`${summary.by_model.length} · ${daily?.length ?? 0}`}
              sub="窗口内有数据的模型数 / 天数"
            />
          </div>
          {summary.total_tokens > 0 && (
            <div className="border-t border-border pt-3">
              <div className="mb-1.5 text-caption text-muted-foreground">
                Token 构成（共 {summary.rows.toLocaleString("zh-CN")} 轮）
              </div>
              <TokenCompositionBar
                input={summary.prompt_tokens}
                output={summary.completion_tokens}
              />
            </div>
          )}
          {summary.by_provider.length > 0 && (
            <div className="flex flex-wrap gap-x-6 gap-y-1 border-t border-border pt-3">
              {summary.by_provider.map((g) => (
                <span key={g.provider ?? "__none__"} className="text-caption text-muted-foreground">
                  <span className="text-foreground">{g.provider ?? "未连模型"}</span>
                  {" · "}
                  {g.rows.toLocaleString("zh-CN")} 轮
                  {" · "}
                  {formatTokens(g.total_tokens)} token
                  {g.gap_rows > 0 && (
                    <span className="text-warning">（{g.gap_rows} 轮有缺口）</span>
                  )}
                </span>
              ))}
            </div>
          )}
          {summary.by_model.length > 0 && (
            // 「哪个模型吃掉最多 token」。model=null 单列一组如实展示（未连模型），
            // 不并入任何已名模型 —— 并入会让"对不上的量"消失在某个模型的数字里。
            <div className="border-t border-border pt-3">
              <div className="mb-2 text-caption text-muted-foreground">按模型</div>
              {/* 排行图给排序直觉，下面的表格给对账的精确数字 —— 各司其职，不互相替代。 */}
              <ModelRankChart models={summary.by_model} />
              <Table columns={modelColumns} data={modelRows} />
            </div>
          )}
        </Card>
      )}

      {/* 趋势 + 热点（ccusage 的 trend/heatmap 视图）。与按天表同一份 daily 数据、
          同一个出现条件：没有记录时不渲染，空态文案由列表统一负责（第 ④ 条）。 */}
      {daily && daily.length > 0 && (
        <Card className="space-y-3 p-4">
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <div className="text-caption text-muted-foreground">趋势</div>
            <div className="text-caption text-faint-foreground">
              按 UTC 日历日聚合，与列表的本地时间显示相差最多一天
            </div>
          </div>
          <UsageTrendChart daily={daily} />
          <div className="border-t border-border pt-3">
            <div className="mb-2 text-caption text-muted-foreground">每日热点</div>
            <UsageHeatmap daily={daily} />
          </div>
        </Card>
      )}

      {/* 按天（ccusage 的 daily 视图）。与列表共用同一个 `filters`；空结果集时
          不渲染这张卡 —— "没有记录"的文案由下面的列表空态统一负责（第 ④ 条）。 */}
      {daily && daily.length > 0 && (
        <Card className="space-y-3 p-4">
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <div className="text-caption text-muted-foreground">按天</div>
            <div className="text-caption text-faint-foreground">
              按 UTC 日历日聚合，与列表的本地时间显示相差最多一天
            </div>
          </div>
          <Table columns={dailyColumns} data={dailyRows} />
        </Card>
      )}

      <Card className="space-y-4 p-4">
        {/* 时间窗快捷段：只往草稿里填起止时间，生效仍走「查询」（docstring ⑥）。
            没有数据时（last_day 为 null）除「全部」外都不可用 —— 圈不出窗口。 */}
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-caption text-muted-foreground">时间窗</span>
          {WINDOW_PRESETS.map((p) => {
            const target = windowAnchor
              ? windowRange(p.value, windowAnchor)
              : { startLocal: "", endLocal: "" };
            const active =
              target.startLocal === draft.startLocal && target.endLocal === draft.endLocal;
            const disabled = p.value !== "all" && !windowAnchor;
            return (
              <button
                key={p.value}
                type="button"
                disabled={disabled}
                aria-pressed={active}
                onClick={() => setDraft((d) => ({ ...d, ...target }))}
                className={cn(
                  "h-7 rounded-sm border px-2.5 text-small transition-[color,background-color,border-color]",
                  active
                    ? "border-primary bg-primary text-primary-foreground"
                    : "border-input bg-card text-muted-foreground hover:border-primary hover:text-primary",
                  disabled && "cursor-not-allowed opacity-50"
                )}
              >
                {p.label}
              </button>
            );
          })}
        </div>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
          {/* provider / model 用自由输入而不是下拉：取值不是封闭集合
              （取决于用户配了哪家、网关报什么名字）。写死清单就是第二份"供应商表"，
              后端多一家时前端筛不到。拼错的风险由"已应用筛选条件"兜住。 */}
          <LabeledInput
            label="供应商（精确）"
            placeholder="如 openai，留空不限"
            value={draft.provider}
            onChange={(v) => setDraft((d) => ({ ...d, provider: v }))}
          />
          <LabeledInput
            label="模型（精确）"
            placeholder="如 deepseek-chat"
            value={draft.model}
            onChange={(v) => setDraft((d) => ({ ...d, model: v }))}
          />
          <LabeledSelect
            label="计量缺口"
            value={draft.gaps}
            onChange={(v) => setDraft((d) => ({ ...d, gaps: v }))}
            options={[
              { value: "true", label: "只看有缺口" },
              { value: "false", label: "只看无缺口" },
            ]}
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
          <Button
            variant="default"
            onClick={reset}
            disabled={appliedCount === 0 && !Object.values(draft).some(Boolean)}
          >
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
        // 导出失败单独一条：多半是"匹配太多、请缩小范围"，与"读列表失败"是两件事。
        <ErrorBanner>
          <span className="inline-flex items-center gap-1.5">
            <ShieldAlert className="h-3.5 w-3.5" />
            {exportErr}
          </span>
        </ErrorBanner>
      )}

      {error ? (
        // 403（无 ai:manage）走这里。**不能**渲染成空列表：那看起来就是
        // "一次调用都没有"，与"你没有权限看"是两件完全不同的事。
        <ErrorBanner>
          <span className="inline-flex items-center gap-1.5">
            <ShieldAlert className="h-3.5 w-3.5" />
            {apiErrorMessage(error, "读取用量失败")}
          </span>
        </ErrorBanner>
      ) : isLoading ? (
        <Card className="p-10 text-center text-small text-muted-foreground">加载中…</Card>
      ) : (pageData?.total ?? 0) === 0 ? (
        // 判据是**全量**条数而不是本页条数（分页之后"本页为空"与"库里没有"是两件事）。
        <EmptyState
          title={
            appliedCount > 0
              ? `没有匹配的调用记录（已应用 ${appliedCount} 个筛选条件）`
              : "还没有带用量记录的调用"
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

      {/* 统计口径条（ccusage 的 disclaimer 改写）：一句话说清三个口径，省得对账时猜。 */}
      <p className="text-caption text-faint-foreground">
        统计口径：按 UTC 日历日聚合 · token 为 NULL 记「—」不记 0 · 数据来自本地计量记录，非官方账单
      </p>
    </div>
  );
}

// 本模块只导出 AiUsagePanel 组件；页面入口在 ./page.tsx 做默认导出复用它。

/** token 单元格：`null` → 「—」。**别在这里写 `?? 0`**（见组件 docstring 第 ① 条）。 */
function TokenCell({ value, strong }: { value: number | null; strong?: boolean }) {
  return (
    <span
      className={cn(
        "tnum",
        value === null
          ? "text-faint-foreground"
          : strong
            ? "text-foreground"
            : "text-muted-foreground"
      )}
    >
      {formatTokens(value)}
    </span>
  );
}

/** 分组/按天行里的缺口计数：>0 必须显眼（它是唯一需要人去动手的信号）。 */
function GapCountCell({ value }: { value: number }) {
  if (value === 0) {
    return <span className="text-caption text-faint-foreground">—</span>;
  }
  return (
    <span className="inline-flex items-center gap-1 text-caption text-warning">
      <CircleAlert className="h-3.5 w-3.5" />
      {value.toLocaleString("zh-CN")}
    </span>
  );
}

function Stat({
  label,
  value,
  tone,
  hint,
  sub,
}: {
  label: string;
  value: string;
  tone?: "warn";
  hint?: string;
  /** 大数字下面的小字（构成、占比、口径说明）。 */
  sub?: string;
}) {
  return (
    <div>
      <div className="text-caption text-muted-foreground" title={hint}>
        {label}
      </div>
      <div
        className={cn(
          "tnum mt-1 text-h3",
          tone === "warn" ? "text-warning" : "text-foreground"
        )}
      >
        {value}
      </div>
      {sub && <div className="mt-0.5 text-caption text-faint-foreground">{sub}</div>}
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
