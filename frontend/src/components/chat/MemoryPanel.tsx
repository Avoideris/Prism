"use client";

import { useState } from "react";
import { Brain, Loader2, Plus, Trash2 } from "lucide-react";
import { Button, Input, Modal, Switch } from "@/components/ui";
import { useMemories } from "@/lib/hooks/ai";
import { error as toastError } from "@/lib/toast";

/** 跨会话记忆面板：自动记忆开关 + 手动增删。数据走 /ai/memories。 */
export function MemoryPanel({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { items, enabled, loading, create, remove, toggle } = useMemories();
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);

  async function handleAdd() {
    const text = draft.trim();
    if (!text) return;
    setBusy(true);
    try {
      await create(text);
      setDraft("");
    } catch (e) {
      toastError(e instanceof Error ? e.message : "添加失败");
    } finally {
      setBusy(false);
    }
  }

  async function handleRemove(id: number) {
    setBusy(true);
    try {
      await remove(id);
    } catch (e) {
      toastError(e instanceof Error ? e.message : "删除失败");
    } finally {
      setBusy(false);
    }
  }

  async function handleToggle(next: boolean) {
    setBusy(true);
    try {
      await toggle(next);
    } catch (e) {
      toastError(e instanceof Error ? e.message : "开关切换失败");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal open={open} onClose={onClose} title="跨会话记忆" width="max-w-xl">
      <div className="flex flex-col gap-4">
        <div className="flex items-center justify-between gap-3 rounded-lg border border-border bg-muted/40 px-4 py-3">
          <div className="min-w-0">
            <div className="text-small font-semibold text-foreground">自动记忆</div>
            <div className="text-caption text-muted-foreground">
              每晚自动提炼近 24 小时对话，下次对话自动带入。
            </div>
          </div>
          <Switch
            checked={enabled}
            onChange={(v) => void handleToggle(v)}
            label="自动记忆开关"
            disabled={busy}
          />
        </div>

        <div className="flex items-center gap-2">
          <Input
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            placeholder="手动加一条记忆，例如：偏好中文交流"
            onKeyDown={(e) => {
              if (e.key === "Enter") void handleAdd();
            }}
            aria-label="新记忆内容"
          />
          <Button size="sm" onClick={() => void handleAdd()} disabled={busy || !draft.trim()}>
            <Plus className="h-4 w-4" /> 添加
          </Button>
        </div>

        <div className="flex max-h-72 flex-col gap-2 overflow-y-auto">
          {loading ? (
            <div className="flex items-center justify-center gap-2 py-8 text-muted-foreground">
              <Loader2 className="h-4 w-4 animate-spin" /> 加载中…
            </div>
          ) : items.length === 0 ? (
            <div className="py-8 text-center text-caption text-muted-foreground">
              还没有记忆。多聊几次后自动记忆会在每晚提炼；也可以手动添加。
            </div>
          ) : (
            items.map((m) => (
              <div
                key={m.id}
                className="flex items-start justify-between gap-3 rounded-lg border border-border px-3 py-2.5"
              >
                <div className="min-w-0">
                  <p className="break-words text-small text-foreground">{m.content}</p>
                  <p className="text-caption text-muted-foreground">
                    {m.is_manual ? "手动添加" : "自动提炼"}
                  </p>
                </div>
                <button
                  type="button"
                  aria-label={`删除记忆：${m.content}`}
                  onClick={() => void handleRemove(m.id)}
                  disabled={busy}
                  className="rounded-md p-1 text-muted-foreground transition-colors hover:bg-muted hover:text-destructive disabled:opacity-40"
                >
                  <Trash2 className="h-4 w-4" />
                </button>
              </div>
            ))
          )}
        </div>
      </div>
    </Modal>
  );
}
