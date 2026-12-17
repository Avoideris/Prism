"use client";

/**
 * 任务式对话进度面板：展示后台任务的计划步骤、逐步输出与终态结果。
 * 数据由父层轮询 `/ai/tasks/{id}` 后受控传入；这里只负责渲染与关闭。
 */
import { CheckCircle2, Circle, ListTodo, Loader2, X, XCircle } from "lucide-react";
import type { ChatTask, ChatTaskStep } from "@/lib/hooks/ai";

const STATUS_TEXT: Record<ChatTask["status"], string> = {
  planning: "生成计划中",
  running: "执行中",
  completed: "已完成",
  failed: "失败",
  aborted: "已终止",
};

function stepIcon(step: ChatTaskStep) {
  if (step.status === "done") return <CheckCircle2 className="h-3.5 w-3.5 text-success" />;
  if (step.status === "running") return <Loader2 className="h-3.5 w-3.5 animate-spin text-primary" />;
  if (step.status === "failed") return <XCircle className="h-3.5 w-3.5 text-destructive" />;
  return <Circle className="h-3.5 w-3.5 text-faint-foreground" />;
}

export function TaskPanel({ task, onClose }: { task: ChatTask; onClose: () => void }) {
  const running = task.status === "planning" || task.status === "running";
  return (
    <div data-surface="panel" className="mx-4 mb-2 overflow-hidden rounded-md border border-border sm:mx-5">
      <div className="flex items-center gap-2 border-b border-border px-3 py-2">
        <ListTodo className="h-4 w-4 text-primary" />
        <span className="min-w-0 flex-1 truncate text-small font-semibold text-foreground">
          {task.goal}
        </span>
        <span
          className={
            "inline-flex items-center gap-1 rounded px-2 py-0.5 text-caption " +
            (task.status === "completed"
              ? "bg-success/10 text-success"
              : task.status === "failed"
                ? "bg-destructive/10 text-destructive"
                : task.status === "aborted"
                  ? "bg-warning/10 text-warning"
                  : "bg-muted text-muted-foreground")
          }
        >
          {running ? <Loader2 className="h-3 w-3 animate-spin" /> : null}
          {STATUS_TEXT[task.status]}
        </span>
        <button
          type="button"
          onClick={onClose}
          className="text-muted-foreground transition-colors hover:text-foreground"
          aria-label="关闭任务面板"
        >
          <X className="h-4 w-4" />
        </button>
      </div>
      <div className="max-h-64 overflow-y-auto px-3 py-2">
        {task.status === "planning" ? (
          <p className="text-caption text-muted-foreground">正在拆解任务，生成执行计划…</p>
        ) : (
          <ol className="space-y-2">
            {(task.steps ?? []).map((step) => (
              <li key={step.index} className="flex gap-2">
                <span className="mt-0.5 shrink-0">{stepIcon(step)}</span>
                <div className="min-w-0 flex-1">
                  <p className="text-small text-foreground">
                    {step.index}. {step.title}
                  </p>
                  {step.output ? (
                    <pre className="mt-1 max-h-32 overflow-y-auto whitespace-pre-wrap rounded bg-muted/60 px-2 py-1 text-caption text-muted-foreground">
                      {step.output}
                    </pre>
                  ) : null}
                </div>
              </li>
            ))}
          </ol>
        )}
        {task.error ? (
          <p role="alert" className="mt-2 text-caption text-destructive">{task.error}</p>
        ) : null}
        {task.status === "completed" && task.result ? (
          <div className="mt-2 border-t border-border pt-2">
            <p className="mb-1 text-caption font-semibold text-foreground">任务结果</p>
            <pre className="max-h-40 overflow-y-auto whitespace-pre-wrap rounded bg-muted/60 px-2 py-1 text-small text-foreground">
              {task.result}
            </pre>
            {task.result.includes("📦 产物已落库") ? (
              <a
                href="/ai/skills-artifacts"
                className="mt-1 inline-flex items-center gap-1 text-caption text-primary underline-offset-2 hover:underline"
              >
                📦 产物已存入 Skills 产物库，点击查看 / 下载
              </a>
            ) : null}
          </div>
        ) : null}
      </div>
    </div>
  );
}
