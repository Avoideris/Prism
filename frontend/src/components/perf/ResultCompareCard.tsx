"use client";

/**
 * 结果对比卡：勾两条压测结果后，按指标行出对照表 + RPS/平均响应逐秒双曲线。
 * 基准 = 勾选的第一条；指标行定义与曲线系列在 compareHelpers。
 */
import { Columns2, X } from "lucide-react";
import { Button, Card } from "@/components/ui";
import { PerfTimelineChart, toCompareRows, deltaPct } from "../../app/(main)/execution/performance/charts";
import { COMPARE_METRICS, compareSeries } from "@/components/perf/compareHelpers";
import { formatDateTime } from "@/lib/utils";
import type { PerfResultItem } from "@/lib/hooks";

const D = 2;
const fmt = (v: number | null | undefined, digits = 0) =>
  v == null || Number.isNaN(v) ? "—" : digits ? v.toFixed(digits) : String(Math.round(v));

export function ResultCompareCard({
  compareResults,
  baseline,
  onExit,
}: {
  compareResults: PerfResultItem[];
  baseline: PerfResultItem;
  onExit: () => void;
}) {
  return (
    <>
      {/* 历史对比 —— 勾两条出对比面板 */}
              <Card className="p-5" data-perf-compare>
                <div className="mb-4 flex items-center justify-between">
                  <h4 className="flex items-center gap-2 text-body font-medium text-foreground">
                    <Columns2 className="h-4 w-4" /> 结果对比
                    <span className="text-caption font-normal text-muted-foreground">
                      基准 #{baseline.id} vs {compareResults.length - 1} 条对照
                    </span>
                  </h4>
                  <Button size="sm" variant="ghost" onClick={() => onExit()}>
                    <X className="h-3.5 w-3.5" /> 退出对比
                  </Button>
                </div>
                <div className="mb-6 overflow-x-auto">
                  <table className="w-full text-small tnum">
                    <thead>
                      <tr className="border-b border-border text-left text-caption text-muted-foreground">
                        <th className="py-2 pr-4 font-medium">指标</th>
                        <th className="py-2 pr-4 font-medium">
                          基准 #{baseline.id}（{formatDateTime(baseline.created_at)}）
                        </th>
                        {compareResults.slice(1).map((c) => (
                          <th key={c.id} className="py-2 pr-4 font-medium">
                            对照 #{c.id}（{formatDateTime(c.created_at)}）
                          </th>
                        ))}
                        <th className="py-2 font-medium">变化（对照 vs 基准）</th>
                      </tr>
                    </thead>
                    <tbody>
                      {COMPARE_METRICS.map((row) => {
                        const av = row.get(baseline.metrics);
                        return (
                          <tr key={row.label} className="border-b border-border/60">
                            <td className="py-2 pr-4 font-mono text-muted-foreground">{row.label}</td>
                            <td className="py-2 pr-4 text-foreground">
                              {fmt(av, D)}
                              {row.unit && <span className="ml-1 text-caption text-muted-foreground">{row.unit}</span>}
                            </td>
                            {compareResults.slice(1).map((c) => {
                              const bv = row.get(c.metrics);
                              const d = deltaPct(av, bv);
                              // 变好变坏由指标方向定：错误率/响应降了是好事，TPS 涨了是好事
                              const good = d == null ? null : row.good === "up" ? d >= 0 : d <= 0;
                              return (
                                <td key={c.id} className="py-2 pr-4 text-foreground">
                                  {fmt(bv, D)}
                                  {row.unit && <span className="ml-1 text-caption text-muted-foreground">{row.unit}</span>}
                                  <span className={"ml-2 text-caption " + (good == null ? "text-muted-foreground" : good ? "text-success" : "text-destructive")}>
                                    {d == null ? "" : `${d >= 0 ? "+" : ""}${d.toFixed(1)}%`}
                                  </span>
                                </td>
                              );
                            })}
                          </tr>
                        );
                      })}
                      <tr>
                        <td className="py-2 pr-4 font-mono text-muted-foreground">引擎</td>
                        <td className="py-2 pr-4 text-muted-foreground">{baseline.metrics.engine ?? "—"}</td>
                        {compareResults.slice(1).map((c) => (
                          <td key={c.id} className="py-2 pr-4 text-muted-foreground">{c.metrics.engine ?? "—"}</td>
                        ))}
                      </tr>
                    </tbody>
                  </table>
                </div>
                <div className="grid gap-6 lg:grid-cols-2">
                  <div>
                    <p className="mb-2 text-caption text-muted-foreground">RPS 对比（逐秒）</p>
                    <PerfTimelineChart
                      data={toCompareRows([baseline.metrics, ...compareResults.slice(1).map((c) => c.metrics)])}
                      xKey="sec"
                      height={180}
                      series={compareSeries(baseline, compareResults.slice(1), "RPS")}
                    />
                  </div>
                  <div>
                    <p className="mb-2 text-caption text-muted-foreground">平均响应对比（逐秒）</p>
                    <PerfTimelineChart
                      data={toCompareRows([baseline.metrics, ...compareResults.slice(1).map((c) => c.metrics)])}
                      xKey="sec"
                      height={180}
                      series={compareSeries(baseline, compareResults.slice(1), "响应ms")}
                    />
                  </div>
                </div>
              </Card>
            </>
  );
}
