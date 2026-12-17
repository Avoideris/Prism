"use client";

/**
 * 协同项目面板：左列项目清单（可新建/归档），右侧展示所选项目下的任务列表与进度，
 * 任务执行中每 5 秒轮询刷新；已完成的任务可一键「沉淀为流程模板」供复用。
 */
import { useState } from "react";
import { Loader2, Plus, Archive, ListTodo, Layers } from "lucide-react";
import { Button, Card, EmptyState, Modal } from "@/components/ui";
import {
  useAIProjects,
  useProjectTasks,
  useExperts,
  useFlows,
  createChatTask,
  type ChatTask,
  type AIProject,
} from "@/lib/hooks/ai";
import { formatDateTime } from "@/lib/utils";
import { error as toastError, success as toastSuccess } from "@/lib/toast";

const STATUS_TEXT: Record<ChatTask["status"], string> = {
  planning: "计划中",
  running: "执行中",
  completed: "已完成",
  failed: "失败",
  aborted: "已终止",
};

function statusChip(status: ChatTask["status"]) {
  const cls =
    status === "completed"
      ? "bg-success/10 text-success"
      : status === "failed"
        ? "bg-destructive/10 text-destructive"
        : status === "aborted"
          ? "bg-warning/10 text-warning"
          : "bg-muted text-muted-foreground";
  return (
    <span className={`inline-flex items-center gap-1 rounded px-2 py-0.5 text-caption ${cls}`}>
      {(status === "planning" || status === "running") && (
        <Loader2 className="h-3 w-3 animate-spin" />
      )}
      {STATUS_TEXT[status]}
    </span>
  );
}

/** 步骤进度：done/total（任务还在计划期时没有 steps 可数）。 */
function stepSummary(task: ChatTask) {
  const steps = task.steps ?? [];
  if (steps.length === 0) return "—";
  const done = steps.filter((s) => s.status === "done").length;
  return `${done}/${steps.length}`;
}

export function ProjectBoard({ onFlowSaved }: { onFlowSaved?: (name: string) => void }) {
  const { projects, loading, create, archive } = useAIProjects();
  const { experts } = useExperts();
  const { saveFromTask } = useFlows();
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const selected = projects.find((p) => p.id === selectedId) ?? null;
  const { tasks, loading: tasksLoading } = useProjectTasks(selected ? selected.id : null);

  const [creating, setCreating] = useState(false);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [busy, setBusy] = useState(false);

  const [taskModal, setTaskModal] = useState(false);
  const [goal, setGoal] = useState("");
  const [expertId, setExpertId] = useState<string>("");
  const [creatingTask, setCreatingTask] = useState(false);
  const [savingTaskId, setSavingTaskId] = useState<number | null>(null);

  async function handleCreateProject() {
    if (!name.trim()) return;
    setBusy(true);
    try {
      const p = await create({ name: name.trim(), description: description.trim() || null });
      setSelectedId(p.id);
      setCreating(false);
      setName("");
      setDescription("");
    } catch (err) {
      toastError("创建项目失败：" + (err instanceof Error ? err.message : "未知错误"));
    } finally {
      setBusy(false);
    }
  }

  async function handleCreateTask() {
    if (!goal.trim() || !selected) return;
    setCreatingTask(true);
    try {
      await createChatTask({
        goal: goal.trim(),
        expert_id: expertId ? Number(expertId) : undefined,
        project_id: selected.id,
      });
      setTaskModal(false);
      setGoal("");
      toastSuccess("任务已创建，正在后台执行");
    } catch (err) {
      toastError("创建任务失败：" + (err instanceof Error ? err.message : "未知错误"));
    } finally {
      setCreatingTask(false);
    }
  }

  async function handleSaveFlow(task: ChatTask) {
    if (!selected) return;
    setSavingTaskId(task.id);
    try {
      const flow = await saveFromTask(task.id, {
        name: task.goal.length > 30 ? task.goal.slice(0, 30) + "…" : task.goal,
        description: null,
      });
      onFlowSaved?.(flow.name);
    } catch (err) {
      toastError("沉淀模板失败：" + (err instanceof Error ? err.message : "未知错误"));
    } finally {
      setSavingTaskId(null);
    }
  }

  return (
    <div className="grid gap-6 lg:grid-cols-[280px_1fr]">
      {/* 左列：项目清单 */}
      <Card className="p-0">
        <div className="flex items-center justify-between border-b border-border px-4 py-3">
          <span className="text-small font-semibold text-foreground">项目</span>
          <Button variant="default" onClick={() => setCreating(true)}>
            <Plus className="h-4 w-4" />
            新建
          </Button>
        </div>
        <div className="max-h-[520px] overflow-y-auto p-2">
          {loading ? (
            <div className="flex items-center justify-center py-10 text-muted-foreground">
              <Loader2 className="mr-2 h-4 w-4 animate-spin" />
              加载中…
            </div>
          ) : projects.length === 0 ? (
            <p className="px-3 py-8 text-center text-small text-muted-foreground">
              还没有协同项目，先建一个把多专家任务归到同一目标下
            </p>
          ) : (
            projects.map((p: AIProject) => (
              <button
                key={p.id}
                type="button"
                onClick={() => setSelectedId(p.id)}
                className={
                  "mb-1 w-full rounded-md px-3 py-2.5 text-left transition-colors " +
                  (selectedId === p.id ? "bg-muted" : "hover:bg-muted/40")
                }
              >
                <span className="block truncate text-small font-medium text-foreground">
                  {p.name}
                </span>
                <span className="mt-1 block text-caption text-muted-foreground">
                  {p.task_count} 个任务 · 完成 {p.task_done}
                  {p.task_running > 0 ? ` · 执行中 ${p.task_running}` : ""}
                  {p.task_failed > 0 ? ` · 失败 ${p.task_failed}` : ""}
                </span>
              </button>
            ))
          )}
        </div>
      </Card>

      {/* 右侧：所选项目的任务列表 */}
      <Card className="p-0">
        <div className="flex items-center justify-between border-b border-border px-4 py-3">
          <div className="min-w-0 flex-1">
            <span className="text-small font-semibold text-foreground">
              {selected ? selected.name : "选择左侧项目查看任务"}
            </span>
            {selected?.description ? (
              <span className="ml-2 text-caption text-muted-foreground">
                {selected.description}
              </span>
            ) : null}
          </div>
          {selected && (
            <div className="flex shrink-0 gap-2">
              <Button variant="default" onClick={() => setTaskModal(true)}>
                <Plus className="h-4 w-4" />
                新建任务
              </Button>
              <Button
                variant="default"
                onClick={async () => {
                  if (!selected) return;
                  try {
                    await archive(selected.id);
                  } catch (err) {
                    toastError("归档失败：" + (err instanceof Error ? err.message : "未知错误"));
                  }
                }}
              >
                <Archive className="h-4 w-4" />
                归档
              </Button>
            </div>
          )}
        </div>

        {tasksLoading ? (
          <div className="flex items-center justify-center py-16 text-muted-foreground">
            <Loader2 className="mr-2 h-4 w-4 animate-spin" />
            加载中…
          </div>
        ) : !selected ? (
          <EmptyState title="选择一个项目，查看其下多专家任务的执行进度" />
        ) : tasks.length === 0 ? (
          <EmptyState title="该项目还没有任务，点右上角「新建任务」发起第一个" />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-body">
              <thead>
                <tr className="border-b border-border text-left text-caption font-medium uppercase tracking-wide text-muted-foreground">
                  <th className="px-4 py-3">任务目标</th>
                  <th className="px-4 py-3">状态</th>
                  <th className="px-4 py-3">步骤</th>
                  <th className="px-4 py-3">创建时间</th>
                  <th className="px-4 py-3 text-right">操作</th>
                </tr>
              </thead>
              <tbody>
                {tasks.map((t) => (
                  <tr
                    key={t.id}
                    className="border-b border-border/60 transition-colors last:border-0 hover:bg-muted/40"
                  >
                    <td className="max-w-[360px] px-4 py-3">
                      <span className="flex items-center gap-2">
                        <ListTodo className="h-4 w-4 shrink-0 text-faint-foreground" />
                        <span className="truncate text-foreground" title={t.goal}>
                          {t.goal}
                        </span>
                        {t.flow_id ? (
                          <span className="inline-flex shrink-0 items-center gap-1 rounded bg-accent/10 px-1.5 py-0.5 text-caption text-foreground">
                            <Layers className="h-3 w-3" />
                            模板
                          </span>
                        ) : null}
                      </span>
                    </td>
                    <td className="px-4 py-3">{statusChip(t.status)}</td>
                    <td className="px-4 py-3 tnum text-muted-foreground">{stepSummary(t)}</td>
                    <td className="px-4 py-3 text-muted-foreground">
                      {formatDateTime(t.created_at)}
                    </td>
                    <td className="px-4 py-3 text-right">
                      {t.status === "completed" ? (
                        <Button
                          variant="default"
                          onClick={() => handleSaveFlow(t)}
                          disabled={savingTaskId !== null}
                        >
                          {savingTaskId === t.id ? (
                            <Loader2 className="h-4 w-4 animate-spin" />
                          ) : (
                            <Layers className="h-4 w-4" />
                          )}
                          沉淀为模板
                        </Button>
                      ) : (
                        <span className="text-caption text-faint-foreground">—</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      {/* 新建项目 */}
      {creating && (
        <Modal
          open
          onClose={() => !busy && setCreating(false)}
          title="新建协同项目"
          width="max-w-md"
          footer={
            <>
              <Button variant="default" onClick={() => setCreating(false)} disabled={busy}>
                取消
              </Button>
              <Button variant="default" onClick={handleCreateProject} disabled={busy || !name.trim()}>
                {busy && <Loader2 className="h-4 w-4 animate-spin" />}
                创建
              </Button>
            </>
          }
        >
          <div className="space-y-4">
            <div>
              <label htmlFor="proj-name" className="mb-1 block text-small text-foreground">
                项目名称
              </label>
              <input
                id="proj-name"
                data-ui-control="field"
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="例如：订单中心接口测试"
                className="h-9 w-full rounded-md border border-input bg-card px-3 text-body text-foreground outline-none transition-colors placeholder:text-faint-foreground focus:border-ring focus:ring-2 focus:ring-ring/20"
              />
            </div>
            <div>
              <label htmlFor="proj-desc" className="mb-1 block text-small text-foreground">
                项目说明（可选）
              </label>
              <textarea
                id="proj-desc"
                data-ui-control="field"
                value={description}
                onChange={(e) => setDescription(e.target.value)}
                placeholder="这个项目要达成什么目标"
                rows={3}
                className="w-full rounded-md border border-input bg-card px-3 py-2 text-body text-foreground outline-none transition-colors placeholder:text-faint-foreground focus:border-ring focus:ring-2 focus:ring-ring/20"
              />
            </div>
          </div>
        </Modal>
      )}

      {/* 新建任务（挂到当前项目） */}
      {taskModal && selected && (
        <Modal
          open
          onClose={() => !creatingTask && setTaskModal(false)}
          title="新建任务"
          width="max-w-md"
          footer={
            <>
              <Button variant="default" onClick={() => setTaskModal(false)} disabled={creatingTask}>
                取消
              </Button>
              <Button
                variant="default"
                onClick={handleCreateTask}
                disabled={creatingTask || !goal.trim()}
              >
                {creatingTask && <Loader2 className="h-4 w-4 animate-spin" />}
                创建并执行
              </Button>
            </>
          }
        >
          <div className="space-y-4">
            <div>
              <label htmlFor="task-goal" className="mb-1 block text-small text-foreground">
                任务目标
              </label>
              <textarea
                id="task-goal"
                data-ui-control="field"
                value={goal}
                onChange={(e) => setGoal(e.target.value)}
                placeholder="要完成什么（后台会拆解成多步计划并逐步执行）"
                rows={3}
                className="w-full rounded-md border border-input bg-card px-3 py-2 text-body text-foreground outline-none transition-colors placeholder:text-faint-foreground focus:border-ring focus:ring-2 focus:ring-ring/20"
              />
            </div>
            <div>
              <label htmlFor="task-expert" className="mb-1 block text-small text-foreground">
                执行专家（可选，未选则用默认对话配置）
              </label>
              <select
                id="task-expert"
                data-ui-control="field"
                value={expertId}
                onChange={(e) => setExpertId(e.target.value)}
                className="h-9 w-full rounded-md border border-input bg-card px-3 text-body text-foreground outline-none transition-colors focus:border-ring focus:ring-2 focus:ring-ring/20"
              >
                <option value="">不指定</option>
                {experts.map((e) => (
                  <option key={e.id} value={String(e.id)}>
                    {e.name}
                  </option>
                ))}
              </select>
            </div>
            <p className="text-caption text-muted-foreground">
              任务会归入项目「{selected.name}」，执行进度可在下方列表实时查看。
            </p>
          </div>
        </Modal>
      )}
    </div>
  );
}
