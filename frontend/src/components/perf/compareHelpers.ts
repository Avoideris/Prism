/** 结果对比共享：指标行定义 + 曲线系列（被 ResultCompareCard 使用）。 */
import type { PerfMetrics, PerfResultItem } from "@/lib/hooks";
import { COMPARE_COLORS } from "../../app/(main)/execution/performance/charts";

/** 对比曲线的系列定义：基线用主色，对照按序取一组可区分的色。 */
export function compareSeries(
  baseline: PerfResultItem,
  comparisons: PerfResultItem[],
  kind: "RPS" | "响应ms"
): { key: string; label: string; color: string }[] {
  const colors = ["hsl(var(--warning))", "hsl(var(--accent))", "hsl(var(--destructive))"];
  const tag = (i: number) => ["A", "B", "C", "D"][i] ?? String(i);
  return [
    {
      key: `A · ${kind}`,
      label: `#${baseline.id} ${kind}`,
      color: COMPARE_COLORS.a,
    },
    ...comparisons.map((c, i) => ({
      key: `${tag(i + 1)} · ${kind}`,
      label: `#${c.id} ${kind}`,
      color: colors[i % colors.length],
    })),
  ];
}

export const COMPARE_METRICS: {
  label: string;
  unit: string;
  get: (m: PerfMetrics) => number | undefined;
  good: "up" | "down";
}[] = [
  { label: "TPS", unit: "req/s", get: (m) => m.tps, good: "up" },
  { label: "平均响应", unit: "ms", get: (m) => m.avg_rt_ms, good: "down" },
  { label: "P95 响应", unit: "ms", get: (m) => m.p95_ms, good: "down" },
  { label: "错误率", unit: "%", get: (m) => m.error_rate, good: "down" },
  { label: "峰值并发", unit: "", get: (m) => m.concurrency, good: "up" },
  { label: "总请求", unit: "", get: (m) => m.total, good: "up" },
  { label: "持续时长", unit: "s", get: (m) => m.elapsed_sec, good: "up" },
];

