// 从 lib/hooks.ts 拆分（2026-09-06）：报告 / 通知配置 / 性能测试。
import { mutate } from "swr";
import api from "../api";
import { DEFAULT_PAGE_SIZE, invalidatePaged, toQueryString, useApi, usePagedApi } from "../swr";
import { saveBlob } from "./_shared";

// ==================== 报告管理 ====================
export interface ReportItem {
  id: number;
  record_id: number;
  /** 对应的执行记录是否还在。false = 孤儿报告，磁盘产物已随记录一起被删，点开必然 404。 */
  record_exists?: boolean;
  report_type: string;
  report_path: string | null;
  name: string | null;
  status: string | null;
  total: number;
  passed: number;
  failed: number;
  pass_rate: number;
  duration_ms: number;
  created_at: string | null;
}

/**
 * 报告列表（分页，§1.12d）。
 *
 * 返回 `PageEnvelope<ReportItem>`，调用方自己取 `data.items` —— 理由同
 * `useExecRecords`：摊平会丢掉 `total` / `pages`，而那正是"有没有看到全部"的依据。
 * `test_reports` 只增不减，原先固定只回最近 50 条且界面上**没有任何提示**。
 */
export function useReports(
  filters: ReportFilters = {},
  page = 1,
  pageSize = DEFAULT_PAGE_SIZE
) {
  return usePagedApi<ReportItem>("/reports", page, pageSize, { ...filters });
}

/* ============================================================
   过滤（§1.12g）
   ============================================================ */

/**
 * 报告类型的取值域 —— **落库的那一套**（5 个），与后端
 * `core/exec_vocab.py::REPORT_TYPES` 相等（跨端守卫在
 * `backend/tests/test_exec_filters.py`）。
 *
 * **与"生成报告"时的可选值不是一回事**：生成接口能传 `html`
 * （"收编执行期已产出的 HTML"），但它落库前会被翻译成 `xhtml` / `builtin`，
 * 所以库里**永远没有 `html`** —— 拿它筛会被后端 400。
 * 生成侧的可选值见报告页的「生成报告」对话框，两处刻意分开。
 */
export const REPORT_TYPE_OPTIONS = [
  "json",
  "allure",
  "xhtml",
  "builtin",
  "native_html",
] as const;

/**
 * 报告列表的过滤条件。字段名与后端查询参数逐字一致。
 * 时间字段是已带时区的 ISO 串（见 `hooks/audit.ts::toIsoFromLocalInput`）。
 */
export interface ReportFilters {
  report_type?: string;
  record_id?: number;
  start?: string;
  end?: string;
}

/** 参与"筛选了几个条件"计数的键。 */
const REPORT_FILTER_KEYS: (keyof ReportFilters)[] = [
  "report_type",
  "record_id",
  "start",
  "end",
];

/** 实际生效的筛选条件个数（空值不算；`record_id` 是数字，0 也算"填了"）。 */
export function activeReportFilterCount(filters: ReportFilters): number {
  return REPORT_FILTER_KEYS.filter((k) => {
    const v = filters[k];
    if (v === undefined || v === null) return false;
    if (typeof v === "string") return v.trim() !== "";
    return true;
  }).length;
}

/**
 * 导出的 URL（§1.12h）。**不带 `page` / `page_size`** —— 导出的是"当前筛选下的全部匹配行"。
 *
 * 与 `useReports` 共用同一个 `filters` 对象，所以导出与列表必然同源。
 */
export function buildReportsExportUrl(filters: ReportFilters): string {
  const q = toQueryString({ ...filters });
  return `/api/v1/reports/export${q ? `?${q}` : ""}`;
}

/** 报告列表改过数据后调用：让**所有页**的缓存失效。 */
export function invalidateReports() {
  return invalidatePaged("/reports");
}

export async function generateReport(recordId: number, reportType = "json") {
  const res = (await api.post("/reports/generate", {
    record_id: recordId,
    report_type: reportType,
  })) as { code: number; data: { id: number; summary: Record<string, unknown> } };
  await invalidateReports();
  return res.data;
}

/** Allure 报告信息（来自后端 /reports/allure）。 */
export interface AllureInfo {
  results_dir?: string;
  /** 源：执行期真结果 vs 按日志重建 */
  source?: "pytest-results" | "reconstructed-from-logs";
  result_count?: number;
  /** 本机是否有可用 JRE（allure CLI 依赖） */
  java?: boolean;
  /** 是否产出了可打开的 index.html（含非官方降级预览页） */
  html_generated?: boolean;
  /** 是否为真·官方 Allure（false=降级预览页，不冒充） */
  html_official?: boolean;
  html_reason?: string;
  html_url?: string | null;
}

export async function generateAllure(recordId: number) {
  const res = (await api.post("/reports/allure", {
    record_id: recordId,
  })) as {
    code: number;
    message: string;
    data: { id: number; summary: Record<string, unknown>; allure: AllureInfo };
  };
  await invalidateReports();
  // 把后端那句据实分档的 message 一并带出（官方/预览/真结果/重建都在里头）
  return { ...res.data, message: res.message };
}

export async function getReportDetail(id: number) {
  return (await api.get(`/reports/${id}`)) as {
    code: number;
    data: {
      id: number;
      record_id: number;
      report_type: string;
      summary: Record<string, unknown>;
      created_at: string | null;
    };
  };
}

export async function deleteReport(id: number) {
  await api.delete(`/reports/${id}`);
  await invalidateReports();
}

/** 报告下载回执：文件名 + 截图三态计数（打包时才有意义）。 */
export interface ReportDownloadResult {
  filename: string;
  /** 随包本地化的截图张数 */
  shotsCopied: number;
  /** 未能随包带走的截图处数（文件已不在磁盘，或引用越界被拒） */
  shotsMissing: number;
  /** 包内入口文件（allure 为 index.html；没有则空串） */
  entry: string;
}


/** 下载报告：mode="file" 取报告本体，mode="package" 取离线 zip（§3.14）。
 *
 * **刻意走 fetch 而不是 api（axios）**，两个原因：
 * 1. 响应拦截器统一 `return response.data`，自定义响应头（截图三态计数）就没了；
 * 2. `responseType: "blob"` 下失败响应体也是 Blob，`apiErrorMessage` 只能拿到「未知错误」，
 *    而报告下不下来的原因（该重跑还是该重画）恰恰全写在后端那句 message 里。
 * 同源（Next 把 /api 代理到后端）所以自定义头直接读得到，不需要 CORS 暴露头。
 */
export async function downloadReport(
  id: number,
  mode: "file" | "package" = "file",
): Promise<ReportDownloadResult> {
  const token =
    typeof window === "undefined" ? null : localStorage.getItem("atp_token");
  const res = await fetch(
    `/api/v1/reports/${id}/${mode === "package" ? "package" : "download"}`,
    { headers: token ? { Authorization: `Bearer ${token}` } : undefined },
  );

  if (!res.ok) {
    let message = `下载失败（HTTP ${res.status}）`;
    try {
      const body = (await res.json()) as { message?: unknown; detail?: unknown };
      for (const candidate of [body?.message, body?.detail]) {
        if (typeof candidate === "string" && candidate.trim()) {
          message = candidate;
          break;
        }
      }
    } catch {
      // 不是 JSON（例如代理层的 HTML 错误页）就保留 HTTP 状态那句
    }
    throw new Error(message);
  }

  const fallback = `prism-report-${id}.${mode === "package" ? "zip" : "html"}`;
  const disposition = res.headers.get("content-disposition");
  const matched = disposition ? /filename="?([^";]+)"?/i.exec(disposition) : null;
  const filename = matched ? matched[1].trim() : fallback;
  saveBlob(await res.blob(), filename);
  return {
    filename,
    shotsCopied: Number(res.headers.get("x-prism-shots-copied") ?? 0),
    shotsMissing: Number(res.headers.get("x-prism-shots-missing") ?? 0),
    entry: res.headers.get("x-prism-package-entry") ?? "",
  };
}

// ==================== 通知配置 ====================
export interface NotifyItem {
  id: number;
  project_id: number | null;
  name: string;
  channel: string;
  config: Record<string, unknown> & { has_secret?: boolean };
  enabled: boolean;
}

/** 规则/模板的可选值与占位符，由后端 `GET /notify/meta` 给。
 *
 * 刻意**不在前端抄一份词表**：抄出去的那份会在后端加占位符时变成假话
 * （提示里没有、实际可用；或反过来，提示里有、后端不认）。 */
export interface NotifyMeta {
  when_values: string[];
  when_labels: Record<string, string>;
  placeholders: Record<string, string>;
}

export function useNotifyMeta() {
  return useApi<NotifyMeta>("/notify/meta");
}

export function useNotifyConfigs() {
  return useApi<NotifyItem[]>("/notify");
}

export async function createNotify(data: {
  project_id?: number;
  name: string;
  channel: string;
  config: Record<string, unknown>;
  enabled?: boolean;
}) {
  await api.post("/notify", data);
  await mutate("/notify");
}

export async function updateNotify(
  id: number,
  data: {
    name?: string;
    channel?: string;
    config?: Record<string, unknown>;
    enabled?: boolean;
  },
) {
  await api.put(`/notify/${id}`, data);
  await mutate("/notify");
}

export async function deleteNotify(id: number) {
  await api.delete(`/notify/${id}`);
  await mutate("/notify");
}

export async function testNotify(id: number, content?: string) {
  return (await api.post(`/notify/${id}/test`, {
    content: content ?? "【ATP 自动化测试平台】这是一条测试通知。",
  })) as { code: number; message: string; data: { success: boolean } };
}

// ==================== 性能测试 ====================
export interface PerfPlanItem {
  id: number;
  project_id: number;
  name: string;
  description: string | null;
  metrics_url: string | null;
  /** SSH 采集通道（密码永不回传，只有 host/port/username） */
  has_ssh: boolean;
  ssh: { host: string; port: number; username: string } | null;
  group_count: number;
}

export interface PerfGroupItem {
  id: number;
  plan_id: number;
  name: string;
  users: number;
  spawn_rate: number;
  duration_sec: number;
  api_ids: number[];
  /** 与 api_ids 等长的接口权重（没配过权重的位为 1），加权轮转的流量比 = 权重比 */
  api_weights: number[];
  /** 目标 RPS（null = 不限速全速压），设置后均摊到每个并发用户 */
  rps: number | null;
  /** 参数化数据集（null = 无），一个虚拟用户绑定一行（用户即账号） */
  param_dataset_id: number | null;
  /** SLA 门限（null = 不设该门槛）：TPS 下限 / P95 上限 / 错误率上限（%）。
   * 任一越线 → 该次压测终态判 failed，越线明细在 metrics.sla_violations。 */
  sla_tps: number | null;
  sla_p95_ms: number | null;
  sla_error_rate: number | null;
  /** 阶梯加压阶段表（空 = 简单模式）：[{users, ramp_sec, hold_sec}, ...]，
   * 累计并发语义：阶段 i 在 ramp_sec 秒内从上一阶段爬到 users，再持住 hold_sec。 */
  stages: PerfStage[];
  /** 前置条件执行时机：`on_start` = 每虚拟用户开跑前一次（默认，既有行为）；
   * `per_request` = 每次请求前都跑（验证码/nonce 这类一次性凭据必须用，代价是吞吐降一个量级）。 */
  pre_mode: "on_start" | "per_request";
}

export interface PerfStage {
  users: number;
  ramp_sec: number;
  hold_sec: number;
}

export interface PerfMetrics {
  total: number;
  tps: number;
  avg_rt_ms: number;
  p95_ms: number;
  min_ms?: number;
  max_ms?: number;
  errors?: number;
  error_rate: number;
  elapsed_sec?: number;
  // 压测实时（后端常采，CPU 需被测端采集故可能为 null）
  concurrency?: number;
  trans_per_sec?: number;
  cpu_used?: number | null;
  cpu_source?: string;
  // 引擎与加压真相：concurrency 报的是**真起来的**并发，configured_users 才是配置值；
  // ramp_incomplete=true 说明 users/spawn_rate 比持续时间还长，这次压根没到满并发。
  engine?: string;
  engine_note?: string;
  configured_users?: number;
  spawn_rate?: number;
  ramp_sec?: number;
  ramp_incomplete?: boolean;
  // 逐秒时序（RPS/响应时间/错误/并发），性能报告画时序图用；历史记录可能没有（早于采集）
  timeline?: { sec: number; rps: number; avg_rt_ms: number; errors: number; users: number }[];
  // 请求历史样本（JMeter View Results Tree 对标）：每条含请求头/参数/体/响应体/断言明细
  request_samples?: PerfRequestSample[];
}

export interface PerfRequestSample {
  ts: number;
  name: string;
  method: string;
  url: string;
  req_headers: Record<string, string>;
  req_params: Record<string, string>;
  req_body: string;
  status_code: number | null;
  resp_body: string;
  rt_ms: number;
  ok: boolean;
  err?: string;
  assertions?: { type: string; expected: unknown; actual: unknown; status: string; error?: string }[];
}

/** 逐秒进度帧（SSE tick），与 metrics.timeline 的桶同构，另带累计口径供指标卡实时刷新。 */
export interface PerfTick {
  sec: number;
  rps: number;
  avg_rt_ms: number;
  errors: number;
  users: number;
  total: number;
  error_rate: number;
}

export interface PerfResultItem {
  id: number;
  plan_id: number;
  group_id: number | null;
  /** running（在跑）/ done / failed / stopped（部分数据） */
  status: string;
  error: string | null;
  tps: number;
  avg_rt_ms: number;
  error_rate: number;
  metrics: PerfMetrics;
  created_at: string | null;
}

/** 压测上限（GET /perf/limits）：后端 clamp 与前端 Slider 读同一组配置，上限只写后端一处。 */
export interface PerfLimits {
  max_users: number;
  max_duration_sec: number;
  max_concurrent_runs: number;
  /** 配置的引擎模式：local（单机 locust/httpx）/ distributed（容器化 master/worker） */
  engine: string;
}

export function usePerfLimits() {
  return useApi<PerfLimits>("/perf/limits");
}

export function usePerfPlans(projectId: number | null) {
  return useApi<PerfPlanItem[]>(
    projectId ? `/perf/plans?project_id=${projectId}` : "/perf/plans"
  );
}

export function usePerfGroups(planId: number | null) {
  return useApi<PerfGroupItem[]>(planId ? `/perf/plans/${planId}/groups` : null);
}

export function usePerfResults(planId: number | null) {
  return useApi<PerfResultItem[]>(planId ? `/perf/plans/${planId}/results` : null);
}

export async function createPerfPlan(data: {
  project_id: number;
  name: string;
  description?: string;
  metrics_url?: string | null;
  /** SSH 采集通道（可选，与 metrics_url 二选一，SSH 优先） */
  ssh_host?: string | null;
  ssh_port?: number | null;
  ssh_username?: string | null;
  ssh_password?: string | null;
  ssh_key_path?: string | null;
}) {
  await api.post("/perf/plans", data);
  await mutate((k) => typeof k === "string" && k.startsWith("/perf/plans"));
}

export async function deletePerfPlan(id: number) {
  await api.delete(`/perf/plans/${id}`);
  await mutate((k) => typeof k === "string" && k.startsWith("/perf/plans"));
}

/** 设置性能计划的被测端 CPU 指标采集端点（留空则停用 CPU 采集）。 */
export async function updatePerfPlanMetricsUrl(id: number, metrics_url: string | null) {
  await api.patch(`/perf/plans/${id}/metrics`, { metrics_url });
  await mutate((k) => typeof k === "string" && k.startsWith("/perf/plans"));
}

export async function createPerfGroup(
  planId: number,
  data: {
    name: string;
    users: number;
    spawn_rate: number;
    duration_sec: number;
    api_ids: number[];
    /** 与 api_ids 等长或空；全 1/空时后端存旧形状（读侧永远兼容） */
    api_weights?: number[];
    rps?: number | null;
    param_dataset_id?: number | null;
    sla_tps?: number | null;
    sla_p95_ms?: number | null;
    sla_error_rate?: number | null;
    stages?: PerfStage[] | null;
    pre_mode?: "on_start" | "per_request";
  }
) {
  await api.post(`/perf/plans/${planId}/groups`, data);
  await mutate(`/perf/plans/${planId}/groups`);
  await mutate((k) => typeof k === "string" && k.startsWith("/perf/plans"));
}

export async function updatePerfGroup(
  planId: number,
  groupId: number,
  data: {
    name?: string;
    users?: number;
    spawn_rate?: number;
    duration_sec?: number;
    api_ids?: number[];
    api_weights?: number[];
    rps?: number | null;
    param_dataset_id?: number | null;
    stages?: PerfStage[] | null;
    sla_tps?: number | null;
    sla_p95_ms?: number | null;
    sla_error_rate?: number | null;
    pre_mode?: "on_start" | "per_request";
  }
) {
  await api.put(`/perf/plans/${planId}/groups/${groupId}`, data);
  await mutate(`/perf/plans/${planId}/groups`);
  await mutate((k) => typeof k === "string" && k.startsWith("/perf/plans"));
}

/** 删除压测报告（真删磁盘 HTML 目录，可随时重画）。 */
export async function deletePerfReport(resultId: number) {
  await api.delete(`/perf/results/${resultId}/report`);
  await mutate((k) => typeof k === "string" && k.includes("/results"));
}

/** 删除请求历史（真删 metrics 里的 request_samples/error_samples/cpu_timeline）。 */
export async function deletePerfRequests(resultId: number) {
  await api.delete(`/perf/results/${resultId}/requests`);
  await mutate((k) => typeof k === "string" && k.includes("/results"));
}

/** 彻底删除整条压测结果（真删：数据行 + 磁盘报告目录）。 */
export async function deletePerfResultAll(resultId: number) {
  await api.delete(`/perf/results/${resultId}/all`);
  await mutate((k) => typeof k === "string" && k.includes("/results"));
}

/** 删除线程组。`mode="all"` 连组带结果真删；`mode="report"` 只删该组全部结果的磁盘报告目录。
 * mode 必须透传：后端默认 all，漏传会把调用方的"只删报告"静默变成把整个线程组删掉。 */
export async function deletePerfGroup(
  planId: number,
  groupId: number,
  mode: "report" | "all" = "all",
) {
  await api.delete(`/perf/groups/${groupId}`, { params: { mode } });
  await mutate(`/perf/plans/${planId}/groups`);
  if (mode === "all") await mutate((k) => typeof k === "string" && k.includes("/results"));
}

export async function runPerf(groupId: number, envId?: number) {
  // **启动式**：后端立案（建 status=running 的结果行）后立刻返回 result_id，
  // 压测在后台跑。进度走 streamPerfRun（SSE 逐秒帧），不再需要按时长放宽 axios 超时
  // ——旧的超时公式（duration*2+60）是同步阻塞时代的产物，时长一放开必被浏览器/
  // 反代的超时先掐断。
  const res = (await api.post("/perf/run", { group_id: groupId, env_id: envId })) as {
    code: number;
    data: {
      result_id: number;
      plan_id: number;
      group_id: number;
      status: string;
      users: number;
      duration_sec: number;
      spawn_rate: number;
      stages?: { users: number; ramp_sec: number; hold_sec: number }[];
      total_duration_sec?: number | null;
    };
  };
  await mutate((k) => typeof k === "string" && k.includes("/results"));
  return res.data;
}

/** 请求停止一次在跑的压测（优雅：已采样本照常落库，status=stopped 的部分结果）。 */
export async function stopPerfRun(resultId: number) {
  const res = (await api.post(`/perf/results/${resultId}/stop`, {})) as {
    code: number;
    message: string;
    data: { result_id: number; status: string };
  };
  return res.data;
}

/** SSE 流事件（帧协议与后端 services/perf_runs 模块头一致）。 */
export interface PerfStreamEvent {
  type: "tick" | "cpu" | "done" | "stopped" | "failed" | "idle";
  result_id?: number;
  tick?: PerfTick;
  /** SSH 周期采样的实时 CPU 点（压测中逐点长出来） */
  point?: { sec: number; cpu: number };
  metrics?: PerfMetrics;
  error?: string;
}

/**
 * 订阅一次压测的逐秒进度流（后端会重放全部历史帧再跟随，所以刷新页面重挂流
 * 就能补看完整曲线）。
 *
 * **为什么不用 `EventSource`**：它不能带自定义请求头，而本平台的 JWT 在
 * `localStorage.atp_token` 里（与 execution.streamExecRecord 同一约束）。`fetch` +
 * `ReadableStream` 能正常带头，代价只是自己按 `\n\n` 切帧——一帧可能被拆到两个
 * chunk，必须留缓冲区。
 */
export async function streamPerfRun(
  resultId: number,
  onEvent: (evt: PerfStreamEvent) => void,
  signal?: AbortSignal
): Promise<void> {
  const token = typeof window !== "undefined" ? localStorage.getItem("atp_token") : null;
  const res = await fetch(`/api/v1/perf/results/${resultId}/stream`, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
    signal,
    cache: "no-store",
  });
  if (!res.ok || !res.body) {
    throw new Error(`实时进度连接失败（HTTP ${res.status}）`);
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
        if (!line) continue; // ": keep-alive" 注释帧走这里
        try {
          onEvent(JSON.parse(line.slice(5).trim()) as PerfStreamEvent);
        } catch {
          // 单帧坏了不该掀翻整条流：后面的帧仍然有价值
        }
      }
    }
  } finally {
    reader.cancel().catch(() => {});
  }
}

/** 生成一次压测结果的 HTML 报告（汇总卡片 + 逐秒时序图），返回可打开的 URL。
 * 随时可重画：读的是后端存的 metrics JSON（含 timeline），不依赖执行期。 */
export async function generatePerfReport(resultId: number) {
  const res = (await api.post(`/perf/results/${resultId}/report`, {})) as {
    data: { result_id: number; report_url: string };
  };
  return res.data;
}



/** 下载一次压测结果的原始数据包（zip：metrics.json + timeline/per_api/top_errors CSV）。 */
export async function downloadPerfData(resultId: number): Promise<void> {
  const token =
    typeof window === "undefined" ? null : localStorage.getItem("atp_token");
  const res = await fetch(`/api/v1/perf/results/${resultId}/export`, {
    headers: token ? { Authorization: `Bearer ${token}` } : undefined,
  });
  if (!res.ok) {
    let message = `导出失败（HTTP ${res.status}）`;
    try {
      const body = (await res.json()) as { message?: unknown };
      if (typeof body?.message === "string" && body.message.trim()) message = body.message;
    } catch {
      // 不是 JSON 就保留 HTTP 状态那句
    }
    throw new Error(message);
  }
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `prism-perf-${resultId}.zip`;
  a.click();
  URL.revokeObjectURL(url);
}
