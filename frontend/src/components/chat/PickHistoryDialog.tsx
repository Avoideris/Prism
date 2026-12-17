"use client";

/**
 * 自选历史回复弹框：勾选要结合的 AI 回复（多选）。发送时后端只把这些回复
 * （连同各自配对的用户提问）作为上下文，不再带最近 20 条。
 */
import { useState } from "react";
import { X } from "lucide-react";
import { Button } from "@/components/ui";
import { parseServerTime } from "@/lib/utils";
import type { ChatMsg } from "@/lib/hooks";

export function PickHistoryDialog({
  messages,
  initialPicked,
  onClose,
  onConfirm,
}: {
  /** 会话全部消息（组件内部过滤 assistant） */
  messages: ChatMsg[] | undefined;
  /** 打开时已勾选的回复 id（回显上次选择） */
  initialPicked: number[];
  onClose: () => void;
  /** 确认：回传勾选的 id 清单 */
  onConfirm: (ids: number[]) => void;
}) {
  const [draft, setDraft] = useState<number[]>(initialPicked);
  const assistantMsgs = (messages ?? []).filter((m) => m.role === "assistant");

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-6"
      onClick={onClose}
    >
      <div
        data-surface="overlay"
        className="flex max-h-[75vh] w-full max-w-xl flex-col rounded-lg border border-border bg-background shadow-xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between border-b border-border px-5 py-3">
          <span className="font-medium text-foreground">选择要结合的历史回复</span>
          <button data-ui-control="button" onClick={onClose} className="text-muted-foreground hover:text-foreground" aria-label="关闭">
            <X className="h-5 w-5" />
          </button>
        </div>
        <p className="px-5 pt-3 text-caption text-muted-foreground">
          勾选的回复（连同各自的提问）会作为下一轮的上下文。适合&quot;在上一/上几次输出的基础上继续生成&quot;。
        </p>
        <div className="min-h-0 flex-1 overflow-y-auto p-4">
          {assistantMsgs.length === 0 ? (
            <p className="py-8 text-center text-small text-muted-foreground">本会话还没有 AI 回复</p>
          ) : (
            <div className="space-y-2">
              {assistantMsgs.map((m) => {
                const checked = draft.includes(m.id);
                const excerpt =
                  m.content.split("\n").find((l) => l.trim())?.slice(0, 60) ?? "（空回复）";
                return (
                  <label
                    key={m.id}
                    className={
                      "flex cursor-pointer items-start gap-2.5 rounded-md border px-3 py-2.5 text-small transition-colors " +
                      (checked
                        ? "border-accent bg-accent/10"
                        : "border-border hover:bg-muted/60")
                    }
                  >
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={() =>
                        setDraft((prev) =>
                          checked ? prev.filter((x) => x !== m.id) : [...prev, m.id]
                        )
                      }
                      className="mt-0.5 accent-foreground"
                    />
                    <span className="min-w-0 flex-1">
                      <span className="line-clamp-2 break-words text-foreground">{excerpt}</span>
                      <span className="mt-0.5 block text-caption text-faint-foreground">
                        {parseServerTime(m.created_at)?.toLocaleString() ?? ""}
                      </span>
                    </span>
                  </label>
                );
              })}
            </div>
          )}
        </div>
        <div className="flex items-center justify-between border-t border-border px-5 py-3">
          <span className="text-caption text-faint-foreground">已选 {draft.length} 条</span>
          <div className="flex gap-2">
            <Button variant="default" onClick={onClose}>
              取消
            </Button>
            <Button disabled={draft.length === 0} onClick={() => onConfirm(draft)}>
              确定
            </Button>
          </div>
        </div>
      </div>
    </div>
  );
}
