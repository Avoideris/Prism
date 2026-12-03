"use client";

import { useMemo, useState } from "react";
import {
  LineChart,
  Line,
  PieChart,
  Pie,
  Cell,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  ResponsiveContainer,
} from "recharts";
import { useDashboardStats, useRecentExecutions, useDashboardTrend, usePerfSummary } from "@/lib/hooks";
import { triggerLabel } from "@/lib/utils";
import {
  PageHeader,
  StatusBadge,
  SectionLabel,
  Card,
  MetricCard,
  ButtonGroup,
} from "@/components/ui";

/** 序列首尾相对变化（%）；不足两点不给假 delta。 */
function seriesDelta(values: number[]): number | undefined {
  if (values.length < 2) return undefined;
  const a = values[0];
  const b = values[values.length - 1];
  if (a === 0) return b === 0 ? 0 : 100;
  return Math.round(((b - a) / Math.abs(a)) * 1000) / 10;
}

/** 通过率用百分点差，避免「率的率」。 */
function pointDelta(values: number[]): number | undefined {
  if (values.length < 2) return undefined;
  return Math.round((values[values.length - 1] - values[0]) * 10) / 10;
}

/** 数据总览 —— macOS 玻璃指标网格 + panel 图表；无霓虹/粒子/假环比。 */
export default function DashboardPage() {
  const [days, setDays] = useState(7);
  const { data: stats, isLoading } = useDashboardStats();
  const { data: recent } = useRecentExecutions();
  const { data: trend } = useDashboardTrend(days);
  const { data: perfRows } = usePerfSummary();

  const passRate = stats?.pass_rate ?? 0;
  const trendData = trend ?? [];
  const hasExecutions = (stats?.exec_total ?? 0) > 0;
  const distData = [
    { name: "通过", value: passRate },
    { name: "失败", value: 100 - passRate },
  ];

  const passSeries = useMemo(() => trendData.map((d) => d.通过率 ?? 0), [trendData]);
  const execSeries = useMemo(() => trendData.map((d) => d.执行量 ?? 0), [trendData]);

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="01 / 总览"
        title="数据总览"
        description="平台核心指标实时概览"
        size="display"
      />

      {/* —— 指标区：4 列玻璃卡（<xl 2 列）；每卡独立 panel，计入 blur 预算 —— */}
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <MetricCard
          label="通过率"
          value={`${passRate}%`}
          delta={pointDelta(passSeries)}
          sparkline={passSeries}
          loading={isLoading}
        />
        <MetricCard
          label="项目总数"
          value={stats?.project_total ?? 0}
          loading={isLoading}
        />
        <MetricCard
          label="用例总数"
          value={stats?.case_total ?? 0}
          loading={isLoading}
        />
        <MetricCard
          label="执行总数"
          value={stats?.exec_total ?? 0}
          delta={seriesDelta(execSeries)}
          sparkline={execSeries}
          loading={isLoading}
        />
      </div>

      {/* —— 图表区：panel 容器，图本身透明 —— */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-3 lg:gap-5">
        <Card className="space-y-5 p-5 lg:col-span-2">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <SectionLabel index="02" title="执行趋势" />
            <ButtonGroup
              size="sm"
              value={days}
              onChange={setDays}
              options={[
                { value: 7, label: "7 天" },
                { value: 14, label: "14 天" },
                { value: 30, label: "30 天" },
              ]}
            />
          </div>
          <div
            className="flex flex-wrap items-center gap-x-4 gap-y-2 text-caption text-muted-foreground"
            role="group"
            aria-label="执行趋势图例"
          >
            <span className="inline-flex items-center gap-2">
              <span aria-hidden="true" className="h-0 w-4 border-t-2 border-primary" />
              执行量（次）
            </span>
            <span className="inline-flex items-center gap-2">
              <span aria-hidden="true" className="h-0 w-4 border-t-2 border-success" />
              通过率（%）
            </span>
          </div>
          <div className="h-[280px] w-full">
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={trendData} margin={{ top: 4, right: 8, left: 0, bottom: 0 }}>
                <CartesianGrid stroke="hsl(var(--border))" strokeDasharray="0" vertical={false} />
                <XAxis
                  dataKey="date"
                  stroke="hsl(var(--muted-foreground))"
                  fontSize={12}
                  tickLine={false}
                  axisLine={false}
                />
                <YAxis
                  yAxisId="execution"
                  width={38}
                  stroke="hsl(var(--muted-foreground))"
                  fontSize={12}
                  tickLine={false}
                  axisLine={false}
                />
                <YAxis
                  yAxisId="rate"
                  orientation="right"
                  width={42}
                  domain={[0, 100]}
                  tickFormatter={(value: number) => `${value}%`}
                  stroke="hsl(var(--muted-foreground))"
                  fontSize={12}
                  tickLine={false}
                  axisLine={false}
                />
                <Tooltip
                  contentStyle={{
                    background: "hsl(var(--popover))",
                    border: "1px solid hsl(var(--border))",
                    borderRadius: "10px",
                    fontSize: "13px",
                    boxShadow: "var(--e2)",
                  }}
                  labelStyle={{ color: "hsl(var(--muted-foreground))" }}
                />
                <Line
                  yAxisId="execution"
                  type="monotone"
                  dataKey="执行量"
                  stroke="hsl(var(--primary))"
                  strokeWidth={1.5}
                  dot={false}
                  activeDot={{ r: 3 }}
                />
                <Line
                  yAxisId="rate"
                  type="monotone"
                  dataKey="通过率"
                  stroke="hsl(var(--success))"
                  strokeWidth={1.5}
                  dot={false}
                  activeDot={{ r: 3 }}
                />
              </LineChart>
            </ResponsiveContainer>
          </div>
        </Card>

        <Card className="space-y-5 p-5">
          <SectionLabel index="03" title="通过率分布" />
          <div className="h-[280px] w-full">
            {hasExecutions ? (
              <ResponsiveContainer width="100%" height="100%">
                <PieChart>
                  <Pie
                    data={distData}
                    dataKey="value"
                    nameKey="name"
                    cx="50%"
                    cy="50%"
                    innerRadius={58}
                    outerRadius={92}
                    paddingAngle={1}
                    stroke="none"
                  >
                    <Cell fill="hsl(var(--primary))" />
                    <Cell fill="hsl(var(--destructive))" />
                  </Pie>
                  <Tooltip
                    contentStyle={{
                      background: "hsl(var(--popover))",
                      border: "1px solid hsl(var(--border))",
                      borderRadius: "10px",
                      fontSize: "13px",
                    }}
                  />
                </PieChart>
              </ResponsiveContainer>
            ) : (
              <div className="flex h-full items-center justify-center text-small text-muted-foreground">
                暂无执行记录
              </div>
            )}
          </div>
          {hasExecutions && (
            <div className="flex items-center gap-6 text-small">
              <span className="flex items-center gap-2 text-muted-foreground">
                <span className="h-2.5 w-2.5 rounded-full bg-primary" /> 通过
              </span>
              <span className="flex items-center gap-2 text-muted-foreground">
                <span className="h-2.5 w-2.5 rounded-full bg-destructive" /> 失败
              </span>
            </div>
          )}
        </Card>
      </div>

      {/* —— 性能压测摘要（PRD DB-05）：最近终态压测的关键指标 —— */}
      {(perfRows ?? []).length > 0 && (
        <div className="space-y-5">
          <SectionLabel index="04" title="性能压测摘要" />
          <div
            data-surface="data"
            className="overflow-x-auto rounded-lg border border-border bg-card text-card-foreground"
          >
            <table className="w-full text-body">
              <thead>
                <tr className="border-b border-border text-left text-caption font-medium tracking-[0.04em] text-muted-foreground">
                  <th className="px-5 py-3.5 pr-4 font-medium">结果</th>
                  <th className="py-3.5 pr-4 font-medium">TPS</th>
                  <th className="py-3.5 pr-4 font-medium">平均响应</th>
                  <th className="py-3.5 pr-4 font-medium">错误率</th>
                  <th className="py-3.5 pr-4 font-medium">引擎</th>
                  <th className="py-3.5 pr-4 font-medium">SLA</th>
                </tr>
              </thead>
              <tbody>
                {(perfRows ?? []).map((r) => (
                  <tr
                    key={r.id}
                    className="border-b border-border transition-colors last:border-0 hover:bg-muted/40"
                  >
                    <td className="px-5 py-3.5 pr-4">
                      <StatusBadge status={r.status === "failed" ? "failed" : "passed"} />
                      <span className="ml-2 text-caption text-muted-foreground">#{r.id}</span>
                    </td>
                    <td className="py-3.5 pr-4 tnum text-foreground">{r.tps}</td>
                    <td className="py-3.5 pr-4 tnum text-muted-foreground">{r.avg_rt_ms}ms</td>
                    <td className={"py-3.5 pr-4 tnum " + (r.error_rate > 0 ? "text-destructive" : "text-muted-foreground")}>
                      {r.error_rate}%
                    </td>
                    <td className="py-3.5 pr-4 text-muted-foreground">{r.engine ?? "—"}</td>
                    <td className="py-3.5 pr-4 text-caption text-muted-foreground">
                      {r.sla_violations?.length ? (
                        <span className="text-destructive">{r.sla_violations.join("；")}</span>
                      ) : (
                        r.status === "failed" ? "—" : "达标"
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* —— 最近执行：单层 data 面，行不带玻璃 —— */}
      <div className="space-y-5">
        <SectionLabel index="05" title="最近执行" />
        <div
          data-surface="data"
          className="overflow-x-auto rounded-lg border border-border bg-card text-card-foreground"
        >
          <table className="w-full text-body">
            <thead>
              <tr className="border-b border-border text-left text-caption font-medium tracking-[0.04em] text-muted-foreground">
                <th className="px-5 py-3.5 pr-4 font-medium">名称</th>
                <th className="py-3.5 pr-4 font-medium">类型</th>
                <th className="py-3.5 pr-4 font-medium">状态</th>
                <th className="py-3.5 pr-4 font-medium">通过 / 总</th>
                <th className="py-3.5 pr-4 font-medium">触发</th>
              </tr>
            </thead>
            <tbody>
              {(recent ?? []).length === 0 ? (
                <tr>
                  <td colSpan={5} className="px-5 py-12 text-center text-small text-muted-foreground">
                    暂无执行记录
                  </td>
                </tr>
              ) : (
                (recent ?? []).map((r) => (
                  <tr
                    key={r.id}
                    className="border-b border-border transition-colors last:border-0 hover:bg-muted/40"
                  >
                    <td className="px-5 py-3.5 pr-4 font-medium text-foreground">{r.name}</td>
                    <td className="py-3.5 pr-4 text-muted-foreground">
                      {r.target_type === "suite" ? "套件" : "用例"}
                    </td>
                    <td className="py-3.5 pr-4">
                      <StatusBadge status={r.status} />
                    </td>
                    <td className="py-3.5 pr-4 tnum text-muted-foreground">
                      {r.passed} / {r.total}
                    </td>
                    <td className="py-3.5 pr-4 text-muted-foreground">{triggerLabel(r.triggered_by)}</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
