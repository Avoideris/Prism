// 测试执行：执行记录 / CI 触发 / 定时任务。
import { mutate } from "swr";
import api from "../api";
import { DEFAULT_PAGE_SIZE, invalidatePaged, toQueryString, useApi, usePagedApi } from "../swr";
import type { ExportFormat } from "./_shared";

// ==================== 执行 ====================
export interface ExecRecord {
  id: number;
  name: string;
  target_type: string;
  status: string;
  total: number;
  passed: number;
  failed: number;
  skipped: number;
  duration_ms: number;
  triggered_by: string;
  // HTML 报告：后端给可直接打开的 URL。kind: xhtml=pytest-xhtml 真报告 / builtin=平台自绘兜底页。
  report_html?: string | null;
  report_html_kind?: string | null;
  created_at: string | null;
}


/**
 * 执行记录列表（分页）。返回 PageEnvelope<ExecRecord>，调用方自取 items
 * （摊平会丢 total/pages——满页时分不出是最后一页还是后面还有很多）。page 的夹取交给后端。
 */
export function useExecRecords(
  filters: ExecRecordFilters = {},
  page = 1,
  pageSize = DEFAULT_PAGE_SIZE
) {
  return usePagedApi<ExecRecord>("/execution/records", page, pageSize, { ...filters });
}

/**
 * 导出 URL。不带 page/page_size——导出的是当前筛选下的全部匹配行。
 * 与 useExecRecords 共用 filters，保证导出与列表同源。
 */
export function buildRecordsExportUrl(
  filters: ExecRecordFilters,
  format: ExportFormat = "csv"
): string {
  const q = toQueryString({ ...filters, ...(format === "csv" ? {} : { format }) });
  return `/api/v1/execution/records/export${q ? `?${q}` : ""}`;
}

/** 执行记录列表改过数据后调用：让**所有页**的缓存失效（见 `swr.invalidatePaged`）。 */
export function invalidateExecRecords() {
  return invalidatePaged("/execution/records");
}

/* —— 过滤 —— */

/**
 * 执行状态取值域——必须与后端 core/exec_vocab.py::EXEC_STATUSES 相等（域外值后端 400）。
 * 用跨端守卫 test_exec_filters.py 钉住。别抄成压测那套（done 不属执行记录）。
 */
export const EXEC_STATUS_OPTIONS = [
  "pending",
  "queued",
  "running",
  "passed",
  "failed",
  "error",
] as const;

/** `target_type` 取值域（后端 `EXEC_TARGET_TYPES`）。 */
export const EXEC_TARGET_TYPE_OPTIONS = ["case", "suite"] as const;

/** `triggered_by` 取值域（后端 `EXEC_TRIGGERED_BY`）。文案复用 `lib/utils.ts::triggerLabel`。 */
export const EXEC_TRIGGERED_BY_OPTIONS = ["manual", "ci", "schedule"] as const;

/**
 * 执行记录过滤条件。字段名与后端查询参数逐字一致（下划线命名）。
 * 时间字段是已带时区的 ISO 串（见 hooks/audit.ts::toIsoFromLocalInput）。
 */
export interface ExecRecordFilters {
  status?: string;
  target_type?: string;
  triggered_by?: string;
  /** 子串匹配（后端转义了 LIKE 通配符，所以 `_` 是字面量）。 */
  name?: string;
  start?: string;
  end?: string;
}

/** 参与"筛选了几个条件"计数的键。加字段时这里要一起加，否则空态文案会说少。 */
const EXEC_FILTER_KEYS: (keyof ExecRecordFilters)[] = [
  "status",
  "target_type",
  "triggered_by",
  "name",
  "start",
  "end",
];

/** 实际生效的筛选条件个数（空值不算）。 */
export function activeExecFilterCount(filters: ExecRecordFilters): number {
  return EXEC_FILTER_KEYS.filter((k) => (filters[k] ?? "").trim() !== "").length;
}

export async function getExecRecord(id: number) {
  const response = (await api.get(`/execution/records/${id}`)) as {
    code: number;
    data: {
      status: string;
      total: number;
      passed: number;
      failed: number;
      results: unknown[];
      report_html?: string | null;
      report_html_kind?: string | null;
    };
  };
  return response.data;
}

export async function runTests(data: {
  name?: string;
  case_ids?: number[];
  suite_id?: number;
  env_id?: number;
  workers?: number;
}) {
  const res = (await api.post("/execution/run", data)) as {
    code: number;
    data: {
      record_id: number;
      status: string;
      total: number;
      passed: number;
      failed: number;
      skipped: number;
      duration_ms: number;
      results: unknown[];
      // 参数化数据集展开/截断等计划期提示（§3.7），执行结果里回显
      notes?: string[];
    };
  };
  // 列表缓存 key 带 page/page_size，裸 mutate 匹配不上，必须走 invalidatePaged
  await invalidatePaged("/execution/records");
  return res.data;
}

export async function deleteExecRecord(id: number) {
  await api.delete(`/execution/records/${id}`);
  // 列表缓存 key 带 page/page_size，裸 mutate 匹配不上（删了却"看着没删"）；走 invalidatePaged
  await invalidatePaged("/execution/records");
}

/** 执行进度事件。四种 event 的字段是后端三个 publish 点的并集，所以除 event 外全可选。 */
export interface ExecStreamEvent {
  /** accepted=已建记录待开跑（本端点自己发的）｜started=计划就绪｜step=一条用例出结果｜done=收尾 */
  event: "accepted" | "started" | "step" | "done" | string;
  record_id?: number;
  total?: number;
  /** step：已完成的执行项序号（从 1 起，参数化后一条用例摊成 N 项就是 N） */
  index?: number;
  passed?: number;
  failed?: number;
  skipped?: number;
  status?: string;
  duration_ms?: number;
  /** 计划期提示（参数化展开 / 数据集截断 / 夹具装载） */
  notes?: string[];
  /** step 携带的单条用例结果，形状同执行结果里的 results[] 元素 */
  case?: { name?: string; status?: string; error?: string; duration_ms?: number };
  /** done 且执行整体崩了才有 */
  error?: string;
  report_html?: string | null;
  report_html_kind?: string | null;
}

/**
 * 订阅执行记录的实时日志流。
 * 用 fetch+ReadableStream 而非 EventSource：需带 JWT 请求头（EventSource 只能塞 query、会写进访问日志），
 * 代价是自己按 \n\n 切帧、留缓冲区（一帧可能被拆到两个 chunk）。
 * 只有配套的异步执行入口（run-async 先回 record_id 再开跑）时这条流才有内容。
 */
export async function streamExecRecord(
  recordId: number,
  onEvent: (evt: ExecStreamEvent) => void,
  signal?: AbortSignal
): Promise<void> {
  const token = typeof window !== "undefined" ? localStorage.getItem("atp_token") : null;
  const res = await fetch(`/api/v1/execution/records/${recordId}/stream`, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
    signal,
    cache: "no-store",
  });
  if (!res.ok || !res.body) {
    throw new Error(`实时日志连接失败（HTTP ${res.status}）`);
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });

      // SSE 以空行分帧。最后一段可能是半帧，留在缓冲区里等下一个 chunk。
      const frames = buffer.split("\n\n");
      buffer = frames.pop() ?? "";
      for (const frame of frames) {
        const line = frame.split("\n").find((l) => l.startsWith("data:"));
        if (!line) continue;
        try {
          onEvent(JSON.parse(line.slice(5).trim()) as ExecStreamEvent);
        } catch {
          // 单帧坏了不该掀翻整条流：后面的帧仍然有价值
        }
      }
    }
  } finally {
    // 组件卸载/用户关窗时通知后端可以收订阅，否则总线上会挂着没人读的队列
    reader.cancel().catch(() => {});
  }
}

/**
 * 开始执行但不等结果：立刻拿到 record_id，用它连实时日志。
 * 与 runTests 分工：runTests 同步（等整场跑完才返回，CI 与直接看结果用）；两端点共用同一套执行实现。
 */
export async function runTestsAsync(data: {
  name?: string;
  case_ids?: number[];
  suite_id?: number;
  env_id?: number;
  workers?: number;
}) {
  const res = (await api.post("/execution/run-async", data)) as {
    code: number;
    data: { record_id: number; total: number; status: string };
  };
  return res.data;
}


// ==================== CI 触发 ====================
export interface CiTriggerItem {
  id: number;
  project_id: number;
  name: string;
  token: string;
  target_type: string;
  target_id: number;
  /** 执行完成后平台主动 POST 终态 JSON 过去的地址；null = 不回调。 */
  callback_url: string | null;
  enabled: boolean;
  webhook_url: string;
}

export function useCiTriggers(projectId: number | null) {
  return useApi<CiTriggerItem[]>(
    projectId ? `/ci/triggers?project_id=${projectId}` : null
  );
}

export async function createCiTrigger(data: {
  project_id: number;
  name: string;
  target_type: string;
  target_id: number;
  callback_url?: string | null;
  enabled?: boolean;
}) {
  await api.post("/ci/triggers", data);
  await mutate(`/ci/triggers?project_id=${data.project_id}`);
}

export async function updateCiTrigger(
  projectId: number,
  id: number,
  data: Record<string, unknown>
) {
  await api.put(`/ci/triggers/${id}`, data);
  await mutate(`/ci/triggers?project_id=${projectId}`);
}

export async function deleteCiTrigger(projectId: number, id: number) {
  await api.delete(`/ci/triggers/${id}`);
  await mutate(`/ci/triggers?project_id=${projectId}`);
}

/** 重新生成触发 token。 */
export async function regenerateCiToken(projectId: number, id: number) {
  await api.post(`/ci/triggers/${id}/regenerate`, {});
  await mutate(`/ci/triggers?project_id=${projectId}`);
}

// ==================== 定时任务 ====================
export interface ScheduleTaskItem {
  id: number;
  project_id: number;
  name: string;
  /** interval（每隔随机分钟）/ daily（每天定点 + 随机浮动） */
  mode: string;
  min_minutes: number;
  max_minutes: number;
  /** "HH:mm"，服务器本地墙上时间 */
  daily_time: string;
  jitter_max_minutes: number;
  /** cases（勾选用例）/ suite（整个套件）/ perf（定时压测线程组） */
  target_type: string;
  case_ids: number[];
  suite_id: number | null;
  perf_group_id: number | null;
  env_id: number | null;
  /** 勾选顺序即执行顺序：edge / chrome / none（不启动本地浏览器） */
  browsers: string[];
  workers: number;
  enabled: boolean;
  /** ISO 串（UTC，带偏移量），页面上用 toLocaleString 转本地显示 */
  next_run_at: string | null;
  last_run_at: string | null;
  last_record_id: number | null;
  last_status: string | null;
  last_error: string | null;
  created_at: string | null;
}

export function useSchedules(projectId: number | null) {
  return useApi<ScheduleTaskItem[]>(
    projectId ? `/schedules?project_id=${projectId}` : null
  );
}

export async function createSchedule(data: Record<string, unknown> & { project_id: number }) {
  await api.post("/schedules", data);
  await mutate(`/schedules?project_id=${data.project_id}`);
}

export async function updateSchedule(
  projectId: number,
  id: number,
  data: Record<string, unknown>
) {
  await api.put(`/schedules/${id}`, data);
  await mutate(`/schedules?project_id=${projectId}`);
}

export async function deleteSchedule(projectId: number, id: number) {
  await api.delete(`/schedules/${id}`);
  await mutate(`/schedules?project_id=${projectId}`);
}

/** 立刻按当前配置跑一遍（多浏览器则串行跑多遍）。不会改动排好的下次执行时间。 */
export async function runScheduleNow(projectId: number, id: number) {
  const res = await api.post(`/schedules/${id}/run-now`, {});
  await mutate(`/schedules?project_id=${projectId}`);
  return res as unknown as { message: string };
}

