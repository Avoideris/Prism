"use client";

import { useState, useEffect, useRef } from "react";
import { mutate } from "swr";
import { Download, ListTree } from "lucide-react";
import { RequestHistoryPanel } from "@/components/perf/RequestHistoryPanel";
import { ResultCompareCard } from "@/components/perf/ResultCompareCard";
import { GroupFormModal } from "@/components/perf/GroupFormModal";
import { PlanFormModal, type PlanFormValue } from "@/components/perf/PlanFormModal";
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
import { PerfTimelineChart, toLiveRows } from "./charts";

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

  async function handleCreatePlan(value: PlanFormValue) {
    if (!activeProject) {
      alert("请先选择一个项目");
      return;
    }
    await createPerfPlan({
      project_id: activeProject,
      name: value.name,
      description: value.description || undefined,
      metrics_url: value.collector === "url" ? value.metrics_url.trim() || null : null,
      ssh_host: value.collector === "ssh" ? value.ssh_host.trim() || null : null,
      ssh_port:
        value.collector === "ssh" && value.ssh_port
          ? Number(value.ssh_port) || 22
          : null,
      ssh_username: value.collector === "ssh" ? value.ssh_username || null : null,
      ssh_password: value.collector === "ssh" ? value.ssh_password || null : null,
      ssh_key_path: value.collector === "ssh" ? value.ssh_key_path.trim() || null : null,
    });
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
    setGroupErrors({});
    setGroupOpen(true);
  }

  async function handleSaveGroup() {
    // 必填校验前置：名称/接口缺失时在字段下出红字（不再静默 return——用户看不到
    // 任何反馈是这类功能最难查的形态）。新增与编辑共用这一处校验。
    const errs: { name?: string; apis?: string } = {};
    if (!groupForm.name.trim()) errs.name = "请输入线程组名称";
    if (groupForm.api_ids.length === 0) errs.apis = "请至少勾选一个接口";
    if (errs.name || errs.apis) {
      setGroupErrors(errs);
      return;
    }
    setGroupErrors({});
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
    if (!activePlan) return;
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
                      <Button
                        variant="default"
                        onClick={() => {
                          setGroupErrors({});
                          setGroupOpen(true);
                        }}
                      >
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

            {compareResults.length >= 2 && cA && (
              <ResultCompareCard
                compareResults={compareResults}
                baseline={cA}
                onExit={() => setCompareIds([])}
              />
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

      <PlanFormModal
        open={planOpen}
        onClose={() => setPlanOpen(false)}
        onCreate={handleCreatePlan}
      />

      {reqHistory && (
        <RequestHistoryPanel history={reqHistory} onClose={() => setReqHistory(null)} />
      )}

      <GroupFormModal
        open={groupOpen}
        editing={editingGroupId != null}
        form={groupForm}
        setForm={setGroupForm}
        errors={groupErrors}
        apis={apis}
        datasets={datasets}
        maxUsers={maxUsers}
        maxDuration={maxDuration}
        rampSec={rampSec}
        onClose={() => {
          setGroupOpen(false);
          setEditingGroupId(null);
        }}
        onSave={handleSaveGroup}
      />
    </div>
  );
}
