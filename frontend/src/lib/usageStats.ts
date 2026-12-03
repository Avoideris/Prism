/**
 * 用量统计的纯函数层。统计算法与 React/请求解耦，页面只负责组装。刻意的决定：
 * ① 峰值要 >0 才算：全零窗口返回 null（"用了 0 token 是峰值"是假话）。
 * ② 月聚合在前端做：/usage/daily 已是全量日序列，按月只是把 YYYY-MM 前缀的行加起来，口径单一。
 * ③ 热点色深 5 档，阈值与 ccusage 一致（<5%/<25%/<50%/<75%/≥75%）；返回档位序号，颜色由页面定。
 * ④ 快捷窗口的锚是数据最后一天（summary.last_day）而非今天，避免老库圈出全空窗口。
 *    返回 datetime-local 草稿串，时区口径与既有筛选一致。
 */
export interface UsageDayPoint {
  /** `YYYY-MM-DD`（UTC 日历日）；月聚合后是 `YYYY-MM`。 */
  day: string;
  rows: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  gap_rows: number;
  /** 当天/当月费用（没配价的模型不计入）。 */
  cost: number;
}

/** 峰值日：`total_tokens` 最大且 >0 的那天；全零/空窗口返回 `null`（①）。 */
export function peakDay(daily: UsageDayPoint[]): UsageDayPoint | null {
  let best: UsageDayPoint | null = null;
  for (const d of daily) {
    if (!best || d.total_tokens > best.total_tokens) best = d;
  }
  return best && best.total_tokens > 0 ? best : null;
}

/** 占窗口百分比（整数，四舍五入）。`total <= 0` 时是 0，不是 NaN。 */
export function sharePercent(part: number, total: number): number {
  if (!Number.isFinite(part) || !Number.isFinite(total) || total <= 0) return 0;
  return Math.round((part / total) * 100);
}

/** 按月聚合（②）：`day` 收成 `YYYY-MM`，各数值列求和，按月份升序。 */
export function aggregateMonthly(daily: UsageDayPoint[]): UsageDayPoint[] {
  const byMonth = new Map<string, UsageDayPoint>();
  for (const d of daily) {
    const month = d.day.slice(0, 7);
    const acc = byMonth.get(month);
    if (!acc) {
      byMonth.set(month, { ...d, day: month });
      continue;
    }
    acc.rows += d.rows;
    acc.prompt_tokens += d.prompt_tokens;
    acc.completion_tokens += d.completion_tokens;
    acc.total_tokens += d.total_tokens;
    acc.gap_rows += d.gap_rows;
    acc.cost += d.cost ?? 0;
  }
  return Array.from(byMonth.values()).sort((a, b) => a.day.localeCompare(b.day));
}

export interface CompositionSegment {
  key: "input" | "output" | "cacheCreation" | "cacheRead";
  value: number;
  /** 占合计的比例（0–1，未乘 100）；合计为 0 时各段都是 0。 */
  share: number;
}

/**
 * Token 构成（输入/输出，预留缓存两段）。
 * cacheCreation/cacheRead 现恒为 0（尚未采集缓存 token）；签名先留好，采集端落地时页面零改动。
 */
export function tokenComposition(
  input: number,
  output: number,
  cacheCreation = 0,
  cacheRead = 0
): { segments: CompositionSegment[]; total: number } {
  const values: Array<[CompositionSegment["key"], number]> = [
    ["input", input],
    ["output", output],
    ["cacheCreation", cacheCreation],
    ["cacheRead", cacheRead],
  ];
  const total = values.reduce((acc, [, v]) => acc + v, 0);
  return {
    segments: values.map(([key, value]) => ({
      key,
      value,
      share: total > 0 ? value / total : 0,
    })),
    total,
  };
}

/** 热点色深档位（③）：0 = 没有/近零，4 = 最深。`max <= 0` 时一律 0。 */
export function heatLevel(value: number, max: number): 0 | 1 | 2 | 3 | 4 {
  if (value <= 0 || max <= 0) return 0;
  const ratio = value / max;
  if (ratio < 0.05) return 0;
  if (ratio < 0.25) return 1;
  if (ratio < 0.5) return 2;
  if (ratio < 0.75) return 3;
  return 4;
}

/** 图表轴/标签的紧凑格式：1.2K / 3.4M / 5.6B（与 ccusage 面板同一套缩写）。 */
export function formatCompact(value: number): string {
  if (!Number.isFinite(value)) return "0";
  const n = Math.max(0, value);
  if (n >= 1e9) return `${(n / 1e9).toFixed(1)}B`;
  if (n >= 1e6) return `${(n / 1e6).toFixed(1)}M`;
  if (n >= 1e3) return `${(n / 1e3).toFixed(1)}K`;
  return String(Math.round(n));
}

export type UsageWindowPreset = "all" | "7d" | "30d" | "month";

/**
 * 快捷窗口 → datetime-local 草稿串（④）。
 * anchorDay 是数据最后一天（来自 summary.last_day，不接受 null）；month = 锚日所在自然月 1 号 → 锚日。
 */
export function windowRange(
  preset: UsageWindowPreset,
  anchorDay: string
): { startLocal: string; endLocal: string } {
  if (preset === "all") return { startLocal: "", endLocal: "" };
  const anchor = Date.parse(`${anchorDay}T00:00:00Z`);
  const daysBack = preset === "7d" ? 6 : preset === "30d" ? 29 : 0;
  const start =
    preset === "month"
      ? `${anchorDay.slice(0, 7)}-01`
      : new Date(anchor - daysBack * 86_400_000).toISOString().slice(0, 10);
  return { startLocal: `${start}T00:00`, endLocal: `${anchorDay}T23:59` };
}
