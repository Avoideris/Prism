"use client";

/**
 * 领域专家选择器：单选（发送时注入 system prompt 并自动挂上技能/知识库/模型偏好）
 * + 管理弹窗（增删改）。结构照 PromptPresetPicker：下拉内聚开关与「点外面关闭」，
 * 被选 id 由父层受控持有。
 */
import { useEffect, useRef, useState } from "react";
import { Pencil, Trash2, UserRound } from "lucide-react";
import { Button, Field, Input, Modal, Select, Textarea } from "@/components/ui";
import { SkillPickerDialog } from "@/components/SkillPickerDialog";
import { useSkills } from "@/lib/hooks/skills";
import { useExperts, useLLMConfigs, type AIExpert, type ExpertInput } from "@/lib/hooks/ai";

export interface ExpertPickerProps {
  value: number | null;
  onChange: (id: number | null) => void;
}

export function ExpertPicker({ value, onChange }: ExpertPickerProps) {
  const { experts, loading, create, update, remove } = useExperts();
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

  const selected = (experts ?? []).find((e) => e.id === value) ?? null;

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
          title="选择领域专家（提示词+技能+知识库+模型的组合）"
        >
          <UserRound className="h-3.5 w-3.5" />
          专家{selected ? ` · ${selected.name}` : ""}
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
              不使用专家
              <span className="block text-caption text-faint-foreground">
                按默认 AI 助手回答
              </span>
            </button>
            {loading && (experts ?? []).length === 0 ? (
              <div className="px-2 py-1.5 text-caption text-faint-foreground">加载中…</div>
            ) : null}
            {(experts ?? []).map((e) => (
              <button
                key={e.id}
                type="button"
                onClick={() => {
                  onChange(e.id);
                  setOpen(false);
                }}
                className={
                  "block w-full rounded px-2 py-1.5 text-left text-small hover:bg-muted/60 " +
                  (e.id === value ? "text-foreground" : "text-foreground")
                }
              >
                {e.name}
                {e.is_default ? (
                  <span className="ml-1 text-caption text-faint-foreground">默认</span>
                ) : null}
                {e.description ? (
                  <span className="block truncate text-caption text-faint-foreground">
                    {e.description}
                  </span>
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
                <Pencil className="h-3 w-3" /> 管理专家…
              </button>
            </div>
          </div>
        )}
      </div>
      <ExpertManager
        open={manageOpen}
        onClose={() => setManageOpen(false)}
        experts={experts}
        create={create}
        update={update}
        remove={remove}
      />
    </>
  );
}

function ExpertManager({
  open,
  onClose,
  experts,
  create,
  update,
  remove,
}: {
  open: boolean;
  onClose: () => void;
  experts: AIExpert[] | undefined;
  create: (input: ExpertInput) => Promise<void>;
  update: (id: number, input: ExpertInput) => Promise<void>;
  remove: (id: number) => Promise<void>;
}) {
  const { data: llmConfigs } = useLLMConfigs();
  const { data: skills } = useSkills();
  const [draftId, setDraftId] = useState<number | null>(null);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [systemPrompt, setSystemPrompt] = useState("");
  const [skillsText, setSkillsText] = useState("");
  const [skillPickerOpen, setSkillPickerOpen] = useState(false);
  const [kbsText, setKbsText] = useState("");
  const [llmConfigId, setLlmConfigId] = useState<number | null>(null);
  const [isDefault, setIsDefault] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  function reset() {
    setDraftId(null);
    setName("");
    setDescription("");
    setSystemPrompt("");
    setSkillsText("");
    setKbsText("");
    setLlmConfigId(null);
    setIsDefault(false);
    setError("");
  }

  function startEdit(e: AIExpert) {
    setDraftId(e.id);
    setName(e.name);
    setDescription(e.description ?? "");
    setSystemPrompt(e.system_prompt);
    setSkillsText((e.skill_names ?? []).join(", "));
    setKbsText((e.kb_ids ?? []).join(", "));
    setLlmConfigId(e.llm_config_id);
    setIsDefault(!!e.is_default);
    setError("");
  }

  const expertSkillNames = skillsText
    .split(/[,，]/)
    .map((s) => s.trim())
    .filter(Boolean);

  function toInput(): ExpertInput {
    return {
      name: name.trim(),
      description: description.trim() || null,
      system_prompt: systemPrompt.trim(),
      skill_names: expertSkillNames,
      kb_ids: kbsText
        .split(/[,，]/)
        .map((s) => s.trim())
        .filter(Boolean)
        .map(Number)
        .filter((n) => Number.isInteger(n) && n > 0),
      llm_config_id: llmConfigId,
      is_default: isDefault,
    };
  }

  async function handleSave() {
    const input = toInput();
    if (!input.name || !input.system_prompt) {
      setError("名称与提示词正文都不能为空");
      return;
    }
    setBusy(true);
    setError("");
    try {
      if (draftId == null) {
        await create(input);
      } else {
        await update(draftId, input);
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
    <>
      <Modal open={open} onClose={onClose} title="领域专家" width="max-w-2xl">
      <div className="space-y-4 px-6 py-4">
        <Field label={draftId == null ? "新建专家" : "编辑专家"}>
          <div className="space-y-2">
            <Input
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="名称，例如「接口测试专家」"
              aria-label="专家名称"
              className="w-full"
            />
            <Input
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="一句话描述（可选）"
              aria-label="专家描述"
              className="w-full"
            />
            <Textarea
              value={systemPrompt}
              onChange={(e) => setSystemPrompt(e.target.value)}
              placeholder="专家的 system prompt：角色、职责、输出要求"
              rows={4}
              aria-label="专家提示词"
              className="w-full"
            />
            <div className="space-y-1.5">
              <button
                type="button"
                data-ui-control="button"
                onClick={() => setSkillPickerOpen(true)}
                className="flex h-9 w-full items-center justify-between gap-2 rounded-md border border-input bg-background px-3 text-left text-small text-muted-foreground transition-colors hover:bg-muted/50"
                aria-label="专家关联技能"
                aria-haspopup="dialog"
              >
                <span>选择技能{expertSkillNames.length > 0 ? `（已选 ${expertSkillNames.length}）` : "（可选，按分组浏览）"}</span>
                <span aria-hidden="true">⋯</span>
              </button>
              {expertSkillNames.length > 0 && (
                <div className="flex flex-wrap gap-1.5">
                  {expertSkillNames.map((skillName) => (
                    <span key={skillName} className="inline-flex items-center gap-1 rounded-full border border-border bg-muted/40 px-2 py-0.5 text-caption text-foreground">
                      {skillName}
                      <button
                        type="button"
                        onClick={() => setSkillsText(expertSkillNames.filter((n) => n !== skillName).join(", "))}
                        aria-label={`移除技能 ${skillName}`}
                        className="text-muted-foreground transition-colors hover:text-destructive"
                      >
                        ×
                      </button>
                    </span>
                  ))}
                </div>
              )}
              <Input
                value={kbsText}
                onChange={(e) => setKbsText(e.target.value)}
                placeholder="自动挂知识库 id，逗号分隔（可选）"
                aria-label="专家关联知识库"
                className="w-full"
              />
            </div>
            <Select
              aria-label="专家默认模型"
              value={llmConfigId ?? ""}
              onChange={(e) => setLlmConfigId(e.target.value ? Number(e.target.value) : null)}
              className="w-full text-small"
            >
              <option value="">模型跟随会话/自动选择</option>
              {(llmConfigs ?? []).filter((c) => c.enabled).map((c) => (
                <option key={c.id} value={c.id}>{c.name} · {c.model}</option>
              ))}
            </Select>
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
          {(experts ?? []).length === 0 ? (
            <p className="py-2 text-caption text-faint-foreground">暂无专家</p>
          ) : (
            <ul className="max-h-56 space-y-1 overflow-y-auto">
              {(experts ?? []).map((e) => (
                <li
                  key={e.id}
                  className="flex items-center gap-2 rounded border border-border px-2 py-1.5"
                >
                  <span className="min-w-0 flex-1 truncate text-small text-foreground">
                    {e.name}
                    {e.is_default ? (
                      <span className="ml-1 text-caption text-faint-foreground">默认</span>
                    ) : null}
                  </span>
                  <button
                    type="button"
                    onClick={() => startEdit(e)}
                    className="text-muted-foreground transition-colors hover:text-foreground"
                    aria-label={`编辑 ${e.name}`}
                  >
                    <Pencil className="h-3.5 w-3.5" />
                  </button>
                  <button
                    type="button"
                    onClick={() => handleRemove(e.id)}
                    className="text-muted-foreground transition-colors hover:text-destructive"
                    aria-label={`删除 ${e.name}`}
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
      <SkillPickerDialog
        open={skillPickerOpen}
        onClose={() => setSkillPickerOpen(false)}
        skills={skills}
        selected={expertSkillNames}
        onChange={(names) => setSkillsText(names.join(", "))}
      />
    </>
  );
}
