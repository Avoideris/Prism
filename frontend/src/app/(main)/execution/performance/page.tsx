"use client";

import { useState, useEffect, useRef } from "react";
import { mutate } from "swr";
import { Download, ListTree } from "lucide-react";
import {
  Plus,
  Trash2,
  Play,
  Pencil,
  Gauge,
  Loader2,
  Activity,
  BarChart3,
  Square,
  Columns2,
  X,
} from "lucide-react";
import {
  PageHeader,
  Button,
  Card,
  Input,
  Textarea,
  Select,
  Modal,
  EmptyState,
  Slider,
  Segmented,
} from "@/components/ui";
import {
  useProjects,
  usePerfPlans,
  usePerfGroups,
  usePerfResults,
  usePerfLimits,
  useApis,
  useEnvironments,
  useDefaultEnv,
  useParamDatasets,
  createPerfPlan,
  deletePerfPlan,
  updatePerfPlanMetricsUrl,
  createPerfGroup,
  updatePerfGroup,
  deletePerfGroup,
  deletePerfReport,
  deletePerfRequests,
  deletePerfResultAll,
  runPerf,
  stopPerfRun,
  downloadPerfData,
  streamPerfRun,
  generatePerfReport,
  type PerfPlanItem,
  type PerfGroupItem,
  type PerfMetrics,
  type PerfResultItem,
  type PerfTick,
} from "@/lib/hooks";
import { formatDateTime } from "@/lib/utils";
import { apiErrorMessage } from "@/lib/api";
import {
  PerfTimelineChart,
  toLiveRows,
  toCompareRows,
  deltaPct,
  COMPARE_COLORS,
} from "./charts";

/** 对比面板的指标行定义：good 标方向——TPS/并发越高越好，响应/错误率越低越好。 */
const COMPARE_METRICS: {
  label: string;
  unit: string;
  get: (m: PerfMetrics) => number | undefined;
  good: "up" | "down";
}[] = [
  { label: "TPS", unit: "req/s", get: (m) => m.tps, good: "up" },
  { label: "平均响应", unit: "ms", get: (m) => m.avg_rt_ms, good: "down" },
  { label: "P95 响应", unit: "ms", get: (m) => m.p95_ms, good: "down" },
  { label: "错误率", unit: "%", get: (m) => m.error_rate, good: "down" },
  { label: "峰值并发", unit: "", get: (m) => m.concurrency, good: "up" },
  { label: "总请求", unit: "", get: (m) => m.total, good: "up" },
  { label: "持续时长", unit: "s", get: (m) => m.elapsed_sec, good: "up" },
];

/** 对比曲线的系列定义：基线用主色，对照按序取一组可区分的色。 */
function compareSeries(
  baseline: PerfResultItem,
  comparisons: PerfResultItem[],
  kind: "RPS" | "响应ms"
): { key: string; label: string; color: string }[] {
  const colors = ["hsl(var(--warning))", "hsl(var(--accent))", "hsl(var(--destructive))"];
  const tag = (i: number) => ["A", "B", "C", "D"][i] ?? String(i);
  return [
    {
      key: `A · ${kind}`,
      label: `#${baseline.id} ${kind}`,
      color: COMPARE_COLORS.a,
    },
    ...comparisons.map((c, i) => ({
      key: `${tag(i + 1)} · ${kind}`,
      label: `#${c.id} ${kind}`,
      color: colors[i % colors.length],
    })),
  ];
}

export default function PerformancePage() {
  const { data: projects } = useProjects();
  const [projectId, setProjectId] = useState<number | null>(null);
  const activeProject = projectId ?? projects?.[0]?.id ?? null;

  const { data: plans, isLoading } = usePerfPlans(activeProject);
  // 以 id 持有选中态，详情始终读列表最新数据（改采集端点后无需手动同步副本）
  const [activePlanId, setActivePlanId] = useState<number | null>(null);
  const activePlan: PerfPlanItem | null = plans?.find((p) => p.id === activePlanId) ?? null;
  const { data: groups } = usePerfGroups(activePlan?.id ?? null);
  const { data: results } = usePerfResults(activePlan?.id ?? null);
  const { data: apis } = useApis(activeProject);
  const { data: envs } = useEnvironments(activeProject);
  const { data: datasets } = useParamDatasets(activeProject);
  // 上限只写后端一处（PERF_MAX_*），前端 Slider 跟随；加载完成前先用默认安全线占位
  const { data: limits } = usePerfLimits();
  const maxUsers = limits?.max_users ?? 100;
  const maxDuration = limits?.max_duration_sec ?? 30;

  const [planOpen, setPlanOpen] = useState(false);
  const [groupOpen, setGroupOpen] = useState(false);
  // 编辑模式：非空 = 弹窗是"编辑线程组"（提交走 PUT 而不是 POST）
  const [editingGroupId, setEditingGroupId] = useState<number | null>(null);
  // 在跑的压测：后端立案即返回 result_id，压测活在后台任务里（页面刷新/切走都不中断）
  const [running, setRunning] = useState<{ resultId: number; groupId: number } | null>(null);
  const [reporting, setReporting] = useState<number | null>(null);
  // 默认选第一个环境：默认「不指定环境」时没有 base_url，接口的相对路径拼不出完整地址。
  const [envId, setEnvId] = useDefaultEnv(activeProject, envs);
  const [liveTicks, setLiveTicks] = useState<PerfTick[]>([]);
  const [liveCpu, setLiveCpu] = useState<{ sec: number; cpu: number }[]>([]);
  const [liveMetrics, setLiveMetrics] = useState<PerfMetrics | null>(null);
  const [runError, setRunError] = useState<string | null>(null);
  // 实时流句柄与重入守卫：流断开时靠 results 里 status=running 的行重新挂流（后端帧重放自愈）
  const streamRef = useRef<AbortController | null>(null);
  const resumedRef = useRef<number | null>(null);
  const retriesRef = useRef(0);
  // 对比选择（基线锁定模式）：第一个勾选的是**基准**，后续勾的是与它对照的
  // 结果（最多 3 条对照）。勾选顺序即语义顺序，基准永远排第一。
  const [compareIds, setCompareIds] = useState<number[]>([]);
  const baselineId = compareIds[0] ?? null;
  // 请求历史面板：展示某次压测的 request_samples（JMeter View Results Tree 对标）
  const [reqHistory, setReqHistory] = useState<PerfResultItem | null>(null);
  // 删除确认弹框：kind = result（单条结果）/ group（线程组）；三按钮：删除报告/彻底删除/取消
  const [confirmDelete, setConfirmDelete] = useState<{
    kind: "result" | "group";
    id: number;
    label: string;
  } | null>(null);

  const [planForm, setPlanForm] = useState({
    name: "", description: "", metrics_url: "",
    // SSH 采集通道：方式切换 + 四项
    collector: "ssh" as "ssh" | "url",
    ssh_host: "", ssh_port: "22", ssh_username: "root", ssh_password: "",
    ssh_key_path: "",
  });
  // 计划名称必填提示（提交时点亮，输入即清）
  const [planErrors, setPlanErrors] = useState<{ name?: string }>({});
  // 线程组名称/接口必填提示
  const [groupErrors, setGroupErrors] = useState<{ name?: string; apis?: string }>({});
  const [metricsDraft, setMetricsDraft] = useState("");
  const [metricsSaving, setMetricsSaving] = useState(false);
  const [groupForm, setGroupForm] = useState({
    name: "",
    users: 10,
    spawn_rate: 1,
    duration_sec: 30,
    api_ids: [] as number[],
    // 接口权重（api_id → weight），没填的默认 1；全部为 1 时后端存旧形状
    api_weights: {} as Record<number, number>,
    // 目标 RPS：空串 = 不限速全速压
    rps: "" as string,
    param_dataset_id: null as number | null,
    // SLA 门限：空串 = 不设该门槛（传 null 给后端）
    sla_tps: "" as string,
    sla_p95_ms: "" as string,
    sla_error_rate: "" as string,
    // 前置条件执行时机（默认跟后端一致：on_start）
    pre_mode: "on_start" as "on_start" | "per_request",
    // 加压模式：simple（并发/每秒启动/持续时间）| stepping（阶梯阶段表）
    mode: "simple" as "simple" | "stepping",
    stages: [] as { users: string; ramp_sec: string; hold_sec: string }[],
    // 阶梯预设生成器（JMeter Stepping Thread Group 风格）
    preset: { start: "10", step: "10", ramp: "10", hold: "20", steps: "5", tailHold: "60" },
  });

  useEffect(() => {
    if (!plans) return;
    if (!plans.find((p) => p.id === activePlanId)) {
      setActivePlanId(plans[0]?.id ?? null);
    }
  }, [plans, activePlanId]);

  // 切换计划时把采集端点草稿重置为该计划的当前值，并清掉对比选择（跨计划对比没有意义：
  // 不同计划压的接口都不一样，数字摆一起只会误导）
  useEffect(() => {
    setMetricsDraft(plans?.find((p) => p.id === activePlanId)?.metrics_url ?? "");
    setCompareIds([]);
  }, [activePlanId, plans]);

  function finishRun() {
    streamRef.current?.abort();
    streamRef.current = null;
    setRunning(null);
    if (activePlan) mutate(`/perf/plans/${activePlan.id}/results`);
  }

  /** 订阅一次压测的实时帧流。后端会先重放全部历史帧再跟随——刷新页面/断线重挂都靠它。 */
  function subscribeRun(resultId: number) {
    streamRef.current?.abort();
    const ctrl = new AbortController();
    streamRef.current = ctrl;
    streamPerfRun(resultId, (evt) => {
      if (evt.type === "tick" && evt.tick) {
        setLiveTicks((prev) => [...prev, evt.tick!]);
        return;
      }
      if (evt.type === "cpu" && evt.point) {
        // SSH 周期采样的实时 CPU 点（配了 SSH 采集才有）
        setLiveCpu((prev) => [...prev, evt.point!]);
        return;
      }
      if (evt.type === "done" || evt.type === "stopped") {
        if (evt.metrics) setLiveMetrics(evt.metrics);
        finishRun();
        return;
      }
      if (evt.type === "failed") {
        setRunError(evt.error || "压测失败");
        finishRun();
        return;
      }
      if (evt.type === "idle") {
        finishRun(); // 后端说没在跑：以历史为准收线
      }
    }, ctrl.signal).catch((e) => {
      if (ctrl.signal.aborted) return;
      // 连接断了不等于压测断了：后台任务照跑。刷新历史后 resume 效应会重挂流补看曲线；
      // 连断 3 次就放弃实时（结果以后台落库 + 历史刷新为准）。
      retriesRef.current += 1;
      if (retriesRef.current < 3) {
        resumedRef.current = null;
        if (activePlan) mutate(`/perf/plans/${activePlan.id}/results`);
      } else {
        setRunError("实时连接已断开，压测仍在后台进行，结果稍后出现在「压测历史」");
        streamRef.current = null;
        setRunning(null);
      }
      void e;
    });
  }

  async function handleRun(group: { id: number }) {
    if (running) return;
    setRunError(null);
    setLiveMetrics(null);
    setLiveTicks([]);
    setLiveCpu([]);
    retriesRef.current = 0;
    try {
      const res = await runPerf(group.id, envId ?? undefined);
      setRunning({ resultId: res.result_id, groupId: res.group_id });
      subscribeRun(res.result_id);
    } catch (e) {
      alert("压测启动失败：" + apiErrorMessage(e));
    }
  }

  async function handleStop() {
    if (!running) return;
    try {
      await stopPerfRun(running.resultId);
      // 不在这里收线：等引擎真正收工的 stopped 终帧回来（带部分 metrics）再 finish
    } catch (e) {
      alert("停止失败：" + apiErrorMessage(e));
    }
  }

  // 进页面/切计划时发现还有在跑的压测（页面刷新、切走再回来）：重挂流，帧重放补全曲线
  useEffect(() => {
    if (running) return;
    const r: PerfResultItem | undefined = results?.find((x) => x.status === "running");
    if (!r || resumedRef.current === r.id) return;
    resumedRef.current = r.id;
    retriesRef.current = 0;
    setLiveMetrics(null);
    setLiveTicks([]);
    setLiveCpu([]);
    setRunning({ resultId: r.id, groupId: r.group_id ?? -1 });
    subscribeRun(r.id);
  }, [results, running]);

  async function handleCreatePlan() {
    // 必填校验前置：计划名缺失在字段下出红字（不再静默 return）
    if (!planForm.name.trim()) {
      setPlanErrors({ name: "请输入计划名称" });
      return;
    }
    if (!activeProject) {
      alert("请先选择一个项目");
      return;
    }
    setPlanErrors({});
    try {
      await createPerfPlan({
      project_id: activeProject,
      name: planForm.name,
      description: planForm.description || undefined,
      metrics_url:
        planForm.collector === "url" ? planForm.metrics_url.trim() || null : null,
      ssh_host:
        planForm.collector === "ssh" ? planForm.ssh_host.trim() || null : null,
      ssh_port:
        planForm.collector === "ssh" && planForm.ssh_port
          ? Number(planForm.ssh_port) || 22
          : null,
      ssh_username: planForm.collector === "ssh" ? planForm.ssh_username || null : null,
      ssh_password: planForm.collector === "ssh" ? planForm.ssh_password || null : null,
      ssh_key_path: planForm.collector === "ssh" ? planForm.ssh_key_path.trim() || null : null,
    });
    setPlanOpen(false);
    setPlanForm({
      name: "", description: "", metrics_url: "",
      collector: "ssh", ssh_host: "", ssh_port: "22", ssh_username: "root", ssh_password: "",
      ssh_key_path: "",
    });
    } catch (e) {
      alert("创建失败：" + apiErrorMessage(e));
    }
  }

  async function handleSaveMetricsUrl() {
    if (!activePlan || metricsSaving) return;
    setMetricsSaving(true);
    try {
      await updatePerfPlanMetricsUrl(activePlan.id, metricsDraft.trim() || null);
    } catch (e) {
      alert("保存失败：" + apiErrorMessage(e));
    } finally {
      setMetricsSaving(false);
    }
  }

  function openEditGroup(g: PerfGroupItem) {
    setGroupForm({
      name: g.name,
      users: g.users,
      spawn_rate: g.spawn_rate,
      duration_sec: g.duration_sec,
      api_ids: [...g.api_ids],
      api_weights: Object.fromEntries(g.api_ids.map((id, i) => [id, g.api_weights[i] ?? 1])),
      rps: g.rps != null ? String(g.rps) : "",
      param_dataset_id: g.param_dataset_id,
      sla_tps: g.sla_tps != null ? String(g.sla_tps) : "",
      sla_p95_ms: g.sla_p95_ms != null ? String(g.sla_p95_ms) : "",
      sla_error_rate: g.sla_error_rate != null ? String(g.sla_error_rate) : "",
      // 老行可能没这列（自愈补列前读到的缓存），兑成默认值而不是 undefined
      pre_mode: g.pre_mode === "per_request" ? "per_request" : "on_start",
      mode: g.stages.length > 0 ? "stepping" : "simple",
      stages: g.stages.map((s) => ({
        users: String(s.users),
        ramp_sec: String(s.ramp_sec),
        hold_sec: String(s.hold_sec),
      })),
      preset: groupForm.preset,
    });
    setEditingGroupId(g.id);
    setGroupOpen(true);
  }

  async function handleSaveGroup() {
    if (editingGroupId != null && activePlan) {
      // 编辑：PUT
      const rpsNum = groupForm.rps.trim() ? Math.max(1, Number(groupForm.rps) || 0) : null;
      const numOrNull = (v: string) => (v.trim() === "" ? null : Number(v) || null);
      const stagesOut =
        groupForm.mode === "stepping"
          ? groupForm.stages.map((s) => ({
              users: Math.max(0, Number(s.users) || 0),
              ramp_sec: Math.max(0, Number(s.ramp_sec) || 0),
              hold_sec: Math.max(0, Number(s.hold_sec) || 0),
            }))
          : null;
      await updatePerfGroup(activePlan.id, editingGroupId, {
        name: groupForm.name,
        users: groupForm.users,
        spawn_rate: groupForm.spawn_rate,
        duration_sec: groupForm.duration_sec,
        api_ids: groupForm.api_ids,
        api_weights: groupForm.api_ids.map((id) => groupForm.api_weights[id] ?? 1),
        rps: rpsNum,
        param_dataset_id: groupForm.param_dataset_id,
        sla_tps: numOrNull(groupForm.sla_tps),
        sla_p95_ms: numOrNull(groupForm.sla_p95_ms),
        sla_error_rate: numOrNull(groupForm.sla_error_rate),
        pre_mode: groupForm.pre_mode,
        stages: stagesOut,
      });
      setGroupOpen(false);
      setEditingGroupId(null);
      return;
    }
    await handleCreateGroup();
  }

  async function handleCreateGroup() {
    if (!activePlan || !groupForm.name.trim() || groupForm.api_ids.length === 0) return;
    const rpsNum = groupForm.rps.trim() ? Math.max(1, Number(groupForm.rps) || 0) : null;
    if (groupForm.rps.trim() && (!rpsNum || rpsNum < 1)) {
      alert("目标 RPS 必须是 ≥1 的整数，或留空不限速");
      return;
    }
    const numOrNull = (v: string) => (v.trim() === "" ? null : Number(v) || null);
    const stagesOut =
      groupForm.mode === "stepping"
        ? groupForm.stages.map((s) => ({
            users: Math.max(0, Number(s.users) || 0),
            ramp_sec: Math.max(0, Number(s.ramp_sec) || 0),
            hold_sec: Math.max(0, Number(s.hold_sec) || 0),
          }))
        : null;
    await createPerfGroup(activePlan.id, {
      ...groupForm,
      // 权重数组与 api_ids 对位；没填的位补 1
      api_weights: groupForm.api_ids.map((id) => groupForm.api_weights[id] ?? 1),
      rps: rpsNum,
      param_dataset_id: groupForm.param_dataset_id,
      sla_tps: numOrNull(groupForm.sla_tps),
      sla_p95_ms: numOrNull(groupForm.sla_p95_ms),
      sla_error_rate: numOrNull(groupForm.sla_error_rate),
      pre_mode: groupForm.pre_mode,
      stages: stagesOut,
    });
    setGroupOpen(false);
    setGroupForm({
      name: "", users: 10, spawn_rate: 1, duration_sec: Math.min(30, maxDuration),
      api_ids: [], api_weights: {}, rps: "", param_dataset_id: null,
      sla_tps: "", sla_p95_ms: "", sla_error_rate: "", pre_mode: "on_start",
      mode: "simple", stages: [],
      preset: { start: "10", step: "10", ramp: "10", hold: "20", steps: "5", tailHold: "60" },
    });
  }

  async function handleReport(resultId: number) {
    // 报告随时可重画（后端读存好的 metrics JSON 现画），生成后新标签打开
    setReporting(resultId);
    try {
      const { report_url } = await generatePerfReport(resultId);
      window.open(report_url, "_blank", "noopener");
    } catch (e) {
      alert("生成报告失败：" + apiErrorMessage(e));
    } finally {
      setReporting(null);
    }
  }

  const fmt = (v: number | null | undefined, digits = 0) =>
    v == null || Number.isNaN(v) ? "—" : digits ? v.toFixed(digits) : String(Math.round(v));

  // 展示精度只立一处：指标卡与下方「压测历史」渲染的是同一次压测的同一个字段，
  // 两边各写一个位数就会在同一屏上出现 8.5 和 8.52 两个数（真机门禁抓到过）。
  const D = 2;

  // 加压时长：users/spawn_rate。比持续时间还长就说明这次到不了配置的并发（后端同口径 clamp）
  const rampSec =
    Math.round((groupForm.users / Math.max(1, Math.min(groupForm.spawn_rate || 1, groupForm.users))) * 10) / 10;

  const metrics = liveMetrics
    ? [
        { label: "总请求", value: fmt(liveMetrics.total), unit: "次" },
        {
          label: "事务处理速度",
          value: fmt(liveMetrics.tps, D),
          unit: "req/s",
        },
        { label: "并发量", value: fmt(liveMetrics.concurrency), unit: "并发" },
        { label: "平均响应", value: fmt(liveMetrics.avg_rt_ms, D), unit: "ms" },
        { label: "P95 响应", value: fmt(liveMetrics.p95_ms, D), unit: "ms" },
        { label: "错误率", value: fmt(liveMetrics.error_rate, D), unit: "%" },
        {
          label: "服务器 CPU",
          value: fmt(liveMetrics.cpu_used, 1),
          unit:
            liveMetrics.cpu_used != null
              ? liveMetrics.cpu_source
                ? `% · ${liveMetrics.cpu_source}`
                : "%"
              : liveMetrics.cpu_source || "(未配置采集端点)",
        },
      ]
    : [];

  // 实时指标卡：取最后一帧 tick 的累计口径（total/error_rate），当前值取本秒桶
  const lastTick = liveTicks.length ? liveTicks[liveTicks.length - 1] : null;
  const liveStats = lastTick
    ? [
        { label: "已运行", value: fmt(lastTick.sec + 1), unit: "s" },
        { label: "当前 RPS", value: fmt(lastTick.rps), unit: "req/s" },
        { label: "在场并发", value: fmt(lastTick.users), unit: "并发" },
        { label: "平均响应", value: fmt(lastTick.avg_rt_ms, D), unit: "ms" },
        { label: "累计请求", value: fmt(lastTick.total), unit: "次" },
        { label: "累计错误率", value: fmt(lastTick.error_rate, D), unit: "%" },
      ]
    : [];

  // 对比选择（勾选顺序即展示顺序，展示时按 id 归一成"基准=较早的一条"）
  const compareResults = compareIds
    .map((id) => results?.find((r) => r.id === id))
    .filter((r): r is PerfResultItem => !!r && (r.status === "done" || r.status === "stopped"));
  const [cA, cB] =
    compareResults.length === 2
      ? compareResults[0].id <= compareResults[1].id
        ? [compareResults[0], compareResults[1]]
        : [compareResults[1], compareResults[0]]
      : [null, null];

  async function runDelete(kind: "result" | "group", id: number, mode: "report" | "all") {
    try {
      if (kind === "result") {
        if (mode === "report") {
          await deletePerfReport(id);
        } else {
          await deletePerfResultAll(id);
          if (reqHistory?.id === id) setReqHistory(null);
          if (compareIds.includes(id)) setCompareIds((prev) => prev.filter((x) => x !== id));
        }
      } else {
        if (activePlan) {
          await deletePerfGroup(activePlan.id, id, mode);
        }
      }
      setConfirmDelete(null);
    } catch (e) {
      alert("删除失败：" + apiErrorMessage(e));
    }
  }

  const toggleCompare = (id: number) =>
    setCompareIds((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id].slice(-3)
    );

  return (
    <div className="space-y-10 lg:space-y-14">
      <PageHeader
        eyebrow="02 / 执行"
        title="性能测试"
        description="配置压测计划与线程组，引用接口进行并发压测"
        actions={
          <div className="flex items-center gap-2.5">
            <Select
              value={activeProject ?? ""}
              onChange={(e) => {
                setProjectId(Number(e.target.value));
                setActivePlanId(null);
                setEnvId(null);
              }}
            >
              {projects?.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </Select>
            <Button onClick={() => setPlanOpen(true)} disabled={!activeProject}>
              <Plus className="h-4 w-4" /> 新建计划
            </Button>
          </div>
        }
      />

      {/* 实时进度 —— 压测在后台跑（切走页面不中断），这里吃 SSE 的逐秒 tick */}
      {running && (
        <div className="border-y border-border py-8">
          <div className="mb-5 flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2.5 text-body font-medium text-foreground">
              <Loader2 className="h-4 w-4 animate-spin text-primary" />
              压测中 · 第 {fmt(lastTick ? lastTick.sec + 1 : 0)}s
              <span className="text-caption font-normal text-muted-foreground">
                （结果 #{running.resultId}，切走页面压测不中断）
              </span>
            </div>
            <Button size="sm" variant="ghost" onClick={handleStop}>
              <Square className="h-3.5 w-3.5" /> 停止压测
            </Button>
          </div>
          {liveStats.length > 0 && (
            <div className="mb-6 grid grid-cols-3 gap-x-6 gap-y-6 sm:grid-cols-6">
              {liveStats.map((m) => (
                <div key={m.label} className="flex flex-col gap-1">
                  <span className="text-caption font-medium uppercase tracking-wide text-muted-foreground">
                    {m.label}
                  </span>
                  <span className="text-title tnum font-semibold text-foreground">
                    {m.value}
                    <span className="ml-1 text-small font-normal text-muted-foreground">{m.unit}</span>
                  </span>
                </div>
              ))}
            </div>
          )}
          {liveTicks.length > 0 ? (
            <div className="grid gap-6 lg:grid-cols-2">
              <div>
                <p className="mb-2 text-caption text-muted-foreground">吞吐 / 并发（逐秒）</p>
                <PerfTimelineChart
                  data={toLiveRows(liveTicks)}
                  xKey="sec"
                  height={200}
                  series={[
                    { key: "RPS", label: "RPS", color: "hsl(var(--primary))" },
                    { key: "并发", label: "并发", color: "hsl(var(--accent))", yAxis: "right" },
                  ]}
                />
              </div>
              <div>
                <p className="mb-2 text-caption text-muted-foreground">平均响应（逐秒）</p>
                <PerfTimelineChart
                  data={toLiveRows(liveTicks)}
                  xKey="sec"
                  height={200}
                  series={[{ key: "响应ms", label: "平均响应 ms", color: "hsl(var(--warning))" }]}
                />
              </div>
              {liveCpu.length > 0 && (
                <div>
                  <p className="mb-2 text-caption text-muted-foreground">
                    被测端 CPU（SSH 采样，实时）
                  </p>
                  <PerfTimelineChart
                    data={liveCpu.map((p) => ({ sec: `${p.sec}s`, "CPU%": p.cpu }))}
                    xKey="sec"
                    height={200}
                    series={[{ key: "CPU%", label: "被测端 CPU %", color: "hsl(var(--destructive))" }]}
                  />
                </div>
              )}
            </div>
          ) : (
            <p className="text-small text-muted-foreground">正在启动引擎，逐秒数据马上就绪…</p>
          )}
        </div>
      )}

      {runError && (
        <div className="flex items-center justify-between rounded-lg border border-destructive/30 bg-destructive/5 px-4 py-3">
          <span className="text-small text-destructive">{runError}</span>
          <button onClick={() => setRunError(null)} className="text-muted-foreground hover:text-foreground">
            <X className="h-4 w-4" />
          </button>
        </div>
      )}

      {/* 终态指标 —— Minimal：数字即视觉，发丝分隔，无卡片背景 */}
      {!running && liveMetrics && (
        <div className="border-y border-border">
          <div className="grid grid-cols-2 gap-x-6 gap-y-8 py-8 sm:grid-cols-3 lg:grid-cols-4 lg:gap-x-8 xl:grid-cols-7">
            {metrics.map((m) => (
              <div key={m.label} className="flex flex-col gap-1.5">
                <span className="text-caption font-medium uppercase tracking-wide text-muted-foreground">
                  {m.label}
                </span>
                <span data-stat className="text-title tnum text-foreground font-semibold">
                  {m.value}
                  <span className="ml-1 text-small font-normal text-muted-foreground">{m.unit}</span>
                </span>
              </div>
            ))}
          </div>
          {/* 这一行是「这组数是怎么压出来的」：引擎、加压是否跑完、有没有降级。
              「并发量」报的是真起来的并发，所以没到满并发时必须在这里说清楚。 */}
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1 pb-5 text-caption text-muted-foreground">
            <span>引擎 {liveMetrics.engine ?? "—"}</span>
            <span>
              持续 {fmt(liveMetrics.elapsed_sec, 1)}s · 加压 {fmt(liveMetrics.ramp_sec, 1)}s
              （每秒启动 {fmt(liveMetrics.spawn_rate)}）
            </span>
            {liveMetrics.ramp_incomplete && (
              <span className="text-warning">
                加压未跑完，未达配置的 {fmt(liveMetrics.configured_users)} 并发
              </span>
            )}
            {liveMetrics.engine_note && <span className="text-warning">{liveMetrics.engine_note}</span>}
          </div>
        </div>
      )}

      {isLoading ? (
        <Card className="p-10 text-center text-small text-muted-foreground">加载中…</Card>
      ) : !plans || plans.length === 0 ? (
        <EmptyState
          title="还没有性能测试计划"
          action={
            <Button onClick={() => setPlanOpen(true)} disabled={!activeProject}>
              <Plus className="h-4 w-4" /> 新建计划
            </Button>
          }
        />
      ) : (
        <div className="grid grid-cols-1 gap-5 lg:grid-cols-[260px_1fr] xl:gap-6">
          {/* 计划列表 */}
          <Card className="p-2">
            {plans.map((p) => (
              <div
                key={p.id}
                onClick={() => setActivePlanId(p.id)}
                className={
                  "group flex cursor-pointer items-center gap-2.5 rounded-md px-3 py-2.5 text-body transition-colors " +
                  (activePlan?.id === p.id
                    ? "bg-muted text-foreground"
                    : "text-muted-foreground hover:bg-muted/60 hover:text-foreground")
                }
              >
                <Gauge className="h-4 w-4 shrink-0" />
                <div className="min-w-0 flex-1">
                  <div className="truncate font-medium">{p.name}</div>
                  <div className="text-caption text-muted-foreground tnum">{p.group_count} 个线程组</div>
                </div>
                <button
                  onClick={(e) => {
                    e.stopPropagation();
                    if (confirm(`删除计划「${p.name}」？`)) deletePerfPlan(p.id);
                  }}
                  className="opacity-0 transition-opacity group-hover:opacity-100"
                >
                  <Trash2 className="h-3.5 w-3.5 text-muted-foreground transition-colors hover:text-destructive" />
                </button>
              </div>
            ))}
          </Card>

          {/* 计划详情 */}
          <div className="space-y-5">
            <Card className="p-5">
              {!activePlan ? (
                <div className="py-12 text-center text-small text-muted-foreground">请选择计划</div>
              ) : (
                <>
                  <div className="mb-5 flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
                    <div>
                      <h3 className="text-body font-semibold text-foreground">{activePlan.name}</h3>
                      <p className="mt-1 text-small text-muted-foreground">
                        {activePlan.description || "暂无描述"}
                      </p>
                    </div>
                    <div className="flex items-center gap-2.5">
                      <Select
                        value={envId ?? ""}
                        onChange={(e) => setEnvId(e.target.value ? Number(e.target.value) : null)}
                      >
                        <option value="">不指定环境</option>
                        {envs?.map((en) => (
                          <option key={en.id} value={en.id}>
                            {en.name}
                          </option>
                        ))}
                      </Select>
                      <Button variant="default" onClick={() => setGroupOpen(true)}>
                        <Plus className="h-4 w-4" /> 新增线程组
                      </Button>
                    </div>
                  </div>

                  {/* CPU 采集端点：建计划后仍可随时改（PATCH /perf/plans/{id}/metrics） */}
                  <div className="mb-5 flex flex-col gap-2 border-t border-border pt-4 sm:flex-row sm:items-center">
                    <label className="shrink-0 text-small text-muted-foreground">CPU 采集端点</label>
                    <Input
                      className="flex-1 font-mono"
                      value={metricsDraft}
                      onChange={(e) => setMetricsDraft(e.target.value)}
                      placeholder='留空不采集；如 http://被测端:port/metrics 返回 {"cpu": 0~100}'
                    />
                    <Button
                      variant="default"
                      onClick={handleSaveMetricsUrl}
                      disabled={metricsSaving || metricsDraft.trim() === (activePlan.metrics_url ?? "")}
                    >
                      {metricsSaving ? <Loader2 className="h-4 w-4 animate-spin" /> : null}
                      {metricsSaving ? "保存中…" : "保存"}
                    </Button>
                  </div>

                  {!groups || groups.length === 0 ? (
                    <div className="rounded-lg border border-dashed border-border py-10 text-center text-small text-muted-foreground">
                      暂无线程组，点击「新增线程组」配置压测参数
                    </div>
                  ) : (
                    <div className="space-y-2.5">
                      {groups.map((g) => (
                        <div
                          key={g.id}
                          className="flex flex-col gap-3 rounded-lg border border-border px-4 py-3 sm:flex-row sm:items-center"
                        >
                          <Activity className="h-4 w-4 text-muted-foreground" />
                          <div className="flex-1">
                            <div className="text-body font-medium text-foreground">{g.name}</div>
                            <div className="text-small text-muted-foreground tnum">
                              {g.users} 并发 · 每秒启动 {g.spawn_rate} · {g.duration_sec}s ·{" "}
                              {g.api_ids.length} 个接口
                              {g.rps != null && ` · 目标 ${g.rps} RPS`}
                              {g.param_dataset_id != null && " · 参数化"}
                              {g.sla_tps != null && " · SLA"}
                              {g.stages.length > 0 &&
                                ` · 阶梯${g.stages.length}段→${Math.max(
                                  ...g.stages.map((s) => s.users)
                                )}并发`}
                              {g.api_weights.some((w) => w !== 1) && " · 加权"}
                            </div>
                          </div>
                          <div className="flex items-center gap-2">
                            <Button
                              size="sm"
                              variant="ghost"
                              title="编辑线程组"
                              onClick={() => openEditGroup(g)}
                            >
                              <Pencil className="h-3.5 w-3.5" />
                            </Button>
                            {running?.groupId === g.id ? (
                              <Button size="sm" variant="ghost" onClick={handleStop}>
                                <Square className="h-3.5 w-3.5" /> 停止压测
                              </Button>
                            ) : (
                              <Button size="sm" onClick={() => handleRun(g)} disabled={running !== null}>
                                <Play className="h-3.5 w-3.5" /> 开始压测
                              </Button>
                            )}
                            <Button
                              size="sm"
                              variant="ghost"
                              onClick={() =>
                                setConfirmDelete({
                                  kind: "group",
                                  id: g.id,
                                  label: `线程组「${g.name}」及其全部压测结果`,
                                })
                              }
                            >
                              <Trash2 className="h-3.5 w-3.5 text-destructive" />
                            </Button>
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </>
              )}
            </Card>

            {/* 历史对比 —— 勾两条出对比面板 */}
            {compareResults.length >= 2 && cA && cB && (
              <Card className="p-5" data-perf-compare>
                <div className="mb-4 flex items-center justify-between">
                  <h4 className="flex items-center gap-2 text-body font-medium text-foreground">
                    <Columns2 className="h-4 w-4" /> 结果对比
                    <span className="text-caption font-normal text-muted-foreground">
                      基准 #{cA.id} vs {compareResults.length - 1} 条对照
                    </span>
                  </h4>
                  <Button size="sm" variant="ghost" onClick={() => setCompareIds([])}>
                    <X className="h-3.5 w-3.5" /> 退出对比
                  </Button>
                </div>
                <div className="mb-6 overflow-x-auto">
                  <table className="w-full text-small tnum">
                    <thead>
                      <tr className="border-b border-border text-left text-caption text-muted-foreground">
                        <th className="py-2 pr-4 font-medium">指标</th>
                        <th className="py-2 pr-4 font-medium">
                          基准 #{cA.id}（{formatDateTime(cA.created_at)}）
                        </th>
                        {compareResults.slice(1).map((c) => (
                          <th key={c.id} className="py-2 pr-4 font-medium">
                            对照 #{c.id}（{formatDateTime(c.created_at)}）
                          </th>
                        ))}
                        <th className="py-2 font-medium">变化（对照 vs 基准）</th>
                      </tr>
                    </thead>
                    <tbody>
                      {COMPARE_METRICS.map((row) => {
                        const av = row.get(cA.metrics);
                        return (
                          <tr key={row.label} className="border-b border-border/60">
                            <td className="py-2 pr-4 font-mono text-muted-foreground">{row.label}</td>
                            <td className="py-2 pr-4 text-foreground">
                              {fmt(av, D)}
                              {row.unit && <span className="ml-1 text-caption text-muted-foreground">{row.unit}</span>}
                            </td>
                            {compareResults.slice(1).map((c) => {
                              const bv = row.get(c.metrics);
                              const d = deltaPct(av, bv);
                              // 变好变坏由指标方向定：错误率/响应降了是好事，TPS 涨了是好事
                              const good = d == null ? null : row.good === "up" ? d >= 0 : d <= 0;
                              return (
                                <td key={c.id} className="py-2 pr-4 text-foreground">
                                  {fmt(bv, D)}
                                  {row.unit && <span className="ml-1 text-caption text-muted-foreground">{row.unit}</span>}
                                  <span className={"ml-2 text-caption " + (good == null ? "text-muted-foreground" : good ? "text-success" : "text-destructive")}>
                                    {d == null ? "" : `${d >= 0 ? "+" : ""}${d.toFixed(1)}%`}
                                  </span>
                                </td>
                              );
                            })}
                          </tr>
                        );
                      })}
                      <tr>
                        <td className="py-2 pr-4 font-mono text-muted-foreground">引擎</td>
                        <td className="py-2 pr-4 text-muted-foreground">{cA.metrics.engine ?? "—"}</td>
                        {compareResults.slice(1).map((c) => (
                          <td key={c.id} className="py-2 pr-4 text-muted-foreground">{c.metrics.engine ?? "—"}</td>
                        ))}
                      </tr>
                    </tbody>
                  </table>
                </div>
                <div className="grid gap-6 lg:grid-cols-2">
                  <div>
                    <p className="mb-2 text-caption text-muted-foreground">RPS 对比（逐秒）</p>
                    <PerfTimelineChart
                      data={toCompareRows([cA.metrics, ...compareResults.slice(1).map((c) => c.metrics)])}
                      xKey="sec"
                      height={180}
                      series={compareSeries(cA, compareResults.slice(1), "RPS")}
                    />
                  </div>
                  <div>
                    <p className="mb-2 text-caption text-muted-foreground">平均响应对比（逐秒）</p>
                    <PerfTimelineChart
                      data={toCompareRows([cA.metrics, ...compareResults.slice(1).map((c) => c.metrics)])}
                      xKey="sec"
                      height={180}
                      series={compareSeries(cA, compareResults.slice(1), "响应ms")}
                    />
                  </div>
                </div>
              </Card>
            )}

            {/* 历史结果 */}
            {results && results.length > 0 && (
              <Card className="p-5">
                <h4 className="mb-3 flex items-center justify-between text-body font-medium text-foreground">
                  压测历史
                  <span className="text-caption font-normal text-muted-foreground">
                    勾选两条结果可在上方对比
                  </span>
                </h4>
                <div className="space-y-2">
                  {results.slice(0, 8).map((r) => {
                    const group = groups?.find((g) => g.id === r.group_id);
                    const comparable = r.status === "done" || r.status === "stopped";
                    return (
                      <div
                        key={r.id}
                        className="flex flex-wrap items-center gap-x-4 gap-y-1 rounded-md bg-muted/40 px-3 py-2 text-small tnum"
                      >
                        <input
                          type="checkbox"
                          className="accent-foreground"
                          disabled={!comparable || (!compareIds.includes(r.id) && compareIds.length >= 2)}
                          checked={compareIds.includes(r.id)}
                          onChange={() => toggleCompare(r.id)}
                          title={comparable ? "加入对比" : "该结果不可对比"}
                        />
                        <span className="text-muted-foreground">
                          {formatDateTime(r.created_at)}
                        </span>
                        {group && <span className="text-muted-foreground">{group.name}</span>}
                        {r.status === "running" && (
                          <span className="flex items-center gap-1 text-warning">
                            <Loader2 className="h-3 w-3 animate-spin" /> 压测中
                          </span>
                        )}
                        {r.status === "stopped" && <span className="text-warning">部分数据</span>}
                        {r.status === "failed" && <span className="text-destructive">失败</span>}
                        <span className="text-foreground">TPS {fmt(r.tps, D)}</span>
                        <span className="text-foreground">平均 {fmt(r.avg_rt_ms, D)}ms</span>
                        <span className={r.error_rate > 0 ? "text-destructive" : "text-success"}>
                          错误率 {fmt(r.error_rate, D)}%
                        </span>
                        <Button
                          size="sm"
                          variant="ghost"
                          title="请求历史（请求头/参数/响应体/断言明细）"
                          data-perf-requests
                          onClick={() => setReqHistory(r)}
                        >
                          <ListTree className="h-3.5 w-3.5" />
                        </Button>
                        <Button
                          size="sm"
                          variant="ghost"
                          title="删除"
                          onClick={() =>
                            setConfirmDelete({
                              kind: "result",
                              id: r.id,
                              label: `结果 #${r.id}（${formatDateTime(r.created_at)}）`,
                            })
                          }
                        >
                          <Trash2 className="h-3.5 w-3.5 text-destructive" />
                        </Button>
                        <Button
                          size="sm"
                          variant="ghost"
                          title="导出原始数据（metrics + CSV）"
                          onClick={() => {
                            downloadPerfData(r.id).catch((e) =>
                              alert("导出失败：" + apiErrorMessage(e))
                            );
                          }}
                        >
                          <Download className="h-3.5 w-3.5" />
                        </Button>
                        <Button
                          size="sm"
                          variant="ghost"
                          className="ml-auto"
                          data-perf-report
                          onClick={() => handleReport(r.id)}
                          disabled={reporting !== null}
                        >
                          {reporting === r.id ? (
                            <Loader2 className="h-3.5 w-3.5 animate-spin" />
                          ) : (
                            <BarChart3 className="h-3.5 w-3.5" />
                          )}
                          查看报告
                        </Button>
                      </div>
                    );
                  })}
                </div>
              </Card>
            )}
          </div>
        </div>
      )}

      {/* 删除确认弹框：三按钮（删除报告 / 彻底删除 / 取消） */}
      <Modal
        open={confirmDelete !== null}
        onClose={() => setConfirmDelete(null)}
        title={confirmDelete?.kind === "group" ? "删除线程组" : "删除压测结果"}
        footer={
          <>
            <Button variant="default" onClick={() => setConfirmDelete(null)}>
              取消
            </Button>
            <Button
              variant="ghost"
              onClick={() => {
                if (confirmDelete) {
                  runDelete(confirmDelete.kind, confirmDelete.id, "report");
                }
              }}
            >
              删除报告
            </Button>
            <Button
              onClick={() => {
                if (confirmDelete) {
                  runDelete(confirmDelete.kind, confirmDelete.id, "all");
                }
              }}
            >
              彻底删除
            </Button>
          </>
        }
      >
        <div className="space-y-2 text-body text-foreground">
          <p>
            确认删除 <span className="font-semibold">{confirmDelete?.label}</span> 吗？
          </p>
          <ul className="list-inside list-disc space-y-1 text-small text-muted-foreground">
            <li>
              <b>删除报告</b>：只删已生成的 HTML 报告文件（可随时重新生成），数据保留。
            </li>
            <li>
              <b>彻底删除</b>：
              {confirmDelete?.kind === "group"
                ? "线程组 + 它的全部压测结果 + 报告文件一起真删，不可恢复。"
                : "结果数据行 + 请求历史 + 报告文件一起真删，不可恢复。"}
            </li>
          </ul>
        </div>
      </Modal>

      {/* 请求历史面板（并入报告流：点历史行的"请求历史"按钮 → 在此展开明细） */}
      {reqHistory && (
        <Card className="p-5" data-perf-requests>
          <div className="mb-4 flex items-center justify-between">
            <h4 className="flex items-center gap-2 text-body font-medium text-foreground">
              <ListTree className="h-4 w-4" /> 请求历史 · 结果 #{reqHistory.id}
              {/* 采样口径必须连真实计数一起报：样本池是**失败优先**的（池满时失败顶替成功），
                  只写"失败优先"会让人把"52/100 条失败"读成失败率 52%，而真实是 1705 次里错 52 次 = 3.05%。 */}
              <span className="text-caption font-normal text-muted-foreground">
                （{reqHistory.metrics?.request_samples?.length ?? 0} 条样本，失败优先采样，不代表真实比例
                {typeof reqHistory.metrics?.total === "number"
                  ? ` · 全程 ${reqHistory.metrics.total} 次请求 / 失败 ${reqHistory.metrics.errors ?? 0} 次 / ${reqHistory.metrics.error_rate ?? 0}%`
                  : ""}
                ）
              </span>
            </h4>
            <Button size="sm" variant="ghost" onClick={() => setReqHistory(null)}>
              <X className="h-3.5 w-3.5" /> 收起
            </Button>
          </div>
          {(reqHistory.metrics?.request_samples?.length ?? 0) === 0 ? (
            <p className="py-8 text-center text-small text-muted-foreground">
              该结果没有请求样本。
            </p>
          ) : (
            <div className="max-h-[70vh] space-y-2 overflow-y-auto pr-1">
              {[...(reqHistory.metrics?.request_samples ?? [])]
                .sort((a, b) => Number(a.ok) - Number(b.ok) || (b.rt_ms ?? 0) - (a.rt_ms ?? 0))
                .map((s, i) => (
                <div
                  key={i}
                  className={
                    "rounded-lg border px-3 py-2 " +
                    (s.ok ? "border-border" : "border-destructive/40 bg-destructive/5")
                  }
                >
                  <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-small">
                    <span className={s.ok ? "text-success font-semibold" : "text-destructive font-semibold"}>
                      {s.ok ? "✔ 成功" : "✘ 失败"}
                    </span>
                    <span className="font-mono font-semibold text-foreground">{s.name}</span>
                    <span className="tnum text-muted-foreground">
                      {s.status_code ?? "—"} · {s.rt_ms ?? 0}ms
                    </span>
                  </div>
                  {s.err && (
                    <p className="mt-1 text-small text-destructive">{s.err}</p>
                  )}
                  <div className="mt-1.5 space-y-1.5 text-caption text-muted-foreground">
                    <div>
                      <span className="font-medium text-foreground">请求头：</span>
                      <pre className="mt-0.5 max-h-32 overflow-y-auto whitespace-pre-wrap break-all rounded bg-muted/50 p-1.5 font-mono text-[11px]">
                        {JSON.stringify(s.req_headers ?? {}, null, 2)}
                      </pre>
                    </div>
                    <div>
                      <span className="font-medium text-foreground">参数：</span>
                      <pre className="mt-0.5 max-h-24 overflow-y-auto whitespace-pre-wrap break-all rounded bg-muted/50 p-1.5 font-mono text-[11px]">
                        {JSON.stringify(s.req_params ?? {}, null, 2)}
                      </pre>
                    </div>
                    <div>
                      <span className="font-medium text-foreground">请求体：</span>
                      <pre className="mt-0.5 max-h-40 overflow-y-auto whitespace-pre-wrap break-all rounded bg-muted/50 p-1.5 font-mono text-[11px]">
                        {s.req_body || "—"}
                      </pre>
                    </div>
                    <div>
                      <span className="font-medium text-foreground">响应体：</span>
                      <pre className="mt-0.5 max-h-60 overflow-y-auto whitespace-pre-wrap break-all rounded bg-muted/50 p-1.5 font-mono text-[11px]">
                        {s.resp_body || "—"}
                      </pre>
                    </div>
                  </div>
                  {(s.assertions?.length ?? 0) > 0 && (
                    <div className="mt-1.5 overflow-x-auto">
                      <table className="w-full text-caption tnum">
                        <thead>
                          <tr className="border-b border-border text-left text-muted-foreground">
                            <th className="py-1 pr-3 font-medium">断言类型</th>
                            <th className="py-1 pr-3 font-medium">期望</th>
                            <th className="py-1 pr-3 font-medium">实际</th>
                            <th className="py-1 font-medium">结果</th>
                          </tr>
                        </thead>
                        <tbody>
                          {s.assertions!.map((a: { type: string; expected: unknown; actual: unknown; status: string }, j: number) => (
                            <tr key={j} className="border-b border-border/50">
                              <td className="py-1 pr-3 font-mono">{a.type}</td>
                              <td className="max-w-40 break-all py-1 pr-3 font-mono text-[11px]">{String(a.expected)}</td>
                              <td className="max-w-40 break-all py-1 pr-3 font-mono text-[11px]">{String(a.actual)}</td>
                              <td className={a.status === "passed" ? "py-1 text-success" : "py-1 text-destructive"}>
                                {a.status === "passed" ? "通过" : "失败"}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </Card>
      )}
      {/* 新建计划 */}
      <Modal
        open={planOpen}
        onClose={() => setPlanOpen(false)}
        title="新建性能测试计划"
        footer={
          <>
            <Button variant="default" onClick={() => setPlanOpen(false)}>
              取消
            </Button>
            <Button onClick={handleCreatePlan}>保存</Button>
          </>
        }
      >
        <div className="space-y-4">
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">计划名称</label>
            <Input
              className="w-full"
              value={planForm.name}
              onChange={(e) => setPlanForm({ ...planForm, name: e.target.value })}
              placeholder="如：登录接口压测"
            />
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">描述</label>
            <Textarea
              className="w-full"
              rows={2}
              value={planForm.description}
              onChange={(e) => setPlanForm({ ...planForm, description: e.target.value })}
            />
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">
              CPU 采集方式（可选；压测结束后取一次）
            </label>
            <Segmented
              value={planForm.collector}
              onChange={(v) => setPlanForm({ ...planForm, collector: v })}
              options={[
                { value: "ssh", label: "SSH 直连" },
                { value: "url", label: "HTTP 端点" },
              ]}
            />
            {planForm.collector === "ssh" ? (
              <div className="mt-2 grid grid-cols-2 gap-3">
                <div>
                  <span className="mb-1 block text-caption text-muted-foreground">主机</span>
                  <Input
                    className="w-full font-mono"
                    value={planForm.ssh_host}
                    onChange={(e) => setPlanForm({ ...planForm, ssh_host: e.target.value })}
                    placeholder="被测服务器 IP"
                  />
                </div>
                <div>
                  <span className="mb-1 block text-caption text-muted-foreground">端口</span>
                  <Input
                    type="number"
                    className="w-full"
                    value={planForm.ssh_port}
                    onChange={(e) => setPlanForm({ ...planForm, ssh_port: e.target.value })}
                  />
                </div>
                <div>
                  <span className="mb-1 block text-caption text-muted-foreground">账号</span>
                  <Input
                    className="w-full"
                    value={planForm.ssh_username}
                    onChange={(e) => setPlanForm({ ...planForm, ssh_username: e.target.value })}
                  />
                </div>
                <div>
                  <span className="mb-1 block text-caption text-muted-foreground">密码（加密存储）</span>
                  <Input
                    type="password"
                    className="w-full"
                    value={planForm.ssh_password}
                    onChange={(e) => setPlanForm({ ...planForm, ssh_password: e.target.value })}
                  />
                </div>
                <div className="col-span-2">
                  <span className="mb-1 block text-caption text-muted-foreground">
                    私钥文件路径（可选，与密码二选一；后端服务器上的本地路径）
                  </span>
                  <Input
                    className="w-full font-mono"
                    value={planForm.ssh_key_path}
                    onChange={(e) => setPlanForm({ ...planForm, ssh_key_path: e.target.value })}
                    placeholder="如 /app/backend/.sectors/id_rsa 或 C:\keys\id_rsa"
                  />
                </div>
                <p className="col-span-2 text-caption text-muted-foreground">
                  通过 SSH 在被测端跑 /proc/stat 采样算 CPU；压测期间每 2s 采一个点画 CPU 曲线；
                  密码 Fernet 加密落库、永不回传；都配时密钥优先。
                </p>
              </div>
            ) : (
              <div className="mt-2">
                <Input
                  className="w-full font-mono"
                  value={planForm.metrics_url}
                  onChange={(e) => setPlanForm({ ...planForm, metrics_url: e.target.value })}
                  placeholder={'http://被测端:port/metrics 返回 {"cpu": 0~100}'}
                />
                <p className="mt-1 text-caption text-muted-foreground">
                  要求被测端先架好指标端点；拿不到时 CPU 如实标注未采集。
                </p>
              </div>
            )}
          </div>
        </div>
      </Modal>

      {/* 新增线程组 */}
      <Modal
        open={groupOpen}
        onClose={() => {
          setGroupOpen(false);
          setEditingGroupId(null);
        }}
        title={editingGroupId != null ? "编辑线程组" : "新增线程组"}
        width="max-w-2xl"
        footer={
          <>
            <Button
              variant="default"
              onClick={() => {
                setGroupOpen(false);
                setEditingGroupId(null);
              }}
            >
              取消
            </Button>
            <Button onClick={handleSaveGroup}>保存</Button>
          </>
        }
      >
        <div className="space-y-4">
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">线程组名称</label>
            <Input
              className="w-full"
              value={groupForm.name}
              onChange={(e) => setGroupForm({ ...groupForm, name: e.target.value })}
              placeholder="如：基准压测"
            />
          </div>
          <div className="space-y-4">
            <div>
              <label className="mb-1.5 block text-small text-muted-foreground">加压模式</label>
              <Segmented
                value={groupForm.mode}
                onChange={(v) => setGroupForm({ ...groupForm, mode: v })}
                options={[
                  { value: "simple", label: "简单模式" },
                  { value: "stepping", label: "阶梯模式（JMeter 风格）" },
                ]}
              />
            </div>

            {groupForm.mode === "simple" ? (
              <>
                <Slider
                  label={maxUsers ? `并发数（≤${maxUsers}）` : "并发数（无限制）"}
                  min={1}
                  max={maxUsers || 10000}
                  step={1}
                  value={groupForm.users}
                  onChange={(users) =>
                    setGroupForm({
                      ...groupForm,
                      users,
                      spawn_rate: Math.max(1, Math.min(groupForm.spawn_rate, users)),
                    })
                  }
                  suffix=" 并发"
                />
                <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                  <div>
                    <label className="mb-1.5 block text-small text-muted-foreground">每秒启动</label>
                    <Input
                      type="number"
                      min={1}
                      max={groupForm.users}
                      className="w-full"
                      value={groupForm.spawn_rate}
                      onChange={(e) =>
                        setGroupForm({
                          ...groupForm,
                          spawn_rate: Math.max(1, Math.min(Number(e.target.value) || 1, groupForm.users)),
                        })
                      }
                    />
                  </div>
                  <Slider
                    label={maxDuration ? `持续时间（≤${maxDuration}s）` : "持续时间（无限制）"}
                    min={5}
                    max={maxDuration || 3600}
                    step={5}
                    value={groupForm.duration_sec}
                    onChange={(duration_sec) => setGroupForm({ ...groupForm, duration_sec })}
                    suffix="s"
                  />
                </div>
              </>
            ) : (
              <>
                <div className="rounded-lg border border-border p-3">
                  <label className="mb-2 block text-small font-medium text-foreground">
                    阶梯预设（JMeter Stepping Thread Group 心智，一键生成阶段表）
                  </label>
                  <div className="grid grid-cols-3 gap-2 sm:grid-cols-6">
                    {([
                      ["start", "初始并发"],
                      ["step", "每阶增加"],
                      ["ramp", "爬坡秒"],
                      ["hold", "阶持住秒"],
                      ["steps", "阶数"],
                      ["tailHold", "结尾保持"],
                    ] as const).map(([key, label]) => (
                      <div key={key}>
                        <span className="mb-1 block text-caption text-muted-foreground">{label}</span>
                        <Input
                          type="number"
                          min={0}
                          className="w-full"
                          value={groupForm.preset[key]}
                          onChange={(e) =>
                            setGroupForm({
                              ...groupForm,
                              preset: { ...groupForm.preset, [key]: e.target.value },
                            })
                          }
                        />
                      </div>
                    ))}
                  </div>
                  <Button
                    size="sm"
                    variant="default"
                    className="mt-2"
                    onClick={() => {
                      const start = Math.max(0, Number(groupForm.preset.start) || 0);
                      const step = Math.max(0, Number(groupForm.preset.step) || 0);
                      const ramp = Math.max(0, Number(groupForm.preset.ramp) || 0);
                      const hold = Math.max(0, Number(groupForm.preset.hold) || 0);
                      const steps = Math.max(1, Number(groupForm.preset.steps) || 1);
                      const tail = Math.max(0, Number(groupForm.preset.tailHold) || 0);
                      const rows: { users: string; ramp_sec: string; hold_sec: string }[] = [];
                      for (let i = 0; i < steps; i++) {
                        rows.push({
                          users: String(start + step * i),
                          ramp_sec: String(i === 0 ? 0 : ramp),
                          hold_sec: String(i === steps - 1 ? hold + tail : hold),
                        });
                      }
                      setGroupForm({ ...groupForm, stages: rows });
                    }}
                  >
                    生成阶段表
                  </Button>
                </div>

                <div>
                  <div className="mb-1.5 flex items-center justify-between">
                    <label className="text-small text-muted-foreground">
                      阶段表（累计并发：阶段 i 从上一阶段的值爬到目标值，再持住）
                    </label>
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={() =>
                        setGroupForm({
                          ...groupForm,
                          stages: [...groupForm.stages, { users: "10", ramp_sec: "0", hold_sec: "30" }],
                        })
                      }
                    >
                      <Plus className="h-3.5 w-3.5" /> 加一段
                    </Button>
                  </div>
                  <div className="space-y-1.5">
                    {groupForm.stages.length === 0 && (
                      <p className="text-caption text-muted-foreground">
                        还没有阶段：用上方预设生成，或手动「加一段」。
                      </p>
                    )}
                    {groupForm.stages.map((s, i) => (
                      <div key={i} className="flex items-center gap-2">
                        <span className="w-8 shrink-0 text-caption text-muted-foreground tnum">{i + 1}.</span>
                        <Input
                          type="number"
                          min={0}
                          className="w-24"
                          value={s.users}
                          onChange={(e) => {
                            const stages = [...groupForm.stages];
                            stages[i] = { ...stages[i], users: e.target.value };
                            setGroupForm({ ...groupForm, stages });
                          }}
                          title="目标并发（累计）"
                        />
                        <Input
                          type="number"
                          min={0}
                          className="w-24"
                          value={s.ramp_sec}
                          onChange={(e) => {
                            const stages = [...groupForm.stages];
                            stages[i] = { ...stages[i], ramp_sec: e.target.value };
                            setGroupForm({ ...groupForm, stages });
                          }}
                          title="爬坡秒数"
                        />
                        <span className="text-caption text-muted-foreground">s 爬坡</span>
                        <Input
                          type="number"
                          min={0}
                          className="w-24"
                          value={s.hold_sec}
                          onChange={(e) => {
                            const stages = [...groupForm.stages];
                            stages[i] = { ...stages[i], hold_sec: e.target.value };
                            setGroupForm({ ...groupForm, stages });
                          }}
                          title="持住秒数"
                        />
                        <span className="text-caption text-muted-foreground">s 持住</span>
                        <button
                          className="ml-auto text-muted-foreground hover:text-destructive"
                          onClick={() =>
                            setGroupForm({
                              ...groupForm,
                              stages: groupForm.stages.filter((_, j) => j !== i),
                            })
                          }
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                        </button>
                      </div>
                    ))}
                  </div>
                  {groupForm.stages.length > 0 && (
                    <p className="mt-2 text-caption text-muted-foreground tnum">
                      总时长 ≈{" "}
                      {groupForm.stages.reduce(
                        (acc, s) => acc + (Number(s.ramp_sec) || 0) + (Number(s.hold_sec) || 0),
                        0
                      )}
                      s · 峰值并发{" "}
                      {Math.max(0, ...groupForm.stages.map((s) => Number(s.users) || 0))}
                    </p>
                  )}
                </div>
              </>
            )}

            {groupForm.mode === "simple" && rampSec > groupForm.duration_sec && (
              <p className="text-caption text-warning">
                按每秒启动 {groupForm.spawn_rate} 算，加压到 {groupForm.users} 并发需要 {rampSec}s，
                比持续时间 {groupForm.duration_sec}s 还长——这次压不到满并发。
              </p>
            )}
          </div>
          <div>
            <label className="mb-1.5 flex items-baseline justify-between text-small text-muted-foreground">
              <span>引用接口（已选 {groupForm.api_ids.length}）</span>
              <span className="text-caption">权重 = 流量占比，默认 1（等分轮转）</span>
            </label>
            <div className="max-h-56 space-y-0.5 overflow-y-auto rounded-lg border border-border p-2">
              {!apis || apis.length === 0 ? (
                <div className="py-6 text-center text-small text-muted-foreground">该项目暂无接口</div>
              ) : (
                apis.map((a) => (
                  <div
                    key={a.id}
                    className="flex items-center gap-2.5 rounded px-2 py-1.5 transition-colors hover:bg-muted/50"
                  >
                    {/* label 包住勾选区：点文本即勾选（UI 门禁靠这个交互）；
                        权重输入放 label 外，避免"点权重输入框反而翻转勾选" */}
                    <label className="flex min-w-0 flex-1 cursor-pointer items-center gap-2.5">
                      <input
                        type="checkbox"
                        checked={groupForm.api_ids.includes(a.id)}
                        onChange={() =>
                          setGroupForm((f) => ({
                            ...f,
                            api_ids: f.api_ids.includes(a.id)
                              ? f.api_ids.filter((x) => x !== a.id)
                              : [...f.api_ids, a.id],
                          }))
                        }
                        className="accent-foreground"
                      />
                      <span className="w-12 shrink-0 font-mono text-small font-semibold text-muted-foreground">{a.method}</span>
                      <span className="flex-1 truncate text-body text-foreground">{a.name}</span>
                      <span className="hidden truncate font-mono text-caption text-muted-foreground sm:block">{a.path}</span>
                    </label>
                    {groupForm.api_ids.includes(a.id) && (
                      <input
                        type="number"
                        min={1}
                        value={groupForm.api_weights[a.id] ?? 1}
                        onChange={(e) =>
                          setGroupForm((f) => ({
                            ...f,
                            api_weights: {
                              ...f.api_weights,
                              [a.id]: Math.max(1, Number(e.target.value) || 1),
                            },
                          }))
                        }
                        title="权重（流量占比）"
                        className="w-14 shrink-0 rounded-md border border-border bg-background px-2 py-1 text-right text-small tnum"
                      />
                    )}
                  </div>
                ))
              )}
            </div>
          </div>
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <div>
              <label className="mb-1.5 block text-small text-muted-foreground">
                目标 RPS（留空 = 不限速全速压）
              </label>
              <Input
                type="number"
                min={1}
                className="w-full"
                value={groupForm.rps}
                onChange={(e) => setGroupForm({ ...groupForm, rps: e.target.value })}
                placeholder="如 50（均摊到每个并发用户）"
              />
              <p className="mt-1 text-caption text-muted-foreground">
                吞吐量模式：按目标速率压，而不是尽快压。
              </p>
            </div>
            <div>
              <label className="mb-1.5 block text-small text-muted-foreground">参数化数据集（可选）</label>
              <Select
                value={groupForm.param_dataset_id ?? ""}
                onChange={(e) =>
                  setGroupForm({
                    ...groupForm,
                    param_dataset_id: e.target.value ? Number(e.target.value) : null,
                  })
                }
              >
                <option value="">不使用</option>
                {datasets?.map((d) => (
                  <option key={d.id} value={d.id}>
                    {d.name}（{d.column_names.length} 列 · {d.source === "sql" ? "SQL 取数" : `${d.row_count} 行`}）
                  </option>
                ))}
              </Select>
              <p className="mt-1 text-caption text-muted-foreground">
                一个虚拟用户绑定一行（用户即账号），列名即 {'${变量}'}。
              </p>
            </div>
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">
              前置条件执行时机
            </label>
            <Select
              value={groupForm.pre_mode}
              onChange={(e) =>
                setGroupForm({
                  ...groupForm,
                  pre_mode: e.target.value === "per_request" ? "per_request" : "on_start",
                })
              }
            >
              <option value="on_start">每个虚拟用户一次（默认，吞吐最高）</option>
              <option value="per_request">每次请求一次（验证码等一次性凭据）</option>
            </Select>
            {groupForm.pre_mode === "per_request" ? (
              <p className="mt-1 text-caption text-warning">
                每次请求都会重跑接口的前置脚本。验证码、nonce、一次性 token 必须选它——
                否则第二个请求起就在拿已被消费的凭据打，服务端只回业务错误码而 HTTP 仍是 200。
                代价：吞吐会降一个量级，此时 TPS 天花板是压测机的前置处理能力，不是被测系统的能力。
              </p>
            ) : (
              <p className="mt-1 text-caption text-muted-foreground">
                前置只在每个虚拟用户开跑前跑一次，之后整场复用结果。适合 token 这类可复用凭据。
              </p>
            )}
          </div>
        </div>
      </Modal>
    </div>
  );
}
