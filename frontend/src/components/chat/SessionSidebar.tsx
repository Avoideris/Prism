"use client";

/**
 * AI 对话的会话导航：<lg 横向 chip 行 / lg+ 完整侧栏。从 chat 页面抽离；
 * 「处理中 · Ns」的秒数按服务端 generation_started_at 算，切页面不归零。
 */
import { AlertTriangle, CheckCircle2, Loader2, MessageSquare, Plus, Trash2, XCircle } from "lucide-react";
import { useBulkSelection, BulkToolbar, BulkCheckbox } from "@/components/ui/BulkActions";
import { Button } from "@/components/ui";
import { parseServerTime } from "@/lib/utils";
import type { ChatSessionItem } from "@/lib/hooks";

/** 侧栏/chip 上「处理中 · N s」用的秒数（按服务端起点算）。页面顶栏同一口径也用它。 */
export function processingSecondsOf(s: ChatSessionItem, now: number): number {
  const startedAt = parseServerTime(s.generation_started_at);
  if (startedAt === null) return 0;
  return Math.max(0, Math.round((now - startedAt) / 1000));
}

export function SessionSidebar({
  sessions,
  activeSession,
  statusNow,
  onOpen,
  onNew,
  onDelete,
  onBulkDelete,
  protectedIds,
  sendingSessionId,
}: {
  onBulkDelete: (id: number) => Promise<void>;
  protectedIds: Set<number>;
  sendingSessionId: number | null;
  sessions: ChatSessionItem[] | undefined;
  activeSession: number | null;
  /** 走秒时钟（页面每秒更新一次），处理中秒数用它算 */
  statusNow: number;
  onOpen: (id: number) => void;
  onNew: () => void;
  onDelete: (id: number, e: React.MouseEvent) => void;
}) {
  const eligible = (s: ChatSessionItem) => s.generation_status !== "processing" && !s.live && !protectedIds.has(s.id) && sendingSessionId !== s.id;
  const bulk = useBulkSelection((sessions ?? []).filter(eligible), "ai-chat-sessions");
  return (
      <aside className="lg:w-64 lg:shrink-0 lg:flex lg:flex-col">
        <BulkToolbar selection={bulk} actions={[{ label: "批量删除会话", danger: true, confirm: "删除所选会话及其消息？正在生成的会话不会删除。", eligible, run: (s) => onBulkDelete(s.id) }]} />
        <div className="flex flex-wrap gap-2 py-2 lg:hidden">{(sessions ?? []).map((s) => <label key={s.id} className="inline-flex max-w-full items-center gap-1 text-caption"><BulkCheckbox checked={bulk.selected.has(s.id)} onChange={() => bulk.toggle(s.id)} label={"选择" + s.title} disabled={bulk.busy || !eligible(s)} /><span className="truncate">{s.title}</span></label>)}</div>
        {/* <lg chip 行 */}
        <div className="flex items-center gap-2 lg:hidden">
          <Button size="sm" onClick={onNew}>
            <Plus className="h-3.5 w-3.5" /> 新建
          </Button>
          <div className="scrollbar-none flex flex-1 gap-2 overflow-x-auto pb-1">
            {(sessions ?? []).map((s) => (
              <button
                key={s.id}
                onClick={() => onOpen(s.id)}
                className={
                  "shrink-0 rounded-full border px-3 py-1.5 text-small transition-colors " +
                  (activeSession === s.id
                    ? "border-foreground bg-foreground text-background"
                    : "border-border text-muted-foreground hover:bg-muted/60")
                }
              >
                <span className="inline-flex items-center gap-1.5">
                  {s.generation_status === "processing" ? (
                    <Loader2 className="h-3 w-3 animate-spin" />
                  ) : s.generation_status === "failed" ? (
                    <AlertTriangle className="h-3 w-3" />
                  ) : s.generation_status === "aborted" ? (
                    <XCircle className="h-3 w-3" />
                  ) : null}
                  {s.title}
                </span>
              </button>
            ))}
          </div>
        </div>

        {/* lg+ 完整侧栏 */}
        <div data-surface="panel" className="hidden flex-1 flex-col rounded-lg border border-border bg-card lg:flex">
          <div className="p-3">
            <Button className="w-full" onClick={onNew}>
              <Plus className="h-4 w-4" /> 新建对话
            </Button>
          </div>
          <div className="flex-1 space-y-px overflow-y-auto px-2 pb-2">
            {!sessions || sessions.length === 0 ? (
              <div className="px-2 py-8 text-center text-small text-faint-foreground">暂无会话</div>
            ) : (
              sessions.map((s) => (
                <div
                  key={s.id}
                  onClick={() => onOpen(s.id)}
                  className={
                    "group flex cursor-pointer items-center gap-2.5 rounded-md px-2.5 py-2 text-small transition-colors " +
                    (activeSession === s.id
                      ? "bg-muted font-medium text-foreground"
                      : "text-muted-foreground hover:bg-muted/60")
                  }
                >
                  <BulkCheckbox checked={bulk.selected.has(s.id)} onChange={() => bulk.toggle(s.id)} label={"选择" + s.title} disabled={bulk.busy || !eligible(s)} />
                  <MessageSquare className="h-4 w-4 shrink-0 text-faint-foreground" />
                  <span className="flex-1 truncate">{s.title}</span>
                  {s.generation_status === "processing" ? (
                    <span className="inline-flex shrink-0 items-center gap-1 text-caption text-muted-foreground">
                      {/* 每个会话各自的秒数：按服务端起点算，所以切走再回来不会归零 */}
                      <Loader2 className="h-3 w-3 animate-spin" /> 处理中
                      {processingSecondsOf(s, statusNow) > 0 ? ` · ${processingSecondsOf(s, statusNow)}s` : ""}
                    </span>
                  ) : s.generation_status === "failed" ? (
                    <span className="inline-flex shrink-0 items-center gap-1 text-caption text-destructive">
                      <AlertTriangle className="h-3 w-3" /> 失败
                    </span>
                  ) : s.generation_status === "aborted" ? (
                    <span className="inline-flex shrink-0 items-center gap-1 text-caption text-warning">
                      <XCircle className="h-3 w-3" /> 已中断
                    </span>
                  ) : s.generation_status === "completed" ? (
                    <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-success" aria-label="已完成" />
                  ) : null}
                  <button
                    onClick={(e) => onDelete(s.id, e)}
                    className="text-faint-foreground opacity-0 transition-opacity hover:text-destructive group-hover:opacity-100"
                    aria-label="删除会话"
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                  </button>
                </div>
              ))
            )}
          </div>
        </div>
      </aside>
  );
}
