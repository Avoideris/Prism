"use client";

/**
 * 流程模板面板：展示沉淀下来的多专家流程模板（步骤 + 分工 + 并行组），
 * 支持「按模板发起」新任务（跳过计划直接按模板步骤执行）与删除模板。
 */
import { useState } from "react";
import { Loader2, Play, Trash2, Users, GitBranch } from "lucide-react";
import { Button, Card, EmptyState, Modal } from "@/components/ui";
import {
  useFlows,
  useAIProjects,
  useExperts,
  type AIFlow,
  type FlowStep,
} from "@/lib/hooks/ai";
import { formatDateTime } from "@/lib/utils";
import { error as toastError, success as toastSuccess } from "@/lib/toast";

/** 步骤链摘要：`1 设计(专家名) → 2 评审 ∥ 3 定稿`，同并行组用 ∥ 连接。 */
function stepChain(flow: AIFlow, expertNames: Map<number, string>) {
  const parts: string[] = [];
  let lastGroup: number | null | undefined;
  flow.steps.forEach((s: FlowStep, i: number) => {
    const who = s.expert_id ? expertNames.get(s.expert_id) : null;
    const label = `${s.title}${who ? `(${who})` : ""}`;
    if (i > 0) {
      parts.push(
        s.parallel_group && s.parallel_group === lastGroup ? " ∥ " : " → "
      );
    }
    parts.push(`${s.index} ${label}`);
    lastGroup = s.parallel_group ?? null;
  });
  return parts.join("");
}

export function FlowTemplates({ refreshHint }: { refreshHint?: number }) {
  const { flows, loading, runFlow, remove } = useFlows();
  const { projects } = useAIProjects();
  const { experts } = useExperts();
  const [runningFlow, setRunningFlow] = useState<AIFlow | null>(null);
  const [goal, setGoal] = useState("");
  const [projectId, setProjectId] = useState("");
  const [busy, setBusy] = useState(false);
  const [deleting, setDeleting] = useState<AIFlow | null>(null);
  const [deleteBusy, setDeleteBusy] = useState(false);

  const expertNames = new Map<number, string>();
  experts.forEach((e) => expertNames.set(e.id, e.name));

  async function handleRun() {
    if (!runningFlow || !goal.trim()) return;
    setBusy(true);
    try {
      await runFlow(runningFlow.id, {
        goal: goal.trim(),
        project_id: projectId ? Number(projectId) : undefined,
      });
      setRunningFlow(null);
      setGoal("");
      toastSuccess("任务已按模板发起，切回上方项目列表可看进度");
    } catch (err) {
      toastError("发起失败：" + (err instanceof Error ? err.message : "未知错误"));
    } finally {
      setBusy(false);
    }
  }

  async function handleDelete() {
    if (!deleting) return;
    setDeleteBusy(true);
    try {
      await remove(deleting.id);
      setDeleting(null);
    } catch (err) {
      toastError("删除失败：" + (err instanceof Error ? err.message : "未知错误"));
    } finally {
      setDeleteBusy(false);
    }
  }

  return (
    <Card className="p-0" key={refreshHint}>
      <div className="border-b border-border px-4 py-3">
        <span className="text-small font-semibold text-foreground">流程模板</span>
        <span className="ml-2 text-caption text-muted-foreground">
          从已完成任务沉淀，发起时按模板步骤直接执行（专家分工与并行组保留）
        </span>
      </div>

      {loading ? (
        <div className="flex items-center justify-center py-12 text-muted-foreground">
          <Loader2 className="mr-2 h-4 w-4 animate-spin" />
          加载中…
        </div>
      ) : flows.length === 0 ? (
        <EmptyState title="暂无流程模板；在上方项目里把已完成的任务「沉淀为模板」" />
      ) : (
        <ul>
          {flows.map((f) => (
            <li
              key={f.id}
              className="flex items-center gap-4 border-b border-border/60 px-4 py-3 transition-colors last:border-0 hover:bg-muted/40"
            >
              <div className="min-w-0 flex-1">
                <p className="flex items-center gap-2 text-small font-medium text-foreground">
                  <GitBranch className="h-4 w-4 shrink-0 text-faint-foreground" />
                  <span className="truncate">{f.name}</span>
                  <span className="inline-flex shrink-0 items-center rounded bg-muted px-1.5 py-0.5 text-caption text-muted-foreground">
                    <Users className="mr-1 h-3 w-3" />
                    {f.steps.length} 步
                  </span>
                </p>
                <p className="mt-1 truncate text-caption text-muted-foreground" title={stepChain(f, expertNames)}>
                  {stepChain(f, expertNames)}
                </p>
                <p className="mt-0.5 text-caption text-faint-foreground">
                  沉淀于 {formatDateTime(f.created_at)}
                </p>
              </div>
              <div className="flex shrink-0 gap-2">
                <Button
                  variant="default"
                  onClick={() => {
                    setRunningFlow(f);
                    setGoal("");
                    setProjectId("");
                  }}
                >
                  <Play className="h-4 w-4" />
                  按模板发起
                </Button>
                <button
                  type="button"
                  onClick={() => setDeleting(f)}
                  className="text-muted-foreground transition-colors hover:text-destructive"
                  aria-label={"删除模板 " + f.name}
                >
                  <Trash2 className="h-4 w-4" />
                </button>
              </div>
            </li>
          ))}
        </ul>
      )}

      {/* 按模板发起 */}
      {runningFlow && (
        <Modal
          open
          onClose={() => !busy && setRunningFlow(null)}
          title="按模板发起任务"
          width="max-w-md"
          footer={
            <>
              <Button variant="default" onClick={() => setRunningFlow(null)} disabled={busy}>
                取消
              </Button>
              <Button variant="default" onClick={handleRun} disabled={busy || !goal.trim()}>
                {busy && <Loader2 className="h-4 w-4 animate-spin" />}
                发起并执行
              </Button>
            </>
          }
        >
          <div className="space-y-4">
            <p className="text-caption text-muted-foreground">
              模板「{runningFlow.name}」共 {runningFlow.steps.length} 步，发起后不再生成计划，
              直接按模板步骤执行。
            </p>
            <div>
              <label htmlFor="flow-goal" className="mb-1 block text-small text-foreground">
                本次任务目标
              </label>
              <textarea
                id="flow-goal"
                data-ui-control="field"
                value={goal}
                onChange={(e) => setGoal(e.target.value)}
                placeholder="例如：给订单中心 v2 接口跑一轮同样的检查"
                rows={3}
                className="w-full rounded-md border border-input bg-card px-3 py-2 text-body text-foreground outline-none transition-colors placeholder:text-faint-foreground focus:border-ring focus:ring-2 focus:ring-ring/20"
              />
            </div>
            <div>
              <label htmlFor="flow-project" className="mb-1 block text-small text-foreground">
                归入协同项目（可选）
              </label>
              <select
                id="flow-project"
                data-ui-control="field"
                value={projectId}
                onChange={(e) => setProjectId(e.target.value)}
                className="h-9 w-full rounded-md border border-input bg-card px-3 text-body text-foreground outline-none transition-colors focus:border-ring focus:ring-2 focus:ring-ring/20"
              >
                <option value="">不归入项目</option>
                {projects.map((p) => (
                  <option key={p.id} value={String(p.id)}>
                    {p.name}
                  </option>
                ))}
              </select>
            </div>
          </div>
        </Modal>
      )}

      {/* 删除模板 */}
      {deleting && (
        <Modal
          open
          onClose={() => deleteBusy === null && setDeleting(null)}
          title="删除流程模板"
          width="max-w-md"
          footer={
            <>
              <Button variant="default" onClick={() => setDeleting(null)} disabled={deleteBusy}>
                取消
              </Button>
              <Button variant="danger" onClick={handleDelete} disabled={deleteBusy}>
                {deleteBusy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Trash2 className="h-4 w-4" />}
                删除
              </Button>
            </>
          }
        >
          <p className="text-body text-foreground">
            确定删除模板「<span className="font-medium">{deleting.name}</span>」？已按它发起的任务不受影响。
          </p>
        </Modal>
      )}
    </Card>
  );
}
