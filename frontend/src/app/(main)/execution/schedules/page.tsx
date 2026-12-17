"use client";

import { useBulkSelection, BulkToolbar } from "@/components/ui/BulkActions";

import { useMemo, useState } from "react";
import Link from "next/link";
import { AlarmClock, Pencil, Play, Plus, ScrollText, Trash2 } from "lucide-react";
import {
  Button,
  Card,
  Column,
  EmptyState,
  Field,
  Input,
  Modal,
  PageHeader,
  Select,
  Switch,
  Table,
} from "@/components/ui";
import { apiErrorMessage } from "@/lib/api";
import { formatDateTime } from "@/lib/utils";
import {
  ScheduleTaskItem,
  createSchedule,
  deleteSchedule,
  runScheduleNow,
  updateSchedule,
  useCases,
  useEnvironments,
  usePerfGroups,
  usePerfPlans,
  useProjects,
  useSchedules,
  useSuites,
} from "@/lib/hooks";
import { NoProjectGuide } from "@/components/project/NoProjectGuide";

/** 浏览器多选项。顺序即执行顺序，`none` 就是「不启动本地浏览器」（Playwright 自带无头内核）。 */
const BROWSER_OPTIONS = [
  { value: "edge", label: "本地 Edge" },
  { value: "chrome", label: "本地 Chrome" },
  { value: "none", label: "不启动本地浏览器" },
];

const BROWSER_LABELS: Record<string, string> = {
  edge: "Edge",
  chrome: "Chrome",
  none: "无头",
};

type FormState = {
  name: string;
  mode: string;
  min_minutes: number;
  max_minutes: number;
  daily_time: string;
  jitter_max_minutes: number;
  target_type: string;
  case_ids: number[];
  suite_id: number | null;
  /** 定时压测的目标线程组（target_type="perf"） */
  perf_group_id: number | null;
  env_id: number | null;
  browsers: string[];
  workers: number;
};

const EMPTY_FORM: FormState = {
  name: "",
  mode: "interval",
  min_minutes: 30,
  max_minutes: 60,
  daily_time: "02:00",
  jitter_max_minutes: 30,
  target_type: "cases",
  case_ids: [],
  suite_id: null,
  perf_group_id: null,
  env_id: null,
  browsers: ["none"],
  workers: 1,
};

/** 本地时间显示：直接走 utils 的单源实现（naive-UTC 补 Z），不再各自 new Date。 */
function localTime(iso: string | null) {
  return formatDateTime(iso);
}

/** 定时任务：勾选用例 / 套件，按随机时间自动执行，可指定本地浏览器。 */
export default function SchedulesPage() {
  const { data: projects } = useProjects();
  const [projectId, setProjectId] = useState<number | null>(null);
  const activeProject = projectId ?? projects?.[0]?.id ?? null;

  const { data: tasks, isLoading } = useSchedules(activeProject);
  const bulk = useBulkSelection<ScheduleTaskItem>(!activeProject || isLoading ? [] : tasks ?? [], `execution-schedules:${activeProject}`);
  const { data: cases } = useCases(activeProject);
  const { data: suites } = useSuites(activeProject);
  const { data: perfPlans } = usePerfPlans(activeProject);
  const perfPlanId = perfPlans?.[0]?.id ?? null;
  // 定时压测选目标要跨计划列线程组：每个计划各挂一次（hook 数量恒定，无条件调用）
  const { data: perfGroups } = usePerfGroups(perfPlanId);
  const { data: envs } = useEnvironments(activeProject);

  const [open, setOpen] = useState(false);
  // 不为 null 就是在改已有那条。只存 id 不够：弹窗标题跟按钮文案要拿名字，
  // 而且保存前表格里那条可能已被轮询刷新成另一个引用。
  const [editing, setEditing] = useState<ScheduleTaskItem | null>(null);
  const [form, setForm] = useState<FormState>(EMPTY_FORM);
  const [err, setErr] = useState("");
  const [nameErr, setNameErr] = useState("");
  const [busy, setBusy] = useState<number | null>(null);
  const [saving, setSaving] = useState(false);
  // 用例类型筛选只在前端内存做：`GET /design/cases` 只认 project_id/keyword，
  // 为一个筛选下拉去动后端接口不值当。
  const [caseKind, setCaseKind] = useState("all");

  const visibleCases = useMemo(() => {
    const all = cases ?? [];
    if (caseKind === "all") return all;
    return all.filter((c) => (c.case_type ?? "api") === caseKind);
  }, [cases, caseKind]);

  /** 行内操作统一的失败出口：写不进去必须在页面上说话，不能只留一个 rejected promise。 */
  function fail(what: string, e: unknown) {
    setErr(`${what}失败：${apiErrorMessage(e)}`);
  }

  function patch(next: Partial<FormState>) {
    setForm((prev) => ({ ...prev, ...next }));
  }

  function toggleBrowser(value: string) {
    setForm((prev) => ({
      ...prev,
      browsers: prev.browsers.includes(value)
        ? prev.browsers.filter((b) => b !== value)
        : [...prev.browsers, value],
    }));
  }

  function toggleCase(id: number) {
    setForm((prev) => ({
      ...prev,
      case_ids: prev.case_ids.includes(id)
        ? prev.case_ids.filter((x) => x !== id)
        : [...prev.case_ids, id],
    }));
  }

  /** 关弹窗：必须同时清 editing。只 setOpen(false) 的话，下次点「新建任务」
   * 还带着上次的编辑态，点保存就把旧任务改了。 */
  function closeModal() {
    setOpen(false);
    setEditing(null);
  }

  /** 新建：同样必须清 editing，否则上一次的编辑会漏过来。 */
  function openCreate() {
    setEditing(null);
    setForm(EMPTY_FORM);
    setErr("");
    setNameErr("");
    setOpen(true);
  }

  /** 编辑：把已有那条回填进同一个表单。
   *
   * 后端不下发的字段（比如 daily 任务没有 min/max）要回默认值，不能留 undefined：
   * 受控输入拿到 undefined 会变成非受控，用户改了也没反应。
   */
  function openEdit(row: ScheduleTaskItem) {
    setEditing(row);
    setForm({
      name: row.name,
      mode: row.mode,
      min_minutes: row.min_minutes ?? EMPTY_FORM.min_minutes,
      max_minutes: row.max_minutes ?? EMPTY_FORM.max_minutes,
      daily_time: row.daily_time ?? EMPTY_FORM.daily_time,
      jitter_max_minutes: row.jitter_max_minutes ?? EMPTY_FORM.jitter_max_minutes,
      target_type: row.target_type,
      // 数组必须拷一份：直接拿引用的话，勾选时 toggleCase 会改到 SWR 缓存里
      // 那个对象，取消也撤不回去。
      case_ids: [...(row.case_ids ?? [])],
      suite_id: row.suite_id ?? null,
      perf_group_id: row.perf_group_id ?? null,
      env_id: row.env_id ?? null,
      browsers: [...(row.browsers ?? EMPTY_FORM.browsers)],
      workers: row.workers ?? EMPTY_FORM.workers,
    });
    setErr("");
    setNameErr("");
    setOpen(true);
  }

  async function submit() {
    if (!activeProject) return;
    if (!form.name.trim()) {
      setNameErr("请输入任务名称");
      return;
    }
    setErr("");
    setSaving(true);
    try {
      if (editing) {
        await updateSchedule(activeProject, editing.id, form);
      } else {
        await createSchedule({ project_id: activeProject, ...form });
      }
      setOpen(false);
      setEditing(null);
      setForm(EMPTY_FORM);
    } catch (e) {
      fail(editing ? "保存" : "创建", e);
    } finally {
      setSaving(false);
    }
  }

  const columns: Column<ScheduleTaskItem>[] = [
    {
      key: "name",
      title: "任务",
      render: (r) => (
        <div className="min-w-0">
          <p className="truncate font-medium text-foreground">{r.name}</p>
          <p className="text-caption text-muted-foreground">
            {r.target_type === "suite"
              ? `套件 #${r.suite_id ?? "—"}`
              : r.target_type === "perf"
                ? `压测线程组 #${r.perf_group_id ?? "—"}`
                : `${r.case_ids.length} 个用例`}
            {r.workers > 1 ? ` · ${r.workers} 并发` : ""}
          </p>
        </div>
      ),
    },
    {
      key: "mode",
      title: "调度",
      render: (r) =>
        r.mode === "daily" ? (
          <span className="text-body text-foreground">
            每天 {r.daily_time}
            {r.jitter_max_minutes > 0 ? ` ±${r.jitter_max_minutes} 分随机` : ""}
          </span>
        ) : (
          <span className="text-body text-foreground">
            每 {r.min_minutes}~{r.max_minutes} 分钟随机
          </span>
        ),
    },
    {
      key: "browsers",
      title: "浏览器",
      render: (r) => (
        <span className="text-body text-muted-foreground">
          {r.browsers.map((b) => BROWSER_LABELS[b] ?? b).join(" · ")}
        </span>
      ),
    },
    {
      key: "next_run_at",
      title: "下次执行",
      render: (r) => (
        <span className="text-body text-muted-foreground">
          {r.enabled ? localTime(r.next_run_at) : "—"}
        </span>
      ),
    },
    {
      key: "last",
      title: "上次结果",
      render: (r) => (
        <div className="min-w-0">
          <span
            data-schedule-status
            className={
              r.last_status === "failed" || r.last_status === "error"
                ? "text-body text-destructive"
                : r.last_status === "passed"
                  ? "text-body text-success"
                  : "text-body text-muted-foreground"
            }
          >
            {r.last_status ?? "未执行"}
          </span>
          {r.last_run_at ? (
            <p className="text-caption text-muted-foreground">{localTime(r.last_run_at)}</p>
          ) : null}
          {/* 看日志入口。定时任务是无人值守的 —— 没这个入口，失败了只能看到一个
              「failed」字样，既不知道哪条用例挂的、也不知道挂在哪一步。
              直接深链到执行记录页的 ?record=<id>（那里已有完整的用例/步骤/截图/HTML 报告），
              而不是在这里再实现一份日志查看器 —— 两份局面迟早会走差。 */}
          {r.last_record_id ? (
            <Link
              href={`/execution/records?record=${r.last_record_id}`}
              data-schedule-log
              className="mt-1 inline-flex items-center gap-1 text-caption text-foreground hover:underline"
              title="打开这次执行的完整日志（每条用例、每个步骤的定位器与报错）"
            >
              <ScrollText className="h-3 w-3" />
              执行日志
            </Link>
          ) : null}
          {/* 失败原因直接摊在列表上：夜里跑挂了不该逼人去翻后端日志 */}
          {r.last_error ? (
            <p className="mt-0.5 line-clamp-2 text-caption text-destructive" title={r.last_error}>
              {r.last_error}
            </p>
          ) : null}
        </div>
      ),
    },
    {
      key: "enabled",
      title: "状态",
      render: (r) => (
        <div className="flex items-center gap-2.5">
          <Switch
            label={r.enabled ? "已启用" : "已停用"}
            checked={r.enabled}
            onChange={async (v) => {
              if (!activeProject) return;
              setErr("");
              try {
                await updateSchedule(activeProject, r.id, { enabled: v });
              } catch (e) {
                fail(v ? "启用" : "停用", e);
              }
            }}
          />
          <span data-schedule-state className="text-small text-muted-foreground">
            {r.enabled ? "已启用" : "已停用"}
          </span>
        </div>
      ),
    },
    {
      key: "actions",
      title: "操作",
      width: "w-24",
      render: (r) => (
        <div className="flex items-center gap-3">
          <button
            onClick={async () => {
              if (!activeProject) return;
              setErr("");
              setBusy(r.id);
              try {
                await runScheduleNow(activeProject, r.id);
              } catch (e) {
                fail("执行", e);
              } finally {
                setBusy(null);
              }
            }}
            disabled={busy === r.id}
            className="shrink-0 text-muted-foreground transition-colors hover:text-foreground disabled:opacity-50"
            aria-label="立即执行一次"
            title="立即执行一次（不影响排好的下次执行时间）"
          >
            {busy === r.id ? (
              <span className="text-small text-muted-foreground">执行中</span>
            ) : (
              <Play className="h-4 w-4" />
            )}
          </button>
          <button
            onClick={() => openEdit(r)}
            className="text-muted-foreground transition-colors hover:text-foreground"
            aria-label="编辑"
            title="编辑"
          >
            <Pencil className="h-4 w-4" />
          </button>
          <button
            onClick={async () => {
              if (activeProject && confirm(`删除定时任务「${r.name}」？`)) {
                setErr("");
                try {
                  await deleteSchedule(activeProject, r.id);
                } catch (e) {
                  fail("删除", e);
                }
              }
            }}
            className="text-muted-foreground transition-colors hover:text-destructive"
            aria-label="删除"
          >
            <Trash2 className="h-4 w-4" />
          </button>
        </div>
      ),
    },
  ];

  return (
    <div className="space-y-10 lg:space-y-14">
      <PageHeader
        eyebrow="02 / 执行"
        title="定时任务"
        description="勾选用例或套件，按随机时间自动执行，可指定本地 Edge / Chrome 或不启动本地浏览器"
        actions={
          <Button
            onClick={openCreate}
            disabled={!activeProject}
          >
            <Plus className="h-4 w-4" />
            新建任务
          </Button>
        }
      />

      {projects && projects.length === 0 ? (
        <NoProjectGuide feature="定时任务" />
      ) : (
      <>
      <div className="flex items-center gap-3">
        <span className="text-small text-muted-foreground">项目</span>
        <Select
          className="w-56"
          aria-label="选择项目"
          value={String(activeProject ?? "")}
          onChange={(e) => setProjectId(Number(e.target.value))}
        >
          {(projects ?? []).map((p) => (
            <option key={p.id} value={p.id}>
              {p.name}
            </option>
          ))}
        </Select>
      </div>

      <Card className="p-4">
        <div className="flex items-start gap-3">
          <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-md bg-muted text-foreground">
            <AlarmClock className="h-4 w-4" />
          </div>
          <div className="text-body text-muted-foreground">
            <p className="mb-1.5 font-medium text-foreground">执行时间是随机的</p>
            <p>
              「每隔一段」按每次跑完之后在最小~最大分钟之间重新随机；「每天定点」在设定时刻上
              叠加 0~浮动上限的随机分钟。勾多个浏览器时同一批用例会按勾选顺序各跑一遍、
              各留一条执行记录；目标里没有 UI 用例时只跑一遍。
            </p>
          </div>
        </div>
      </Card>

      {err ? (
        <div
          data-schedule-error
          className="rounded-lg border border-destructive/40 bg-destructive/10 px-3.5 py-2.5 text-body text-destructive"
        >
          {err}
        </div>
      ) : null}

      <BulkToolbar selection={bulk} actions={[
        { label: "批量启用", eligible: (row) => !row.enabled,
          confirm: (rows) => `确定启用所选 ${rows.length} 个定时任务？`,
          run: async (row) => { if (!activeProject) throw new Error("请先选择项目"); await updateSchedule(activeProject, row.id, { enabled: true }); } },
        { label: "批量停用", eligible: (row) => row.enabled,
          confirm: (rows) => `确定停用所选 ${rows.length} 个定时任务？已开始的执行不会因此中止。`,
          run: async (row) => { if (!activeProject) throw new Error("请先选择项目"); await updateSchedule(activeProject, row.id, { enabled: false }); } },
        { label: "批量删除", danger: true,
          confirm: (rows) => `确定永久删除所选 ${rows.length} 个定时任务？此操作无法撤销。`,
          run: async (row) => { if (!activeProject) throw new Error("请先选择项目"); await deleteSchedule(activeProject, row.id); } },
      ]} />

      {isLoading ? (
        <p className="text-body text-muted-foreground">加载中…</p>
      ) : (tasks ?? []).length === 0 ? (
        <EmptyState
          title={activeProject ? "还没有定时任务" : "先选择一个项目"}
          action={
            activeProject ? (
              <Button
                onClick={openCreate}
              >
                <Plus className="h-4 w-4" />
                新建任务
              </Button>
            ) : undefined
          }
        />
      ) : (
        <Table columns={columns} data={tasks ?? []} selection={bulk} />
      )}

      <Modal
        open={open}
        onClose={closeModal}
        title={editing ? `编辑定时任务「${editing.name}」` : "新建定时任务"}
        width="max-w-2xl"
        footer={
          <>
            <Button variant="ghost" onClick={closeModal}>
              取消
            </Button>
            <Button onClick={submit} disabled={saving}>
              {saving ? "保存中…" : editing ? "保存" : "创建"}
            </Button>
          </>
        }
      >
        <div className="space-y-5">
          <Field label="任务名称" required error={nameErr}>
            <Input
              value={form.name}
              error={!!nameErr}
              onChange={(e) => {
                patch({ name: e.target.value });
                if (nameErr) setNameErr("");
              }}
              placeholder="例如：每晚回归"
            />
          </Field>

          <div className="grid grid-cols-2 gap-4">
            <label className="block">
              <span className="mb-1.5 block text-small text-muted-foreground">调度方式</span>
              <Select
                className="w-full"
                value={form.mode}
                onChange={(e) => patch({ mode: e.target.value })}
              >
                <option value="interval">每隔一段随机时间</option>
                <option value="daily">每天定点（带随机浮动）</option>
              </Select>
            </label>
            <label className="block">
              <span className="mb-1.5 block text-small text-muted-foreground">执行环境</span>
              <Select
                className="w-full"
                value={String(form.env_id ?? "")}
                onChange={(e) =>
                  patch({ env_id: e.target.value ? Number(e.target.value) : null })
                }
              >
                <option value="">默认环境</option>
                {(envs ?? []).map((v) => (
                  <option key={v.id} value={v.id}>
                    {v.name}
                  </option>
                ))}
              </Select>
            </label>
          </div>

          {form.mode === "daily" ? (
            <div className="grid grid-cols-2 gap-4">
              <label className="block">
                <span className="mb-1.5 block text-small text-muted-foreground">执行时间</span>
                <Input
                  type="time"
                  value={form.daily_time}
                  onChange={(e) => patch({ daily_time: e.target.value })}
                />
              </label>
              <label className="block">
                <span className="mb-1.5 block text-small text-muted-foreground">
                  随机浮动上限（分钟）
                </span>
                <Input
                  type="number"
                  min={0}
                  value={form.jitter_max_minutes}
                  onChange={(e) => patch({ jitter_max_minutes: Number(e.target.value) })}
                />
              </label>
            </div>
          ) : (
            <div className="grid grid-cols-2 gap-4">
              <label className="block">
                <span className="mb-1.5 block text-small text-muted-foreground">
                  最小间隔（分钟）
                </span>
                <Input
                  type="number"
                  min={1}
                  value={form.min_minutes}
                  onChange={(e) => patch({ min_minutes: Number(e.target.value) })}
                />
              </label>
              <label className="block">
                <span className="mb-1.5 block text-small text-muted-foreground">
                  最大间隔（分钟）
                </span>
                <Input
                  type="number"
                  min={1}
                  value={form.max_minutes}
                  onChange={(e) => patch({ max_minutes: Number(e.target.value) })}
                />
              </label>
            </div>
          )}

          <div>
            <span className="mb-1.5 block text-small text-muted-foreground">本地浏览器</span>
            <div data-schedule-browsers className="flex flex-wrap gap-4">
              {BROWSER_OPTIONS.map((b) => (
                <label key={b.value} className="flex items-center gap-2 text-body text-foreground">
                  <input
                    type="checkbox"
                    checked={form.browsers.includes(b.value)}
                    onChange={() => toggleBrowser(b.value)}
                    className="h-4 w-4 rounded border-input accent-primary"
                  />
                  {b.label}
                </label>
              ))}
            </div>
            <p className="mt-1.5 text-caption text-muted-foreground">
              勾多个则按勾选顺序各跑一遍；一个都不勾等于不启动本地浏览器。
            </p>
          </div>

          <div className="grid grid-cols-2 gap-4">
            <label className="block">
              <span className="mb-1.5 block text-small text-muted-foreground">执行目标</span>
              <Select
                className="w-full"
                value={form.target_type}
                onChange={(e) => patch({ target_type: e.target.value })}
              >
                <option value="cases">勾选用例</option>
                <option value="suite">整个套件</option>
                <option value="perf">性能压测</option>
              </Select>
            </label>
            {form.target_type === "perf" ? (
              <label className="block">
                <span className="mb-1.5 block text-small text-muted-foreground">性能线程组</span>
                <Select
                  className="w-full"
                  value={String(form.perf_group_id ?? "")}
                  onChange={(e) =>
                    patch({ perf_group_id: e.target.value ? Number(e.target.value) : null })
                  }
                >
                  <option value="">请选择</option>
                  {(perfPlans ?? []).flatMap((pl) =>
                    (perfGroups ?? [])
                      .filter((g) => g.plan_id === pl.id)
                      .map((g) => (
                        <option key={g.id} value={g.id}>
                          {pl.name} / {g.name}（{g.users} 并发
                          {g.stages.length > 0 ? ` · 阶梯${g.stages.length}段` : ""}）
                        </option>
                      ))
                  )}
                </Select>
              </label>
            ) : form.target_type === "suite" ? (
              <label className="block">
                <span className="mb-1.5 block text-small text-muted-foreground">测试套件</span>
                <Select
                  className="w-full"
                  value={String(form.suite_id ?? "")}
                  onChange={(e) =>
                    patch({ suite_id: e.target.value ? Number(e.target.value) : null })
                  }
                >
                  <option value="">请选择</option>
                  {(suites ?? []).map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.name}
                    </option>
                  ))}
                </Select>
              </label>
            ) : (
              <label className="block">
                <span className="mb-1.5 block text-small text-muted-foreground">用例类型</span>
                <Select
                  className="w-full"
                  value={caseKind}
                  onChange={(e) => setCaseKind(e.target.value)}
                >
                  <option value="all">全部</option>
                  <option value="ui">UI 用例</option>
                  <option value="api">接口用例</option>
                </Select>
              </label>
            )}
          </div>

          {form.target_type === "cases" ? (
            <div>
              <span className="mb-1.5 block text-small text-muted-foreground">
                选择用例（已选 {form.case_ids.length} 个）
              </span>
              <div
                data-schedule-cases
                data-surface="panel"
                className="scrollbar-hover max-h-56 space-y-1.5 overflow-y-auto rounded-lg border border-border bg-card p-3"
              >
                {visibleCases.length === 0 ? (
                  <p className="text-body text-muted-foreground">该类型下暂无用例</p>
                ) : (
                  visibleCases.map((c) => (
                    <label
                      key={c.id}
                      className="flex items-center gap-2 text-body text-foreground"
                    >
                      <input
                        type="checkbox"
                        checked={form.case_ids.includes(c.id)}
                        onChange={() => toggleCase(c.id)}
                        className="h-4 w-4 shrink-0 rounded border-input accent-primary"
                      />
                      <span className="truncate">{c.name}</span>
                      <span className="shrink-0 text-caption text-muted-foreground">
                        {(c.case_type ?? "api") === "ui" ? "UI" : "接口"}
                      </span>
                    </label>
                  ))
                )}
              </div>
              <p className="mt-1.5 text-caption text-muted-foreground">
                勾选顺序即执行顺序——用例之间靠会话变量传值时顺序是有意义的。
              </p>
            </div>
          ) : null}
        </div>
      </Modal>
      </>
      )}
    </div>
  );
}
