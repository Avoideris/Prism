// AI 调用计量：把 GET /api/v1/ai/usage 与 /ai/usage/summary 包成 hook（页面在 ai/usage/page.tsx）。
// 复用既有基元：分页 usePagedApi、查询串 toQueryString、本地时间转 ISO 用 audit 的 toIsoFromLocalInput。
import { DEFAULT_PAGE_SIZE, invalidatePaged, toQueryString, useApi, usePagedApi } from "../swr";
import type { ExportFormat } from "./_shared";
import { toIsoFromLocalInput } from "./audit";

/** 一条计量行（与后端 `api/v1/ai/usage.py::ChatUsageOut` 逐字对应）。 */
export interface ChatUsageItem {
  id: number;
  created_at: string;
  /** `ondelete=SET NULL`：会话被删后这一列会变 null。 */
  session_id: number | null;
  /** 这一轮**真正答话**的供应商/模型。null = 没有任何配置连上（正文是降级文案）。 */
  provider: string | null;
  model: string | null;
  /**
   * 上游报的用量。null 是有意义的值（没连上模型，或连上但上游没回 usage）；
   * 界面必须显示「—」而非 0，否则"洞"与"没用过"分不出。
   */
  prompt_tokens: number | null;
  completion_tokens: number | null;
  total_tokens: number | null;
  /** 「计量有洞」的唯一可查性来源：非空 = 连上了但没拿到用量。 */
  usage_note: string | null;
  duration_ms: number | null;
}

/** 按供应商分组的汇总 —— 回答"哪家在漏计量"。 */
export interface ChatUsageByProvider {
  provider: string | null;
  rows: number;
  total_tokens: number;
  gap_rows: number;
}

/** 按（供应商, 模型）分组的汇总 —— 回答"哪个模型吃掉最多 token"。 */
export interface ChatUsageByModel {
  provider: string | null;
  /** null = 连上了但上游没报模型名（或没连上），单列一组，不并入任何已名模型。 */
  model: string | null;
  rows: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  gap_rows: number;
  /** 该模型费用：按配置单价（每 1M token）算；没配价为 0。 */
  cost: number;
}

/** 一天的聚合用量（与后端 `DailyUsageOut` 对应）。`day` 是 **UTC 日历日**字符串。 */
export interface DailyUsage {
  day: string;
  rows: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  /** 当天有洞的行数 —— "这一天没人用"（rows=0 不出现）与"有调用但全是洞"靠它分辨。 */
  gap_rows: number;
  /** 当天费用：按各模型单价加权算；没配价的模型不计入。 */
  cost: number;
}

/** 当前筛选条件下的合计（**对整个结果集**，不是当前页）。 */
export interface ChatUsageSummary {
  rows: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  /** `usage_note` 非空的行数 = 计量有洞的行数（不是"没连上"的行数）。 */
  gap_rows: number;
  /** 全窗口总费用：by_model 各组 cost 之和（没配价的模型不计入）。 */
  cost: number;
  by_provider: ChatUsageByProvider[];
  by_model: ChatUsageByModel[];
  /** 当前筛选下最早/最晚有数据的 UTC 日历日（YYYY-MM-DD），空窗口为 null。时间窗快捷段以 last_day 为锚。 */
  first_day: string | null;
  last_day: string | null;
}

/* —— 展示口径 —— */

/** token 数的显示。null → 「—」而非 0（见 ChatUsageItem.total_tokens）；显示成 0 会让对账表说假话。 */
export function formatTokens(value: number | null): string {
  if (value === null || value === undefined) return "—";
  return value.toLocaleString("zh-CN");
}

/** 这一行是不是"计量有洞"。 */
export function isGap(item: ChatUsageItem): boolean {
  return item.usage_note !== null && item.usage_note !== "";
}

/**
 * 模型/供应商的显示。model 为 null 有明确含义（没连上/上游没报模型名），照实说、不回落成配置名。
 * 入参收窄成 Pick<…>，by_model 分组行也能直接用。
 */
export function modelLabel(item: Pick<ChatUsageItem, "provider" | "model">): string {
  if (!item.model) return "未连模型";
  return item.provider ? `${item.model}（${item.provider}）` : item.model;
}

/* —— 过滤与查询 —— */

/** 过滤条件。字段名与后端查询参数逐字一致（下划线命名）。 */
export interface UsageFilters {
  provider?: string;
  model?: string;
  /** 只看某个会话（从会话页跳过来时用）。 */
  session_id?: number;
  /** true = 只看计量有洞的；false = 只看无洞的；不传 = 都要。 */
  gaps?: boolean;
  /** 已带时区的 ISO 串（见 `toIsoFromLocalInput`）。 */
  start?: string;
  end?: string;
}

/** 参与"筛选了几个条件"计数的键。加字段时这里要一起加，否则空态文案会说少。 */
const FILTER_KEYS: (keyof UsageFilters)[] = [
  "provider",
  "model",
  "session_id",
  "gaps",
  "start",
  "end",
];

/**
 * 实际生效的筛选条件个数（空值不算；gaps=false 也算一个）。
 * 名字带 Usage 前缀是必须的：audit.ts 已导出同名 activeFilterCount，barrel export * 会撞名。
 */
export function activeUsageFilterCount(filters: UsageFilters): number {
  return FILTER_KEYS.filter((k) => {
    const v = filters[k];
    if (v === undefined || v === null) return false;
    if (typeof v === "string") return v.trim() !== "";
    return true;
  }).length;
}

/** 拼查询串（**不含**前导 `?`）。纯函数，便于单测。 */
export function buildUsageQuery(
  filters: UsageFilters,
  page?: number,
  pageSize?: number
): string {
  const base = { ...filters };
  if (page === undefined || pageSize === undefined) {
    return toQueryString(base);
  }
  // page/page_size 放最后：filters 里的同名键不会劫持分页
  return toQueryString({ ...base, page, page_size: pageSize });
}

/** 计量列表（分页 + 过滤）。返回分页信封，调用方自己取 `data.items`。 */
export function useAiUsage(
  filters: UsageFilters = {},
  page = 1,
  pageSize = DEFAULT_PAGE_SIZE
) {
  return usePagedApi<ChatUsageItem>("/ai/usage", page, pageSize, { ...filters });
}

/**
 * 导出 URL。不带 page/page_size——导出的是当前筛选下的全部匹配行（对账要全部）。
 * 与 buildUsageQuery 共用 filters，保证导出与列表同源。
 */
export function buildUsageExportUrl(
  filters: UsageFilters,
  format: ExportFormat = "csv"
): string {
  const q = toQueryString({ ...filters, ...(format === "csv" ? {} : { format }) });
  return `/api/v1/ai/usage/export${q ? `?${q}` : ""}`;
}

/**
 * 当前筛选条件下的合计。单独请求 /usage/summary（对整个结果集求和），不从列表算（列表只一页）。
 * 传 null key 可关掉这次请求。
 */
export function useAiUsageSummary(filters: UsageFilters = {}, enabled = true) {
  return useApi<ChatUsageSummary>(
    enabled ? `/ai/usage/summary${buildUsageQuery(filters)}` : null
  );
}

/**
 * 按天聚合（/usage/daily）。与列表/汇总共用同一个 filters，三视图一起收窄。
 * 返回按 day 升序的数组，空结果集为 []；传 null key 可关掉请求。
 */
export function useAiUsageDaily(filters: UsageFilters = {}, enabled = true) {
  return useApi<DailyUsage[]>(
    enabled ? `/ai/usage/daily${buildUsageQuery(filters)}` : null
  );
}
/**
 * 让计量列表所有页缓存失效。这一页只读、暂无写入口，留着为一致性：
 * 分页后 key 带 ?query，裸路径 mutate 匹配不上。
 */
export function invalidateAiUsage() {
  return invalidatePaged("/ai/usage");
}
