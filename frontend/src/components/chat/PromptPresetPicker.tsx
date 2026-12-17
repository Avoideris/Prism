"use client";

/**
 * 预设提示词选择器：单选（发送时自动带入本轮 system prompt）+ 管理弹窗（增删改）。
 *
 * 选择器本身内聚开关与「点外面关闭」的 effect（与 Composer 里其它下拉一致）；
 * 被选中的 id（value）由父层持有，受控传入。
 */
import { useEffect, useRef, useState } from "react";
import { ListChecks, Pencil, Plus, Trash2 } from "lucide-react";
import { Button, Field, Input, Modal, Textarea } from "@/components/ui";
import { usePromptPresets, type PromptPreset } from "@/lib/hooks/ai";

export interface PromptPresetPickerProps {
  value: number | null;
  onChange: (id: number | null) => void;
}

export function PromptPresetPicker({ value, onChange }: PromptPresetPickerProps) {
  const { presets, loading, create, update, remove } = usePromptPresets();
  const [open, setOpen] = useState(false);
  const [manageOpen, setManageOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    function onPointerDown(e: PointerEvent) {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    }
    function onKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape") setOpen(false);
    }
    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, []);

  const selected = (presets ?? []).find((p) => p.id === value) ?? null;

  return (
    <>
      <div ref={ref} className="relative">
        <button
          type="button"
          aria-haspopup="menu"
          aria-expanded={open}
          onClick={() => setOpen((o) => !o)}
          className={
            "flex h-7 items-center gap-1 rounded-md border px-2 text-caption transition-colors " +
            (selected
              ? "border-primary/30 bg-primary/10 text-primary hover:bg-primary/15"
              : "border-border bg-muted/40 text-muted-foreground hover:bg-muted hover:text-foreground")
          }
          title="选择预设提示词（发送时自动带入）"
        >
          <ListChecks className="h-3.5 w-3.5" />
          预设{selected ? ` · ${selected.name}` : ""}
        </button>
        {open && (
          <div
            data-surface="overlay"
            className="absolute bottom-full z-20 mb-1 max-h-72 w-72 overflow-y-auto rounded-md border border-border bg-popover p-1 text-popover-foreground shadow-lg"
          >
            <button
              type="button"
              onClick={() => {
                onChange(null);
                setOpen(false);
              }}
              className="block w-full rounded px-2 py-1.5 text-left text-small text-foreground hover:bg-muted/60"
            >
              不使用预设
              <span className="block text-caption text-faint-foreground">
                按默认 AI 助手回答
              </span>
            </button>
            {(presets ?? []).map((p) => (
              <button
                key={p.id}
                type="button"
                onClick={() => {
                  onChange(p.id);
                  setOpen(false);
                }}
                className={
                  "block w-full rounded px-2 py-1.5 text-left text-small hover:bg-muted/60 " +
                  (p.id === value ? "text-foreground" : "text-foreground")
                }
              >
                {p.name}
                {p.is_default ? (
                  <span className="ml-1 text-caption text-faint-foreground">默认</span>
                ) : null}
              </button>
            ))}
            <div className="mt-1 border-t border-border pt-1">
              <button
                type="button"
                onClick={() => {
                  setManageOpen(true);
                  setOpen(false);
                }}
                className="flex w-full items-center gap-1 rounded px-2 py-1.5 text-left text-caption text-muted-foreground hover:bg-muted/60"
              >
                <Pencil className="h-3 w-3" /> 管理预设…
              </button>
            </div>
          </div>
        )}
      </div>
      <PromptPresetManager
        open={manageOpen}
        onClose={() => setManageOpen(false)}
        presets={presets}
        loading={loading}
        create={create}
        update={update}
        remove={remove}
      />
    </>
  );
}

function PromptPresetManager({
  open,
  onClose,
  presets,
  loading,
  create,
  update,
  remove,
}: {
  open: boolean;
  onClose: () => void;
  presets: PromptPreset[] | undefined;
  loading: boolean;
  create: (input: { name: string; content: string; is_default: boolean }) => Promise<void>;
  update: (id: number, input: { name: string; content: string; is_default: boolean }) => Promise<void>;
  remove: (id: number) => Promise<void>;
}) {
  const [draftId, setDraftId] = useState<number | null>(null);
  const [name, setName] = useState("");
  const [content, setContent] = useState("");
  const [isDefault, setIsDefault] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  function reset() {
    setDraftId(null);
    setName("");
    setContent("");
    setIsDefault(false);
    setError("");
  }

  function startEdit(p: PromptPreset) {
    setDraftId(p.id);
    setName(p.name);
    setContent(p.content);
    setIsDefault(!!p.is_default);
    setError("");
  }

  async function handleSave() {
    if (!name.trim() || !content.trim()) {
      setError("名称与内容都不能为空");
      return;
    }
    setBusy(true);
    setError("");
    try {
      if (draftId == null) {
        await create({ name: name.trim(), content: content.trim(), is_default: isDefault });
      } else {
        await update(draftId, { name: name.trim(), content: content.trim(), is_default: isDefault });
      }
      reset();
    } catch (e) {
      setError(e instanceof Error ? e.message : "保存失败");
    } finally {
      setBusy(false);
    }
  }

  async function handleRemove(id: number) {
    setBusy(true);
    try {
      await remove(id);
      if (draftId === id) reset();
    } catch (e) {
      setError(e instanceof Error ? e.message : "删除失败");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal
      open={open}
      onClose={onClose}
      title="预设提示词"
      width="max-w-2xl"
    >
      <div className="space-y-4 px-6 py-4">
        <Field label={draftId == null ? "新建预设" : "编辑预设"}>
          <div className="space-y-2">
            <Input
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="名称，例如「接口测试专家」"
              aria-label="预设名称"
              className="w-full"
            />
            <Textarea
              value={content}
              onChange={(e) => setContent(e.target.value)}
              placeholder="预设提示词正文，发送时会自动带入本轮对话"
              rows={4}
              aria-label="预设内容"
              className="w-full"
            />
            <label className="flex cursor-pointer items-center gap-2 text-caption text-muted-foreground">
              <input
                type="checkbox"
                checked={isDefault}
                onChange={(e) => setIsDefault(e.target.checked)}
                className="accent-foreground"
              />
              设为默认（发送时未手动选择则自动采用）
            </label>
          </div>
        </Field>
        {error && <p role="alert" className="text-caption text-destructive">{error}</p>}
        <div className="flex gap-2">
          <Button onClick={handleSave} disabled={busy}>
            {draftId == null ? "新建" : "保存"}
          </Button>
          {draftId != null && (
            <Button variant="ghost" onClick={reset} disabled={busy}>
              取消编辑
            </Button>
          )}
        </div>
        <div className="border-t border-border pt-3">
          {loading ? (
            <p className="py-2 text-caption text-faint-foreground">加载中…</p>
          ) : (presets ?? []).length === 0 ? (
            <p className="py-2 text-caption text-faint-foreground">暂无预设</p>
          ) : (
            <ul className="max-h-56 space-y-1 overflow-y-auto">
              {(presets ?? []).map((p) => (
                <li
                  key={p.id}
                  className="flex items-center gap-2 rounded border border-border px-2 py-1.5"
                >
                  <span className="min-w-0 flex-1 truncate text-small text-foreground">
                    {p.name}
                    {p.is_default ? (
                      <span className="ml-1 text-caption text-faint-foreground">默认</span>
                    ) : null}
                  </span>
                  <button
                    type="button"
                    onClick={() => startEdit(p)}
                    className="text-muted-foreground transition-colors hover:text-foreground"
                    aria-label={`编辑 ${p.name}`}
                  >
                    <Pencil className="h-3.5 w-3.5" />
                  </button>
                  <button
                    type="button"
                    onClick={() => handleRemove(p.id)}
                    className="text-muted-foreground transition-colors hover:text-destructive"
                    aria-label={`删除 ${p.name}`}
                    disabled={busy}
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>
    </Modal>
  );
}
