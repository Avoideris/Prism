// 操作审计：把 GET /api/v1/audit-logs 的分页 + 过滤参数包成 hook。
import {
  DEFAULT_PAGE_SIZE,
  invalidatePaged,
  toQueryString,
  usePagedApi,
} from "../swr";
import type { ExportFormat } from "./_shared";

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
   * 明细的原始 JSON 文本（非解析后对象）。后端可能给 {"_truncated": true, ...} 标记，
   * 解析再回吐会失真。消费方自己 JSON.parse，失败就原样显示。
   */
  detail: string | null;
  ip: string | null;
  user_agent: string | null;
  duration_ms: number;
}

/* —— 取值域与文案 —— */

/**
 * 结果取值域——必须与后端 app/core/audit.py::OUTCOMES 相等（域外值后端 400）。
 * 取值封闭，用跨端守卫 test_audit_page.py 钉住，比从后端运行时取更稳。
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

/** 结果文案；认不出的值原样显示，便于后端新增取值时界面上看得见。 */
export function outcomeLabel(value: string): string {
  return OUTCOME_LABELS[value] ?? value;
}

/** 操作者类型文案。同 `outcomeLabel`：认不出就原样显示。 */
export function actorTypeLabel(value: string): string {
  return ACTOR_TYPE_LABELS[value] ?? value;
}

/**
 * 操作者的展示名。优先 actor_name（当时快照，改名/删号后仍是当时的名字）；
 * 没有名字退到「类型 #id」，连 id 都没有就只给类型。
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

/* —— 过滤与查询 —— */

/**
 * 审计过滤条件。字段名与后端查询参数逐字一致（下划线命名）。
 * 时间字段是已带时区的 ISO 串（见 toIsoFromLocalInput）。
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
 * 拼查询串（不含前导 ?）。纯函数便于单测。
 * page/page_size 放最后：即使 filters 里有同名键，分页口径也以参数为准。
 */
export function buildAuditQuery(
  filters: AuditFilters,
  page: number,
  pageSize: number
): string {
  return toQueryString({ ...filters, page, page_size: pageSize });
}

/**
 * <input type="datetime-local"> 的值 → 后端能正确解释的 ISO 串。
 * 不转换会差一个时区：datetime-local 不带偏移量，后端按 UTC 解释。
 * 解析不出（清空/半截值）返回 undefined，让该条件整个不出现。
 */
export function toIsoFromLocalInput(value: string): string | undefined {
  const text = value.trim();
  if (!text) return undefined;
  const ms = Date.parse(text);
  return Number.isNaN(ms) ? undefined : new Date(ms).toISOString();
}

/**
 * 导出 URL。不带 page/page_size——导出的是当前筛选下的全部匹配行，故必须做在服务端。
 * 与 buildAuditQuery 共用 filters，保证导出与列表同源。
 */
export function buildAuditExportUrl(
  filters: AuditFilters,
  format: ExportFormat = "csv"
): string {
  const q = toQueryString({ ...filters, ...(format === "csv" ? {} : { format }) });
  return `/api/v1/audit-logs/export${q ? `?${q}` : ""}`;
}

/**
 * 审计列表（分页 + 过滤）。返回 PageEnvelope，调用方自取 items（摊平会丢 total/pages）。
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
 * 让审计列表所有页缓存失效。审计 append-only 暂无写入口，留着为一致性：
 * 分页后 key 带 ?query，裸路径 mutate 匹配不上。
 */
export function invalidateAuditLogs() {
  return invalidatePaged("/audit-logs");
}

export function buildSelectedAuditExportUrl(
  ids: readonly number[],
  format: ExportFormat = "csv"
): string {
  if (!ids.length) throw new Error("至少选择一条审计记录");
  const query = new URLSearchParams();
  ids.forEach((id) => query.append("ids", String(id)));
  if (format !== "csv") query.set("format", format);
  return `/api/v1/audit-logs/export?${query}`;
}
