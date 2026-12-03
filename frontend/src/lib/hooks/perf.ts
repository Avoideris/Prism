// Performance testing hooks.
import { mutate } from "swr";
import api from "../api";
import { useApi } from "../swr";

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

/** `metrics.agents[]`：**交了终帧的**施压机逐台明细（谁贡献了数据）。
 *
 *  没交终帧的机器不进这里，而是进 `agents_lost[]` —— 两张表分别是「谁贡献了数据」
 *  与「谁没贡献」，互补且不重叠，所以前端不需要再按 status 二次判一遍。
 */
export interface PerfAgentResultRow {
  agent_id: number;
  name: string;
  /** 机器自报的容器 IP */
  host: string;
  concurrency: number;
  total: number;
  errors: number;
  error_rate: number;
  avg_rt_ms: number;
  p95_ms: number;
  /** 该机实际施压时长；远小于配置 duration 通常意味着它是被掐断的那台 */
  elapsed_sec: number;
}

/** `metrics.agents_lost[]`：中途掉线的施压机（谁没贡献数据）。 */
export interface PerfAgentLost {
  agent_id: number;
  name: string;
  /** 人话原因：心跳超时 / 等待终帧超时 */
  reason: string;
  at?: string;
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
  // concurrency 是真起来的并发，configured_users 是配置值；ramp_incomplete=true 表示没到满并发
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
  // —— PPA（施压机群）专有：谁在打、谁掉线、数据完不完整 ——
  /** 交了终帧的机器逐台明细 */
  agents?: PerfAgentResultRow[];
  /** 掉线机明细（agent_id / name / reason / at） */
  agents_lost?: PerfAgentLost[];
  /** true = 有机器中途掉线，当前指标只是剩余机器的部分数据 */
  partial?: boolean;
  /** true = 施压机没按 expected_agents 到齐（allow_short 降级开跑），并发低于配置值 */
  worker_short?: boolean;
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

/** 施压机群一行（`GET /perf/agents`）。
 *
 *  权限点就是 `perf:run`（与压测页同一个），没有另开权限点 —— 机器轴与权限轴是分开的：
 *  机器自己走 register/heartbeat 的 token 认证，人看名册走 JWT。
 *  `status`：online（空闲待命）/ busy（在跑）/ offline（掉线，久未心跳）。
 */
export interface PerfAgentItem {
  id: number;
  name: string;
  status: string;
  /** 机器自报能力：engine / locust / python 版本等 */
  capabilities: Record<string, unknown>;
  /** 机器自报环境：容器 IP、agent pid 等 */
  host_info: Record<string, unknown>;
  last_heartbeat_at: string | null;
  /** 非空 = 这台正在跑该 result_id（「哪台在打哪次」就靠它） */
  current_run_id: number | null;
  total_runs: number;
  total_requests: number;
}

/**
 * 施压机群名册。心跳是 5s 一次，所以这里跟一个 10s 轮询：机群页不自己刷新就没意义
 * （掉线与领活都是分钟级内发生的事，静态快照看不出机群在动）。
 */
export function usePerfAgents() {
  return useApi<PerfAgentItem[]>("/perf/agents", { refreshInterval: 10000 });
}

/** Prism 通过 SSH 托管的施压机。SSH 通道与 agent 心跳是两条独立健康线。 */
export interface PerfAgentHostItem {
  id: number;
  name: string;
  host: string;
  port: number;
  username: string;
  has_password: boolean;
  ssh_status: "unknown" | "online" | "offline";
  deploy_status: "pending" | "provisioning" | "running" | "error";
  ready_for_load: boolean;
  ssh_latency_ms: number | null;
  last_ssh_check_at: string | null;
  last_deployed_at: string | null;
  last_error: string | null;
  host_key_fingerprint: string | null;
  created_at: string | null;
  agent: {
    id: number;
    status: string;
    last_heartbeat_at: string | null;
    current_run_id: number | null;
  } | null;
}

export function usePerfAgentHosts() {
  return useApi<PerfAgentHostItem[]>("/perf/agent-hosts", { refreshInterval: 10000 });
}

export async function createPerfAgentHost(data: {
  name: string;
  host: string;
  port: number;
  username: string;
  password: string;
}) {
  const res = (await api.post("/perf/agent-hosts", data)) as {
    code: number;
    data: PerfAgentHostItem;
  };
  await mutate("/perf/agent-hosts");
  return res.data;
}

export async function probePerfAgentHost(id: number) {
  await api.post(`/perf/agent-hosts/${id}/probe`, {});
  await mutate("/perf/agent-hosts");
}

export async function deployPerfAgentHost(id: number) {
  await api.post(`/perf/agent-hosts/${id}/deploy`, {});
  await mutate("/perf/agent-hosts");
}

export async function deletePerfAgentHost(id: number) {
  await api.delete(`/perf/agent-hosts/${id}`);
  await Promise.all([mutate("/perf/agent-hosts"), mutate("/perf/agents")]);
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

/** `runPerf` 的可选机群参数（**只在显式给了才随请求体发出**）。 */
export interface RunPerfOpts {
  /** 机群模式（`PERF_ENGINE=prism-agent`）期望到齐的施压机台数；不传 = 不校验（向后兼容）。
   *  给了而实际不够 → 本次直接失败且原因带 `worker_short`，绝不静默少机开跑。 */
  expected_agents?: number | null;
  /** 机器不够时是否降级开跑，默认 false。降级了会在 `engine_note` 里注明并发低于配置值。 */
  allow_short?: boolean;
}

export async function runPerf(groupId: number, envId?: number, opts?: RunPerfOpts) {
  // 启动式：后端立案后立刻返回 result_id，压测在后台跑，进度走 streamPerfRun（SSE 逐秒帧）
  // 机群参数按需带上，而不是恒发 allow_short:false —— 既有契约是 body 恰为
  // {group_id, env_id}，恒发会让「没传」与「显式不降级」在请求体上不再可区分。
  const body: Record<string, unknown> = { group_id: groupId, env_id: envId };
  if (opts?.expected_agents != null) body.expected_agents = opts.expected_agents;
  if (opts?.allow_short != null) body.allow_short = opts.allow_short;
  const res = (await api.post("/perf/run", body)) as {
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
 * 订阅压测逐秒进度流（后端重放历史帧再跟随，刷新页面可补看完整曲线）。
 * 用 fetch+ReadableStream 而非 EventSource：需带 JWT 请求头，代价是自己按 \n\n 切帧、留缓冲区。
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
