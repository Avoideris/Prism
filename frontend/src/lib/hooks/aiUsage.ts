// AI 调用计量（§1.12f）：把 `GET /api/v1/ai/usage` 与 `/ai/usage/summary` 包成 hook。
//
// 后端在 §1.12c 就把四个 token 列落进了 `chat_messages`，但**没有任何查询入口** ——
// 想知道"这个月用了多少 token、哪家在漏计量"，只能自己连库敲 SQL。
// 这一层补的是入口，页面在 `app/(main)/ai/usage/page.tsx`。
//
// 复用而不是重写：分页走 `usePagedApi`（§1.12d 立的基元）、查询串走 `toQueryString`、
// 本地时间转 ISO 走 `hooks/audit` 的 `toIsoFromLocalInput`。§25.5 的原话是
// **"别另起一套列表样式"** —— 第二份实现最容易出的错（空值被当成筛选、时间丢了时区）
// 都是"请求发出去了、结果不对"那种看不见的错。
import { DEFAULT_PAGE_SIZE, invalidatePaged, toQueryString, useApi, usePagedApi } from "../swr";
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
   * 上游报的用量。**`null` 是有意义的值**，不是"没填"：
   * 可能"这轮压根没连上模型"，也可能"连上了但上游没回 usage"（计量有洞）。
   * 界面必须显示「—」而不是 0 —— 渲染成 0 会让"洞"与"没用过"变成同一个数。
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
}

/** 当前筛选条件下的合计（**对整个结果集**，不是当前页）。 */
export interface ChatUsageSummary {
  rows: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  /** `usage_note` 非空的行数 = 计量有洞的行数（不是"没连上"的行数）。 */
  gap_rows: number;
  by_provider: ChatUsageByProvider[];
  by_model: ChatUsageByModel[];
}

/* ============================================================
   展示口径
   ============================================================ */

/**
 * token 数的显示。
 *
 * `null` → `—`，**不是 0**：见 `ChatUsageItem.total_tokens` 的注释。
 * 这是本文件里最要紧的一个函数 —— 把 NULL 显示成 0 会让对账表说假话。
 */
export function formatTokens(value: number | null): string {
  if (value === null || value === undefined) return "—";
  return value.toLocaleString("zh-CN");
}

/** 这一行是不是"计量有洞"。 */
export function isGap(item: ChatUsageItem): boolean {
  return item.usage_note !== null && item.usage_note !== "";
}

/**
 * 模型/供应商的显示。
 *
 * `model` 为 null 有明确含义（没有任何配置连上 / 上游没报模型名），照实说，
 * **不要回落成配置名** —— 那等于给一次没调模型的生成配张模型的凭证。
 * 入参收窄成 `Pick<…>`：`by_model` 分组行（只有 provider/model 两列）也能直接用。
 */
export function modelLabel(item: Pick<ChatUsageItem, "provider" | "model">): string {
  if (!item.model) return "未连模型";
  return item.provider ? `${item.model}（${item.provider}）` : item.model;
}

/* ============================================================
   过滤与查询
   ============================================================ */

/**
 * 过滤条件。字段名与后端查询参数**逐字一致**（下划线命名）：
 * 中间再包一层驼峰映射，就是同一份契约的第二个名字，改名时必然漏一处。
 */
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
 * 实际生效的筛选条件个数（空值不算；`gaps=false` 也算一个条件）。
 *
 * 名字带 `Usage` 前缀是**必须的**：`hooks/audit.ts` 已经导出了一个
 * `activeFilterCount`，而 `lib/hooks.ts` 是 `export *` 的 barrel ——
 * 两个同名导出会让 `tsc` 报 `TS2308: has already exported a member named ...`，
 * 且报错位置在 barrel 那一行，看不出是谁撞的。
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
  // `page` / `page_size` 放最后：即使调用方在 filters 里塞了同名的键，
  // 分页口径也以参数为准。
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
 * 导出的 URL（§1.12h）。**不带 `page` / `page_size`** —— 导出的是"当前筛选下的
 * 全部匹配行"，不是当前页（对账要的就是全部）。
 *
 * 与 `buildUsageQuery` 共用同一份 `toQueryString` 与同一个 `filters` 对象，
 * 所以导出与列表筛出来的必然是同一批。
 */
export function buildUsageExportUrl(filters: UsageFilters): string {
  const q = buildUsageQuery(filters);
  return `/api/v1/ai/usage/export${q ? `?${q}` : ""}`;
}

/**
 * 当前筛选条件下的合计。
 *
 * **单独一个请求而不是从列表算**：列表只有一页，算出来的是"本页合计"——
 * 翻一页数就变，对账时没有意义。后端另给了 `/usage/summary`（对**整个结果集**求和）。
 * 传 `null` 作为 key 可以关掉这次请求（页面在首屏之外才需要时用）。
 */
export function useAiUsageSummary(filters: UsageFilters = {}, enabled = true) {
  return useApi<ChatUsageSummary>(
    enabled ? `/ai/usage/summary${buildUsageQuery(filters)}` : null
  );
}

/**
 * 按天聚合（`/usage/daily`）。与列表/汇总**共用同一个 `filters`** ——
 * 改了筛选，三个视图一起收窄，不会出现"列表和图表对不上"。
 * 返回按 `day` 升序的数组；空结果集是 `[]`。传 `null` key 可关掉请求。
 */
export function useAiUsageDaily(filters: UsageFilters = {}, enabled = true) {
  return useApi<DailyUsage[]>(
    enabled ? `/ai/usage/daily${buildUsageQuery(filters)}` : null
  );
}
/**
 * 让计量列表的**所有页**缓存失效。
 *
 * 目前没有写入口（token 是随对话落库的，这一页只读），留着是为了**一致性**：
 * 分页之后 key 是 `/ai/usage?page=1&page_size=20&...`，
 * 裸路径 `mutate("/ai/usage")` **匹配不上任何一条缓存**，
 * 会变成"看着刷新了其实没有"且不报错。
 */
export function invalidateAiUsage() {
  return invalidatePaged("/ai/usage");
}
