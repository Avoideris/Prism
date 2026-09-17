// 操作审计（§1.12e）：把 `GET /api/v1/audit-logs` 的分页 + 过滤参数包成 hook。
//
// 后端接口是 §1.12b 就做好的（`app/api/v1/audit.py`），本轮补的是**入口** ——
// 在此之前审计只有"连库敲 SQL"一条路，管理员在角色页勾得到 `audit:view`
// 却没有任何地方能点进去。
import {
  DEFAULT_PAGE_SIZE,
  invalidatePaged,
  toQueryString,
  usePagedApi,
} from "../swr";

/** 一条审计（与后端 `schemas/audit.py::AuditLogOut` 逐字对应）。 */
export interface AuditLogItem {
  id: number;
  created_at: string;
  /** 同一次请求的全部审计行共用一个 request_id（§1.12a 的链路 id）。 */
  request_id: string | null;
  /** 执行链路 id（如 `exec-42`），跨重试/重启不变。 */
  trace_id: string | null;
  actor_type: string;
  actor_id: number | null;
  /** 操作者名字的**当时快照**：用户改名/删号后这里仍是当时的名字。 */
  actor_name: string | null;
  action: string | null;
  target_type: string | null;
  target_id: string | null;
  method: string;
  path: string;
  status_code: number;
  outcome: string;
  summary: string | null;
  /**
   * 明细的**原始 JSON 文本**，不是解析后的对象。
   *
   * 后端刻意这么给（见 `schemas/audit.py` 的 docstring）：这一列允许是
   * `{"_truncated": true, ...}` 这种"内容被截断"的标记，解析再回吐会让接口
   * 对"库里到底存了什么"说假话。消费方自己 `JSON.parse`，解析失败就原样显示。
   */
  detail: string | null;
  ip: string | null;
  user_agent: string | null;
  duration_ms: number;
}

/* ============================================================
   取值域与文案
   ============================================================ */

/**
 * 结果取值域 —— **必须与后端 `app/core/audit.py::OUTCOMES` 集合相等**。
 *
 * 后端对这两个字段做**取值域校验**（域外的值直接 400），所以前端抄错一个值
 * 不是"少一个选项"，而是"选它就报错"。集合相等由
 * `backend/tests/test_audit_page.py` 的跨端守卫钉着（解析本文件 + 比对 `core.audit`）。
 *
 * 为什么不像 `notify/meta` 那样从后端取：那会多一次请求、且多一个失败模式
 * （meta 挂了筛选框就是空的，用户以为"没有这个筛选项"）。取值域是**封闭**的
 * 三个/五个值，用守卫钉住比运行时取更稳。
 */
export const AUDIT_OUTCOMES = ["success", "denied", "failure"] as const;
export const AUDIT_ACTOR_TYPES = [
  "user",
  "ci_token",
  "record_token",
  "anonymous",
  "system",
] as const;

const OUTCOME_LABELS: Record<string, string> = {
  success: "成功",
  denied: "被拒",
  failure: "失败",
};

const ACTOR_TYPE_LABELS: Record<string, string> = {
  user: "用户",
  ci_token: "CI 令牌",
  record_token: "录制令牌",
  anonymous: "匿名",
  system: "系统",
};

/** 结果文案。**认不出的值原样显示**，不留白 —— 后端新增取值时界面上看得见，
 *  而不是变成一个空单元格（那与"这条记录没有结果"分不出来）。 */
export function outcomeLabel(value: string): string {
  return OUTCOME_LABELS[value] ?? value;
}

/** 操作者类型文案。同 `outcomeLabel`：认不出就原样显示。 */
export function actorTypeLabel(value: string): string {
  return ACTOR_TYPE_LABELS[value] ?? value;
}

/**
 * 操作者的展示名。
 *
 * 优先 `actor_name`（后端存的**当时快照**）：用户改名或删号之后，审计行里的名字
 * 不该跟着变 —— 审计的全部意义就是"当时是谁"。
 * 没有名字时退到「类型 #id」；连 id 都没有（匿名/系统）就只给类型。
 */
export function actorLabel(item: AuditLogItem): string {
  if (item.actor_name) return item.actor_name;
  const type = actorTypeLabel(item.actor_type);
  return item.actor_id === null ? type : `${type} #${item.actor_id}`;
}

/** 目标资源的展示名（`target_type#target_id`），没有目标时给空串。 */
export function targetLabel(item: AuditLogItem): string {
  if (!item.target_type && !item.target_id) return "";
  return `${item.target_type ?? "?"}#${item.target_id ?? "?"}`;
}

/* ============================================================
   过滤与查询
   ============================================================ */

/**
 * 审计的过滤条件。字段名与后端查询参数**逐字一致**（下划线命名）：
 * 中间再包一层驼峰映射，就是同一份契约的第二个名字，改名时必然漏一处。
 *
 * 时间字段是**已带时区的 ISO 串**（见 `toIsoFromLocalInput`），不是
 * `<input type="datetime-local">` 给的那种不带偏移量的本地时间串。
 */
export interface AuditFilters {
  outcome?: string;
  actor_type?: string;
  method?: string;
  action?: string;
  path?: string;
  request_id?: string;
  start?: string;
  end?: string;
}

/** 参与"筛选了几个条件"计数的键。加过滤字段时这里要一起加，否则空态文案会说少。 */
const FILTER_KEYS: (keyof AuditFilters)[] = [
  "outcome",
  "actor_type",
  "method",
  "action",
  "path",
  "request_id",
  "start",
  "end",
];

/** 实际生效的筛选条件个数（空值不算）。 */
export function activeFilterCount(filters: AuditFilters): number {
  return FILTER_KEYS.filter((k) => (filters[k] ?? "").trim() !== "").length;
}

/**
 * 拼查询串（**不含**前导 `?`）。纯函数，便于单测 —— 这一层最容易出的错
 * （空值被当成筛选、时间丢了时区、路径没转义）都是"请求发出去了、结果不对"
 * 那种看不见的错。
 *
 * `page` / `page_size` 放最后：即使调用方在 filters 里塞了同名的键，
 * 分页口径也以参数为准（不会被子集劫持）。
 */
export function buildAuditQuery(
  filters: AuditFilters,
  page: number,
  pageSize: number
): string {
  return toQueryString({ ...filters, page, page_size: pageSize });
}

/**
 * `<input type="datetime-local">` 的值 → 后端能正确解释的 ISO 串。
 *
 * **不转换就是 8 小时时差**：`datetime-local` 给的是 `"2026-09-16T10:00"`，
 * 不带偏移量；后端 `Query(None)` 的 `datetime` 对不带偏移量的串**按 UTC 解释**
 * （`api/v1/audit.py` 的 docstring 明说了），于是"今天 10:00 之后"变成
 * "今天 18:00 之后"，查出来空一片，而用户以为自己记错了时间。
 * `new Date(本地串)` 按本地时区解释 → `toISOString()` 给出带 `Z` 的 UTC 串。
 *
 * 解析不出来（用户清空输入框、或浏览器给了半截值）时返回 `undefined` ——
 * 让这个条件**整个不出现**，而不是发一个 `Invalid Date` 出去。
 */
export function toIsoFromLocalInput(value: string): string | undefined {
  const text = value.trim();
  if (!text) return undefined;
  const ms = Date.parse(text);
  return Number.isNaN(ms) ? undefined : new Date(ms).toISOString();
}

/**
 * 导出的 URL（§1.12h）。**不带 `page` / `page_size`** —— 导出的是"当前筛选下的
 * 全部匹配行"，不是当前页；这也正是导出必须做在服务端的原因（前端只有一页）。
 *
 * 与 `buildAuditQuery` 共用同一份 `toQueryString` 与同一个 `filters` 对象，
 * 所以"导出"与"列表"筛出来的必然是同一批 —— 各拼一份的症状是两者不一致，
 * 而两边都不报错（导出给合规看的正是这个集合）。
 */
export function buildAuditExportUrl(filters: AuditFilters): string {
  const q = toQueryString({ ...filters });
  return `/api/v1/audit-logs/export${q ? `?${q}` : ""}`;
}

/**
 * 审计列表（分页 + 过滤）。
 *
 * 返回 `PageEnvelope`，调用方自己取 `data.items`：摊平会丢掉 `total` / `pages`，
 * 而那正是"我是不是只看到了前 20 条越权尝试"的依据 —— 审计页上这一点尤其要紧，
 * 少看几页就可能漏掉那次试探。
 */
export function useAuditLogs(
  filters: AuditFilters = {},
  page = 1,
  pageSize = DEFAULT_PAGE_SIZE
) {
  return usePagedApi<AuditLogItem>("/audit-logs", page, pageSize, {
    ...filters,
  });
}

/**
 * 让审计列表的**所有页**缓存失效。
 *
 * 目前没有写入口（审计 append-only、没有增删改），留着是为了**一致性**：
 * 将来若有"清理过期审计"之类的动作，调用方不必知道 key 长什么样 ——
 * 分页之后 key 是 `/audit-logs?page=1&page_size=20&...`，
 * 裸路径 `mutate("/audit-logs")` **匹配不上任何一条缓存**，
 * 会变成"看着刷新了其实没有"且不报错。
 */
export function invalidateAuditLogs() {
  return invalidatePaged("/audit-logs");
}
