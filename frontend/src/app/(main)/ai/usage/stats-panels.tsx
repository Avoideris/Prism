"use client";

/**
 * 用量统计的可视化面板。四个组件全部吃既有端点数据做前端聚合，不加后端端点。刻意的决定：
 * ① 图表库用 recharts（与 dashboard/performance 一致，避免两套主题与打包体积）；样式常量照抄 performance/charts.tsx。
 * ② 热点图用纯 CSS 方格（一年 365 个 div + color-mix 五档色深，heatLevel 阈值与 ccusage 一致）。
 * ③ 峰值只描点强调，不写 markLine/markArea（小数据量下会糊成一团）。
 * ④ 构成条预留缓存两段签名但暂不传（尚未采集缓存 token）；tokenComposition 已把四段口径定死。
 */
import { useMemo, useState } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Line,
  LineChart,
  ReferenceDot,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { ButtonGroup } from "@/components/ui";
import { cn } from "@/lib/utils";
import { formatTokens, modelLabel, type ChatUsageByModel } from "@/lib/hooks";
import {
  aggregateMonthly,
  formatCompact,
  heatLevel,
  peakDay,
  tokenComposition,
  type CompositionSegment,
  type UsageDayPoint,
} from "@/lib/usageStats";

/* 与 execution/performance/charts.tsx 同一套（①）—— 改主题时全站图表一起走。 */
const AXIS_PROPS = {
  stroke: "hsl(var(--muted-foreground))",
  fontSize: 12,
  tickLine: false,
  axisLine: false,
} as const;

const TOOLTIP_STYLE = {
  background: "hsl(var(--popover))",
  border: "1px solid hsl(var(--border))",
  borderRadius: "10px",
  fontSize: "13px",
} as const;

/* ============================================================
   趋势图（按天 / 按月）
   ============================================================ */

/**
 * Token 趋势：输入/输出/合计三条线，峰值日描点强调（③）。
 * 按月是前端把 daily 收成 `YYYY-MM` 再画，不请求新端点（`aggregateMonthly`）。
 */
export function UsageTrendChart({ daily }: { daily: UsageDayPoint[] }) {
  const [granularity, setGranularity] = useState<"day" | "month">("day");
  const [metric, setMetric] = useState<"token" | "cost">("token");
  const points = useMemo(
    () => (granularity === "day" ? daily : aggregateMonthly(daily)),
    [daily, granularity]
  );
  const peak = useMemo(() => peakDay(points), [points]);
  const byDay = granularity === "day";
  const byCost = metric === "cost";
  // 窗口内有没有费用数据：全是 0 说明还没给模型配单价，提示一下免得以为图坏了
  const hasCost = useMemo(() => points.some((p) => (p.cost ?? 0) > 0), [points]);

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <ButtonGroup
            size="sm"
            options={[
              { value: "day" as const, label: "按天" },
              { value: "month" as const, label: "按月" },
            ]}
            value={granularity}
            onChange={setGranularity}
          />
          <ButtonGroup
            size="sm"
            options={[
              { value: "token" as const, label: "Token" },
              { value: "cost" as const, label: "费用" },
            ]}
            value={metric}
            onChange={setMetric}
          />
        </div>
        <span className="text-caption text-faint-foreground">
          {byCost
            ? hasCost
              ? "费用按各模型单价（每 1M token）算"
              : "未配模型单价，费用全为 0 —— 去「大模型配置」填单价"
            : peak
              ? `峰值 ${peak.day} · ${formatTokens(peak.total_tokens)} token`
              : "窗口内没有用量"}
        </span>
      </div>
      <div className="h-[220px] w-full">
        <ResponsiveContainer width="100%" height="100%">
          <LineChart data={points} margin={{ top: 4, right: 8, left: -8, bottom: 0 }}>
            <CartesianGrid stroke="hsl(var(--border))" strokeDasharray="0" vertical={false} />
            <XAxis
              dataKey="day"
              {...AXIS_PROPS}
              // 按天视图把 `YYYY-MM-DD` 收成 `MM-DD`：全年时 365 个完整日期串放不下。
              tickFormatter={(v: string) => (byDay ? v.slice(5) : v)}
            />
            <YAxis {...AXIS_PROPS} tickFormatter={(v: number) => formatCompact(v)} width={48} />
            <Tooltip
              contentStyle={TOOLTIP_STYLE}
              labelStyle={{ color: "hsl(var(--muted-foreground))" }}
              formatter={(value: number) =>
                byCost ? value.toLocaleString("zh-CN", { maximumFractionDigits: 4 }) : formatTokens(value)
              }
            />
            {byCost ? (
              <Line
                type="monotone"
                dataKey="cost"
                name="费用"
                stroke="hsl(var(--primary))"
                strokeWidth={2}
                dot={false}
                activeDot={{ r: 3 }}
                isAnimationActive={false}
              />
            ) : (
              <>
                <Line
                  type="monotone"
                  dataKey="prompt_tokens"
                  name="输入"
                  stroke="hsl(var(--accent))"
                  strokeWidth={1.5}
                  dot={false}
                  activeDot={{ r: 3 }}
                  isAnimationActive={false}
                />
                <Line
                  type="monotone"
                  dataKey="completion_tokens"
                  name="输出"
                  stroke="hsl(var(--success))"
                  strokeWidth={1.5}
                  dot={false}
                  activeDot={{ r: 3 }}
                  isAnimationActive={false}
                />
                <Line
                  type="monotone"
                  dataKey="total_tokens"
                  name="合计"
                  stroke="hsl(var(--primary))"
                  strokeWidth={2}
                  dot={false}
                  activeDot={{ r: 3 }}
                  isAnimationActive={false}
                />
                {peak && (
                  <ReferenceDot
                    x={peak.day}
                    y={peak.total_tokens}
                    r={4}
                    fill="hsl(var(--primary))"
                    stroke="hsl(var(--popover))"
                    strokeWidth={1.5}
                  />
                )}
              </>
            )}
          </LineChart>
        </ResponsiveContainer>
      </div>
    </div>
  );
}

/* ============================================================
   热点图（纯 CSS，②）
   ============================================================ */

/** 五档色深：与 muted 底色做 color-mix，深←→浅都有连贯的观感（档位阈值在 `heatLevel`）。 */
const HEAT_BG = [
  "hsl(var(--muted))",
  "color-mix(in oklab, hsl(var(--primary)) 22%, hsl(var(--muted)))",
  "color-mix(in oklab, hsl(var(--primary)) 45%, hsl(var(--muted)))",
  "color-mix(in oklab, hsl(var(--primary)) 70%, hsl(var(--muted)))",
  "hsl(var(--primary))",
] as const;

/** 每日热点：一天一个 14px 方格，色深 = 当天 token 占窗口峰值的比例，峰值日描边（③）。 */
export function UsageHeatmap({ daily }: { daily: UsageDayPoint[] }) {
  const max = Math.max(0, ...daily.map((d) => d.total_tokens));
  const peak = peakDay(daily);
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap gap-1">
        {daily.map((d) => (
          <div
            key={d.day}
            title={
              `${d.day} · ${formatTokens(d.total_tokens)} token · ${d.rows.toLocaleString("zh-CN")} 轮` +
              (d.gap_rows > 0 ? ` · 缺口 ${d.gap_rows} 轮` : "")
            }
            className={cn(
              "h-3.5 w-3.5 rounded-[3px]",
              d.day === peak?.day && "ring-2 ring-primary ring-offset-1 ring-offset-card"
            )}
            style={{ background: HEAT_BG[heatLevel(d.total_tokens, max)] }}
          />
        ))}
      </div>
      <div className="flex items-center gap-1 text-caption text-faint-foreground">
        <span>低</span>
        {HEAT_BG.map((bg, i) => (
          <span
            key={i}
            className="h-2.5 w-2.5 rounded-[2px]"
            style={{ background: bg }}
          />
        ))}
        <span>高</span>
      </div>
    </div>
  );
}

/* ============================================================
   模型用量排行（横向条形图，Top8）
   ============================================================ */

interface ModelRankRow {
  label: string;
  total: number;
  input: number;
  output: number;
  rounds: number;
  gaps: number;
}

function ModelRankTooltip({
  active,
  payload,
}: {
  active?: boolean;
  payload?: Array<{ payload: ModelRankRow }>;
}) {
  const row = payload?.[0]?.payload;
  if (!active || !row) return null;
  return (
    <div style={TOOLTIP_STYLE} className="space-y-0.5">
      <div className="text-caption text-foreground">{row.label}</div>
      <div className="tnum text-caption text-muted-foreground">
        合计 {formatTokens(row.total)} · 输入 {formatTokens(row.input)} · 输出{" "}
        {formatTokens(row.output)}
      </div>
      <div className="tnum text-caption text-muted-foreground">
        {row.rounds.toLocaleString("zh-CN")} 轮
        {row.gaps > 0 && <span className="text-warning"> · 缺口 {row.gaps} 轮</span>}
      </div>
    </div>
  );
}

/** 「哪个模型吃掉最多 token」的图形版；表格仍在它下面（对账要精确数字，图只要排序直觉）。 */
export function ModelRankChart({ models }: { models: ChatUsageByModel[] }) {
  const rows = useMemo<ModelRankRow[]>(
    () =>
      [...models]
        .sort((a, b) => b.total_tokens - a.total_tokens)
        .slice(0, 8)
        .map((m) => ({
          label: modelLabel(m),
          total: m.total_tokens,
          input: m.prompt_tokens,
          output: m.completion_tokens,
          rounds: m.rows,
          gaps: m.gap_rows,
        })),
    [models]
  );
  if (rows.length === 0) return null;
  return (
    // 高度随行数长：8 行 ≈ 288px。ResponsiveContainer 只认父容器高度，不给就塌成 0。
    <div style={{ height: rows.length * 36 + 8 }} className="w-full">
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={rows} layout="vertical" margin={{ top: 4, right: 8, left: 8, bottom: 0 }}>
          <CartesianGrid stroke="hsl(var(--border))" strokeDasharray="0" horizontal={false} />
          <XAxis type="number" {...AXIS_PROPS} tickFormatter={(v: number) => formatCompact(v)} />
          <YAxis type="category" dataKey="label" width={180} {...AXIS_PROPS} />
          <Tooltip content={<ModelRankTooltip />} cursor={{ fill: "hsl(var(--muted))" }} />
          <Bar
            dataKey="total"
            name="合计"
            fill="hsl(var(--primary))"
            radius={[0, 4, 4, 0]}
            isAnimationActive={false}
          />
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}

/* ============================================================
   Token 构成占比条（纯 CSS，④）
   ============================================================ */

const SEGMENT_STYLE: Record<CompositionSegment["key"], { label: string; color: string }> = {
  input: { label: "输入", color: "hsl(var(--primary))" },
  output: { label: "输出", color: "hsl(var(--success))" },
  cacheCreation: { label: "缓存写入", color: "hsl(var(--warning))" },
  cacheRead: { label: "缓存命中", color: "hsl(var(--accent))" },
};

/**
 * 构成条：一段色条 + 图例。零值段不画（缓存两段本轮恒为 0，自然隐身）。
 * 合计为 0 时整个不渲染 —— 一条全灰的条没有任何信息量。
 */
export function TokenCompositionBar({
  input,
  output,
  cacheCreation,
  cacheRead,
}: {
  input: number;
  output: number;
  /** 预留：ChatMessage 采了缓存 token 之后直接传，不用改这里（④）。 */
  cacheCreation?: number;
  cacheRead?: number;
}) {
  const { segments, total } = tokenComposition(input, output, cacheCreation, cacheRead);
  const shown = segments.filter((s) => s.value > 0);
  if (total <= 0) return null;
  return (
    <div className="space-y-1.5">
      <div className="flex h-2 w-full overflow-hidden rounded-full bg-muted">
        {shown.map((s) => (
          <div
            key={s.key}
            style={{ width: `${s.share * 100}%`, background: SEGMENT_STYLE[s.key].color }}
          />
        ))}
      </div>
      <div className="flex flex-wrap gap-x-4 gap-y-1">
        {shown.map((s) => (
          <span
            key={s.key}
            className="inline-flex items-center gap-1.5 text-caption text-muted-foreground"
          >
            <span
              className="h-2 w-2 rounded-full"
              style={{ background: SEGMENT_STYLE[s.key].color }}
            />
            {SEGMENT_STYLE[s.key].label}{" "}
            <span className="tnum">
              {formatTokens(s.value)} · {Math.round(s.share * 100)}%
            </span>
          </span>
        ))}
      </div>
    </div>
  );
}
