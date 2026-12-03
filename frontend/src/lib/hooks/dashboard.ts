// 从 lib/hooks.ts 拆分（2026-09-06）：数据总览。
import { useApi } from "../swr";
import { DashboardStats } from "./types";

// ==================== 仪表盘 ====================
export function useDashboardStats() {
  return useApi<DashboardStats>("/dashboard/stats");
}

/** 执行趋势点：date / 执行量 / 通过率（与后端 /dashboard/trend 返回对齐）。 */
export interface DashboardTrendPoint {
  date: string;
  执行量: number;
  通过率: number;
}

export function useDashboardTrend(days = 7) {
  return useApi<DashboardTrendPoint[]>(`/dashboard/trend?days=${days}`);
}

export function useRecentExecutions() {
  return useApi<
    Array<{
      id: number;
      name: string;
      target_type: string;
      status: string;
      total: number;
      passed: number;
      failed: number;
      duration_ms: number;
      triggered_by: string;
    }>
  >("/dashboard/recent-executions");
}



/** 性能压测摘要行（与后端 /dashboard/perf-summary 返回对齐）。 */
export interface PerfSummaryRow {
  id: number;
  plan_id: number;
  group_id: number | null;
  status: string;
  tps: number;
  avg_rt_ms: number;
  p95_ms: number | null;
  error_rate: number;
  concurrency: number | null;
  engine: string | null;
  sla_violations: string[] | null;
  created_at: string | null;
}

export function usePerfSummary() {
  return useApi<PerfSummaryRow[]>("/dashboard/perf-summary");
}
