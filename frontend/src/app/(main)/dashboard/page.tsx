"use client";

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
import { useDashboardStats, useRecentExecutions, useDashboardTrend } from "@/lib/hooks";
import { PageHeader, Stat, StatusBadge, SectionLabel } from "@/components/ui";

/** 数据总览 —— 编辑式:通过率单一主导(朱砂),其余指标降档;图表朱砂主线;最近执行以发丝表收束。 */
export default function DashboardPage() {
  const { data: stats, isLoading } = useDashboardStats();
  const { data: recent } = useRecentExecutions();
  const { data: trend } = useDashboardTrend(7);

  const passRate = stats?.pass_rate ?? 0;
  // 趋势接真后端 /dashboard/trend；空库时回退空数组，折线渲染空态而非假数据。
  const trendData = trend ?? [];
  // 无执行记录时不画饼图，避免 Math.max(passRate, 1) 造出 1% 的假"通过"扇区。
  const hasExecutions = (stats?.exec_total ?? 0) > 0;
  const distData = [
    { name: "通过", value: passRate },
    { name: "失败", value: 100 - passRate },
  ];

  return (
    <div className="space-y-12 lg:space-y-16">
      <PageHeader
        eyebrow="01 / 总览"
        title="数据总览"
        description="平台核心指标实时概览"
        size="display"
      />

      {/* —— 指标:通过率单一主导(朱砂,独立段)+ 其余三档降级 —— */}
      <div className="divide-y divide-border border-y">
        <div className="py-10 lg:py-12">
          <Stat
            label="通过率"
            value={`${passRate}%`}
            dominant
            loading={isLoading}
          />
        </div>
        <div className="grid grid-cols-1 gap-x-8 gap-y-10 py-10 sm:grid-cols-3 lg:gap-x-10">
          {/* 不显示"较上周"环比：后端 /dashboard/stats 无环比字段，
              原先写死的 2.1/8.3/12.5/-3.2 是恒定假数据。
              如需环比，须先在后端按 created_at 分本周/上周聚合后再接回 delta。 */}
          <Stat label="项目总数" value={stats?.project_total ?? 0} size="title" loading={isLoading} />
          <Stat label="用例总数" value={stats?.case_total ?? 0} size="title" loading={isLoading} />
          <Stat label="执行总数" value={stats?.exec_total ?? 0} size="title" loading={isLoading} />
        </div>
      </div>

      {/* —— 图表区 —— 朱砂主线 / 墨基线 —— */}
      <div className="grid grid-cols-1 gap-10 lg:grid-cols-3 lg:gap-8">
        <div className="space-y-5 lg:col-span-2">
          <SectionLabel index="02" title="执行趋势" />
          <div className="h-[280px] w-full">
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={trendData} margin={{ top: 4, right: 8, left: -16, bottom: 0 }}>
                <CartesianGrid stroke="hsl(var(--border))" strokeDasharray="0" vertical={false} />
                <XAxis
                  dataKey="date"
                  stroke="hsl(var(--muted-foreground))"
                  fontSize={12}
                  tickLine={false}
                  axisLine={false}
                />
                <YAxis
                  stroke="hsl(var(--muted-foreground))"
                  fontSize={12}
                  tickLine={false}
                  axisLine={false}
                />
                <Tooltip
                  contentStyle={{
                    background: "hsl(var(--popover))",
                    border: "1px solid hsl(var(--border))",
                    borderRadius: "8px",
                    fontSize: "13px",
                    boxShadow: "0 1px 3px 0 rgb(0 0 0 /0.03)",
                  }}
                  labelStyle={{ color: "hsl(var(--muted-foreground))" }}
                />
                <Line type="monotone" dataKey="执行量" stroke="hsl(var(--foreground))" strokeWidth={1.5} dot={false} activeDot={{ r: 3 }} />
                <Line type="monotone" dataKey="通过率" stroke="hsl(var(--vermilion))" strokeWidth={1.5} dot={false} activeDot={{ r: 3 }} />
              </LineChart>
            </ResponsiveContainer>
          </div>
        </div>

        <div className="space-y-5">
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
                    <Cell fill="hsl(var(--foreground))" />
                    <Cell fill="hsl(var(--destructive))" />
                  </Pie>
                  <Tooltip
                    contentStyle={{
                      background: "hsl(var(--popover))",
                      border: "1px solid hsl(var(--border))",
                      borderRadius: "8px",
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
          {/* 分布图例 */}
          {hasExecutions && (
            <div className="flex items-center gap-6 text-small">
              <span className="flex items-center gap-2 text-muted-foreground">
                <span className="h-2.5 w-2.5 rounded-sm bg-foreground" /> 通过
              </span>
              <span className="flex items-center gap-2 text-muted-foreground">
                <span className="h-2.5 w-2.5 rounded-sm bg-destructive" /> 失败
              </span>
            </div>
          )}
        </div>
      </div>

      {/* —— 最近执行 —— hairline 表 —— */}
      <div className="space-y-5">
        <SectionLabel index="04" title="最近执行" />
        <div className="overflow-x-auto">
          <table className="w-full text-body">
            <thead>
              <tr className="border-b border-border text-left text-caption font-medium tracking-[0.04em] text-muted-foreground">
                <th className="py-3.5 pr-4 font-medium">名称</th>
                <th className="py-3.5 pr-4 font-medium">类型</th>
                <th className="py-3.5 pr-4 font-medium">状态</th>
                <th className="py-3.5 pr-4 font-medium">通过 / 总</th>
                <th className="py-3.5 pr-4 font-medium">触发</th>
              </tr>
            </thead>
            <tbody>
              {(recent ?? []).length === 0 ? (
                <tr>
                  <td colSpan={5} className="py-12 text-center text-small text-muted-foreground">
                    暂无执行记录
                  </td>
                </tr>
              ) : (
                (recent ?? []).map((r) => (
                  <tr
                    key={r.id}
                    className="border-b border-border transition-colors last:border-0 hover:bg-muted/40"
                  >
                    <td className="py-3.5 pr-4 font-medium text-foreground">{r.name}</td>
                    <td className="py-3.5 pr-4 text-muted-foreground">
                      {r.target_type === "suite" ? "套件" : "用例"}
                    </td>
                    <td className="py-3.5 pr-4">
                      <StatusBadge status={r.status} />
                    </td>
                    <td className="py-3.5 pr-4 tnum text-muted-foreground">
                      {r.passed} / {r.total}
                    </td>
                    <td className="py-3.5 pr-4 text-muted-foreground">{r.triggered_by}</td>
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
