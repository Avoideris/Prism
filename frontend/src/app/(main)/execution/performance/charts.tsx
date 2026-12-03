"use client";

/**
 * 性能测试的时序图组件（recharts，主题走 CSS 变量，与 dashboard 同一模式）。
 *
 * 两个消费方共用一张图：
 * - 实时图：吃 SSE 的逐秒 tick（liveTicks），压测进行中逐秒长出来；
 * - 对比图：吃两次压测 metrics.timeline 的对齐行（A/B 叠加）。
 *
 * tick 与 timeline 的桶同构（后端 TickAggregator 保证），所以实时段和终态曲线
 * 天然能拼在一起，不需要任何适配层。
 */
import {
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import type { PerfMetrics, PerfTick } from "@/lib/hooks";

export interface PerfSeriesDef {
  /** 数据行里的字段名（recharts dataKey，允许中文，与 dashboard 的「执行量」同例） */
  key: string;
  label: string;
  color: string;
  /** 双轴场景：users 并发曲线放右轴，与 RPS 数量级解耦 */
  yAxis?: "left" | "right";
}

/** A/B 对比的两个固定色：基准用主色，对比用警示色（一眼分得清谁是基线） */
export const COMPARE_COLORS = {
  a: "hsl(var(--primary))",
  b: "hsl(var(--warning))",
};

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

export function PerfTimelineChart({
  data,
  xKey,
  series,
  height = 200,
}: {
  /** 行结构：xKey 列是字符串（"3s"），系列列是数值，缺样本的秒为 null */
  data: Record<string, string | number | null>[];
  xKey: string;
  series: PerfSeriesDef[];
  height?: number;
}) {
  const hasRight = series.some((s) => s.yAxis === "right");
  return (
    <div style={{ height }} className="w-full">
      <ResponsiveContainer width="100%" height="100%">
        <LineChart data={data} margin={{ top: 4, right: 8, left: -16, bottom: 0 }}>
          <CartesianGrid stroke="hsl(var(--border))" strokeDasharray="0" vertical={false} />
          <XAxis dataKey={xKey} {...AXIS_PROPS} />
          <YAxis yAxisId="left" {...AXIS_PROPS} />
          {hasRight && <YAxis yAxisId="right" orientation="right" {...AXIS_PROPS} width={36} />}
          <Tooltip
            contentStyle={TOOLTIP_STYLE}
            labelStyle={{ color: "hsl(var(--muted-foreground))" }}
          />
          {series.map((s) => (
            <Line
              key={s.key}
              yAxisId={s.yAxis ?? "left"}
              type="monotone"
              dataKey={s.key}
              name={s.label}
              stroke={s.color}
              strokeWidth={1.5}
              dot={false}
              activeDot={{ r: 3 }}
              connectNulls
              isAnimationActive={false}
            />
          ))}
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
}

/** 实时图数据行：SSE tick → {sec, RPS, 并发, 响应ms}。 */
export function toLiveRows(ticks: PerfTick[]): Record<string, string | number | null>[] {
  return ticks.map((t) => ({
    sec: `${t.sec}s`,
    RPS: t.rps,
    并发: t.users,
    响应ms: t.avg_rt_ms,
  }));
}

/** 对比图数据行：按秒对齐**多条**压测的 timeline（基线 + N 条对照），缺的秒为 null。 */
export function toCompareRows(
  metricsList: (PerfMetrics | undefined)[]
): Record<string, string | number | null>[] {
  const labels = ["A", "B", "C", "D"];
  const timelines = metricsList.map((m) => m?.timeline ?? []);
  const n = Math.max(...timelines.map((t) => t.length), 0);
  const rows: Record<string, string | number | null>[] = [];
  for (let i = 0; i < n; i++) {
    const row: Record<string, string | number | null> = { sec: `${i}s` };
    timelines.forEach((t, idx) => {
      const tag = labels[idx] ?? String(idx);
      row[`${tag} · RPS`] = t[i] ? t[i].rps : null;
      row[`${tag} · 响应ms`] = t[i] ? t[i].avg_rt_ms : null;
    });
    rows.push(row);
  }
  return rows;
}

/** B 相对 A 的变化百分比（%）；A 为 0/缺失或 B 缺失时返回 null（没得比就明说）。 */
export function deltaPct(a: number | undefined, b: number | undefined): number | null {
  if (a == null || b == null || Number.isNaN(a) || Number.isNaN(b) || a === 0) return null;
  return ((b - a) / Math.abs(a)) * 100;
}
