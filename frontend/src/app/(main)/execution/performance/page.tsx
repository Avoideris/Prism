"use client";

import { useState, useEffect } from "react";
import { mutate } from "swr";
import { Plus, Trash2, Play, Gauge, Loader2, Activity, BarChart3 } from "lucide-react";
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
} from "@/components/ui";
import {
  useProjects,
  usePerfPlans,
  usePerfGroups,
  usePerfResults,
  useApis,
  useEnvironments,
  useDefaultEnv,
  createPerfPlan,
  deletePerfPlan,
  updatePerfPlanMetricsUrl,
  createPerfGroup,
  deletePerfGroup,
  runPerf,
  generatePerfReport,
  type PerfPlanItem,
  type PerfMetrics,
} from "@/lib/hooks";
import { formatDateTime } from "@/lib/utils";
import { apiErrorMessage } from "@/lib/api";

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

  const [planOpen, setPlanOpen] = useState(false);
  const [groupOpen, setGroupOpen] = useState(false);
  const [running, setRunning] = useState<number | null>(null);
  const [reporting, setReporting] = useState<number | null>(null);
  // 默认选第一个环境：默认「不指定环境」时没有 base_url，接口的相对路径拼不出完整地址。
  const [envId, setEnvId] = useDefaultEnv(activeProject, envs);
  const [liveMetrics, setLiveMetrics] = useState<PerfMetrics | null>(null);

  const [planForm, setPlanForm] = useState({ name: "", description: "", metrics_url: "" });
  const [metricsDraft, setMetricsDraft] = useState("");
  const [metricsSaving, setMetricsSaving] = useState(false);
  const [groupForm, setGroupForm] = useState({
    name: "",
    users: 10,
    spawn_rate: 1,
    duration_sec: 30,
    api_ids: [] as number[],
  });

  useEffect(() => {
    if (!plans) return;
    if (!plans.find((p) => p.id === activePlanId)) {
      setActivePlanId(plans[0]?.id ?? null);
    }
  }, [plans, activePlanId]);

  // 切换计划时把采集端点草稿重置为该计划的当前值
  useEffect(() => {
    setMetricsDraft(plans?.find((p) => p.id === activePlanId)?.metrics_url ?? "");
  }, [activePlanId, plans]);

  async function handleCreatePlan() {
    if (!activeProject || !planForm.name.trim()) return;
    await createPerfPlan({
      project_id: activeProject,
      name: planForm.name,
      description: planForm.description || undefined,
      metrics_url: planForm.metrics_url.trim() || null,
    });
    setPlanOpen(false);
    setPlanForm({ name: "", description: "", metrics_url: "" });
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

  async function handleCreateGroup() {
    if (!activePlan || !groupForm.name.trim() || groupForm.api_ids.length === 0) return;
    await createPerfGroup(activePlan.id, groupForm);
    setGroupOpen(false);
    setGroupForm({ name: "", users: 10, spawn_rate: 1, duration_sec: 30, api_ids: [] });
  }

  async function handleRun(group: { id: number; duration_sec: number }) {
    setRunning(group.id);
    setLiveMetrics(null);
    try {
      // 把本次时长传下去：压测是阻塞请求，超时要按时长放宽（见 hooks.runPerf）
      const res = await runPerf(group.id, envId ?? undefined, group.duration_sec);
      setLiveMetrics(res.metrics);
    } catch (e) {
      // 万一还是超时了：后端很可能已经跑完并存了结果，刷一下历史，别让人以为白压了
      if (activePlan) await mutate(`/perf/plans/${activePlan.id}/results`);
      alert("压测失败：" + apiErrorMessage(e) + "\n（若是超时，结果可能已存入下方「压测历史」）");
    } finally {
      setRunning(null);
    }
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

      {/* 实时指标 —— Minimal：数字即视觉，发丝分隔，无卡片背景 */}
      {liveMetrics && (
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
                            </div>
                          </div>
                          <div className="flex items-center gap-2">
                            <Button size="sm" onClick={() => handleRun(g)} disabled={running !== null}>
                              {running === g.id ? (
                                <>
                                  <Loader2 className="h-3.5 w-3.5 animate-spin" /> 压测中
                                </>
                              ) : (
                                <>
                                  <Play className="h-3.5 w-3.5" /> 开始压测
                                </>
                              )}
                            </Button>
                            <Button
                              size="sm"
                              variant="ghost"
                              onClick={() => activePlan && deletePerfGroup(activePlan.id, g.id)}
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

            {/* 历史结果 */}
            {results && results.length > 0 && (
              <Card className="p-5">
                <h4 className="mb-3 text-body font-medium text-foreground">压测历史</h4>
                <div className="space-y-2">
                  {results.slice(0, 5).map((r) => (
                    <div
                      key={r.id}
                      className="flex flex-wrap items-center gap-x-6 gap-y-1 rounded-md bg-muted/40 px-3 py-2 text-small tnum"
                    >
                      <span className="text-muted-foreground">
                        {formatDateTime(r.created_at)}
                      </span>
                      <span className="text-foreground">TPS {fmt(r.tps, D)}</span>
                      <span className="text-foreground">平均 {fmt(r.avg_rt_ms, D)}ms</span>
                      <span className={r.error_rate > 0 ? "text-destructive" : "text-success"}>
                        错误率 {fmt(r.error_rate, D)}%
                      </span>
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
                  ))}
                </div>
              </Card>
            )}
          </div>
        </div>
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
              CPU 采集端点（可选）
            </label>
            <Input
              className="w-full font-mono"
              value={planForm.metrics_url}
              onChange={(e) => setPlanForm({ ...planForm, metrics_url: e.target.value })}
              placeholder='http://被测端:port/metrics 返回 {"cpu": 0~100}'
            />
            <p className="mt-1 text-caption text-muted-foreground">
              配置后可真实采集被测端服务器 CPU；留空则 CPU 显示为未采集。
            </p>
          </div>
        </div>
      </Modal>

      {/* 新增线程组 */}
      <Modal
        open={groupOpen}
        onClose={() => setGroupOpen(false)}
        title="新增线程组"
        width="max-w-2xl"
        footer={
          <>
            <Button variant="default" onClick={() => setGroupOpen(false)}>
              取消
            </Button>
            <Button onClick={handleCreateGroup}>保存</Button>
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
            <Slider
              label="并发数（≤100）"
              min={1}
              max={100}
              step={1}
              value={groupForm.users}
              onChange={(users) => setGroupForm({ ...groupForm, users })}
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
                      // 后端也会 clamp 到 1..users，这里同口径，避免界面上填了 0/999 却按别的值跑
                      spawn_rate: Math.max(1, Math.min(Number(e.target.value) || 1, groupForm.users)),
                    })
                  }
                />
              </div>
              <Slider
                label="持续时间（≤30s，本地安全上限）"
                min={5}
                max={30}
                step={5}
                value={groupForm.duration_sec}
                onChange={(duration_sec) => setGroupForm({ ...groupForm, duration_sec })}
                suffix="s"
              />
            </div>
            {rampSec > groupForm.duration_sec && (
              <p className="text-caption text-warning">
                按每秒启动 {groupForm.spawn_rate} 算，加压到 {groupForm.users} 并发需要 {rampSec}s，
                比持续时间 {groupForm.duration_sec}s 还长——这次压不到满并发。
              </p>
            )}
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">
              引用接口（已选 {groupForm.api_ids.length}）
            </label>
            <div className="max-h-48 space-y-0.5 overflow-y-auto rounded-lg border border-border p-2">
              {!apis || apis.length === 0 ? (
                <div className="py-6 text-center text-small text-muted-foreground">该项目暂无接口</div>
              ) : (
                apis.map((a) => (
                  <label
                    key={a.id}
                    className="flex cursor-pointer items-center gap-2.5 rounded px-2 py-1.5 transition-colors hover:bg-muted/50"
                  >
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
                    <span className="font-mono text-small font-semibold text-muted-foreground">{a.method}</span>
                    <span className="flex-1 text-body text-foreground">{a.name}</span>
                    <span className="font-mono text-caption text-muted-foreground">{a.path}</span>
                  </label>
                ))
              )}
            </div>
          </div>
        </div>
      </Modal>
    </div>
  );
}
