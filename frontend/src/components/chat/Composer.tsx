"use client";

/**
 * AI 对话输入区：附件 + 技能/结合历史/知识库三个下拉 + 已选 chips + 文本框 + 发送/停止。
 *
 * 从 chat 页面抽离。三个下拉的开关状态、refs 与"点外面关闭"的 effect 都内聚在这里
 * （互斥关系是输入区的私有语义）；被勾选的数据（refSkills/refKbs/pickedIds）由父层
 * 持有，受控传入。
 */
import { useEffect, useRef, useState } from "react";
import {
  BookOpen,
  FileText,
  History,
  ListTodo,
  Loader2,
  Paperclip,
  Send,
  Sparkles,
  Square,
  X,
} from "lucide-react";
import { Button } from "@/components/ui";
import { SkillPickerDialog } from "@/components/SkillPickerDialog";
import type { ChatFileRef, KnowledgeBaseItem, McpAvailableItem, SkillItem } from "@/lib/hooks";
import type { UiContextMode } from "@/lib/chatTurnMeta";
import { usePromptHistory } from "./usePromptHistory";
import { McpPicker } from "./McpPicker";
import { PromptPresetPicker } from "./PromptPresetPicker";
import { ExpertPicker } from "./ExpertPicker";

export type ContextMode = UiContextMode;

export interface ComposerProps {
  input: string;
  setInput: (v: string) => void;
  sending: boolean;
  stopping: boolean;
  onSend: () => void;
  onStop: () => void;
  /** 附件 */
  files: ChatFileRef[];
  uploading: boolean;
  onAddFiles: (files: File[]) => void;
  onRemoveFile: (index: number) => void;
  /** 技能 / 知识库（受控勾选） */
  skills: SkillItem[] | undefined;
  refSkills: string[];
  setRefSkills: React.Dispatch<React.SetStateAction<string[]>>;
  skillInputs: Record<number, Record<string, string>>;
  setSkillInputs: React.Dispatch<React.SetStateAction<Record<number, Record<string, string>>>>;
  kbs: KnowledgeBaseItem[] | undefined;
  refKbs: number[];
  setRefKbs: React.Dispatch<React.SetStateAction<number[]>>;
  /** 结合历史（受控） */
  contextMode: ContextMode;
  setContextMode: (m: ContextMode) => void;
  pickedIds: number[];
  setPickedIds: React.Dispatch<React.SetStateAction<number[]>>;
  /** 自选历史回复：点"自选…"时回调父层开弹框 */
  onOpenPickModal: () => void;
  /** 会话消息（取 chips 摘要用） */
  messages: Array<{ id: number; content: string }> | undefined;
  /** 当前会话内的用户输入历史（按时间正序）。 */
  promptHistory: string[];
  historyScope: number | "new";
  mcpServers: McpAvailableItem[] | undefined;
  selectedMcpServers: number[];
  setSelectedMcpServers: (ids: number[]) => void;
  presetPromptId: number | null;
  setPresetPromptId: (id: number | null) => void;
  /** 领域专家（受控单选） */
  expertId: number | null;
  setExpertId: (id: number | null) => void;
  /** 任务模式：发送即创建后台任务，走计划/执行面板 */
  taskMode: boolean;
  onTaskModeChange: (v: boolean) => void;
}

export function Composer({
  input,
  setInput,
  sending,
  stopping,
  onSend,
  onStop,
  files,
  uploading,
  onAddFiles,
  onRemoveFile,
  skills,
  refSkills,
  setRefSkills,
  skillInputs,
  setSkillInputs,
  kbs,
  refKbs,
  setRefKbs,
  contextMode,
  setContextMode,
  pickedIds,
  setPickedIds,
  onOpenPickModal,
  messages,
  promptHistory,
  historyScope,
  mcpServers,
  selectedMcpServers,
  setSelectedMcpServers,
  presetPromptId,
  setPresetPromptId,
  expertId,
  setExpertId,
  taskMode,
  onTaskModeChange,
}: ComposerProps) {
  // 输入区选择器状态，Skills 使用独立弹框以容纳搜索和长列表。
  const [skillsOpen, setSkillsOpen] = useState(false);
  const [kbsOpen, setKbsOpen] = useState(false);
  const [contextOpen, setContextOpen] = useState(false);
  const kbsPickerRef = useRef<HTMLDivElement>(null);
  const contextPickerRef = useRef<HTMLDivElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const { leaveHistory, onHistoryKeyDown } = usePromptHistory(
    promptHistory,
    historyScope,
    setInput
  );

  useEffect(() => {
    function handlePointerDown(e: PointerEvent) {
      const target = e.target as Node | null;
      if (!target) return;
      if (kbsPickerRef.current && !kbsPickerRef.current.contains(target)) {
        setKbsOpen(false);
      }
      if (contextPickerRef.current && !contextPickerRef.current.contains(target)) {
        setContextOpen(false);
      }
    }
    function handleKeyDown(e: KeyboardEvent) {
      if (e.key !== "Escape") return;
      setKbsOpen(false);
      setContextOpen(false);
    }
    document.addEventListener("pointerdown", handlePointerDown);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("pointerdown", handlePointerDown);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, []);

  return (
    <div className="border-t border-border bg-card px-4 py-3 sm:px-5">
      {/* 已选的历史回复 chips（自选结合模式）：x 即删，全删回仅本次 */}
      {contextMode === "pick" && pickedIds.length > 0 && (
        <div className="mb-2 flex flex-wrap items-center gap-1.5">
          <span className="text-caption text-muted-foreground">将结合：</span>
          {pickedIds.map((id) => {
            const msg = (messages ?? []).find((m) => m.id === id);
            const excerpt =
              msg?.content.split("\n").find((l) => l.trim())?.slice(0, 24) ?? `回复 #${id}`;
            return (
              <span
                key={id}
                className="inline-flex max-w-[16rem] items-center gap-1 rounded-full border border-accent/40 bg-accent/10 px-2 py-0.5 text-caption text-foreground"
              >
                <span className="truncate">{excerpt}</span>
                <button data-ui-control="button"
                  onClick={() => {
                    const next = pickedIds.filter((x) => x !== id);
                    setPickedIds(next);
                    if (next.length === 0) setContextMode("none");
                  }}
                  className="text-muted-foreground transition-colors hover:text-foreground"
                  aria-label="移除该回复"
                >
                  <X className="h-3 w-3" />
                </button>
              </span>
            );
          })}
          <button data-ui-control="button"
            onClick={() => {
              setPickedIds([]);
              setContextMode("none");
            }}
            className="text-caption text-muted-foreground underline-offset-2 hover:underline"
          >
            清空
          </button>
        </div>
      )}
      {/* 附件 + 引用 skills / 结合历史 / 知识库 toolbar */}
      <div className="mb-2 flex flex-wrap items-center gap-2">
        <input
          ref={fileInputRef}
          type="file"
          multiple
          className="hidden"
          onChange={(e) => {
            const list = Array.from(e.target.files ?? []);
            onAddFiles(list);
            if (fileInputRef.current) fileInputRef.current.value = "";
          }}
        />
        <button data-ui-control="button"
          type="button"
          className="flex h-7 items-center gap-1 rounded-md border border-border bg-muted/40 px-2 text-caption text-muted-foreground transition-colors hover:bg-muted hover:text-foreground disabled:pointer-events-none disabled:opacity-40"
          onClick={() => fileInputRef.current?.click()}
          disabled={uploading}
        >
          {uploading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Paperclip className="h-3.5 w-3.5" />}
          附件
        </button>
        <button data-ui-control="button" type="button" aria-haspopup="dialog" aria-expanded={skillsOpen} onClick={() => {
          setSkillsOpen(true);
          setKbsOpen(false);
          setContextOpen(false);
        }} className="flex h-7 items-center gap-1 rounded-md border border-border bg-muted/40 px-2 text-caption text-muted-foreground transition-colors hover:bg-muted hover:text-foreground">
          <Sparkles className="h-3.5 w-3.5" /> 引用技能{refSkills.length ? ` · ${refSkills.length}` : ""}
        </button>
        <McpPicker
          servers={mcpServers}
          selected={selectedMcpServers}
          onChange={setSelectedMcpServers}
        />
        <PromptPresetPicker value={presetPromptId} onChange={setPresetPromptId} />
        <ExpertPicker value={expertId} onChange={setExpertId} />
        <button data-ui-control="button"
          type="button"
          aria-pressed={taskMode}
          onClick={() => onTaskModeChange(!taskMode)}
          className={
            "flex h-7 items-center gap-1 rounded-md border px-2 text-caption transition-colors " +
            (taskMode
              ? "border-primary/30 bg-primary/10 text-primary hover:bg-primary/15"
              : "border-border bg-muted/40 text-muted-foreground hover:bg-muted hover:text-foreground")
          }
          title="任务模式：发送后 AI 自主拆解计划并逐步执行，完成后给出可验收结果"
        >
          <ListTodo className="h-3.5 w-3.5" /> 任务
        </button>
        {/* 结合历史：自动 / 仅本次 / 自选 */}
        <div ref={contextPickerRef} className="relative">
          <button data-ui-control="button"
            type="button"
            aria-expanded={contextOpen}
            onClick={() => {
              setContextOpen((open) => !open);
              setSkillsOpen(false);
              setKbsOpen(false);
            }}
            className={
              "flex h-7 items-center gap-1 rounded-md border px-2 text-caption transition-colors " +
              (contextMode === "none"
                ? "border-border bg-muted/40 text-muted-foreground hover:bg-muted hover:text-foreground"
                : "border-primary/30 bg-primary/10 text-primary hover:bg-primary/15")
            }
            title="控制本轮对话结合哪些历史内容"
          >
            <History className="h-3.5 w-3.5" />
            {contextMode === "none"
              ? "仅本次"
              : contextMode === "auto"
                ? "自动"
                : `已选 ${pickedIds.length} 条`}
          </button>
          {contextOpen && (
            <div data-surface="overlay" className="absolute bottom-full z-20 mb-1 w-56 rounded-md border border-border bg-popover p-1 text-popover-foreground shadow-lg">
              <button data-ui-control="button"
                type="button"
                onClick={() => {
                  setContextMode("auto");
                  setPickedIds([]);
                  setContextOpen(false);
                }}
                className={"block w-full rounded px-2 py-1.5 text-left text-small " + (contextMode === "auto" ? "bg-primary/10 text-primary" : "text-foreground hover:bg-muted/60")}
              >
                自动
                <span className="block text-caption text-faint-foreground">自动结合最近 20 条历史</span>
              </button>
              <button data-ui-control="button"
                type="button"
                onClick={() => {
                  setContextMode("none");
                  setPickedIds([]);
                  setContextOpen(false);
                }}
                className={"block w-full rounded px-2 py-1.5 text-left text-small " + (contextMode === "none" ? "bg-primary/10 text-primary" : "text-foreground hover:bg-muted/60")}
              >
                仅本次
                <span className="block text-caption text-faint-foreground">不结合任何历史，独立回答</span>
              </button>
              <button data-ui-control="button"
                type="button"
                onClick={() => {
                  onOpenPickModal();
                  setContextOpen(false);
                }}
                className={"block w-full rounded px-2 py-1.5 text-left text-small " + (contextMode === "pick" ? "bg-primary/10 text-primary" : "text-foreground hover:bg-muted/60")}
              >
                自选历史回复…
                <span className="block text-caption text-faint-foreground">
                  勾选要结合的 AI 回复（可多选），生成时参考它们
                </span>
              </button>
            </div>
          )}
        </div>
        {/* 引用知识库：下拉多选 */}
        <div ref={kbsPickerRef} className="relative">
          <button data-ui-control="button"
            type="button"
            aria-expanded={kbsOpen}
            onClick={() => {
              setKbsOpen((open) => !open);
              setSkillsOpen(false);
              setContextOpen(false);
            }}
            className="flex h-7 items-center gap-1 rounded-md border border-border bg-muted/40 px-2 text-caption text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
          >
            <BookOpen className="h-3.5 w-3.5" /> 知识库{refKbs.length ? ` (${refKbs.length})` : ""}
          </button>
          {kbsOpen && (
            <div data-surface="overlay" className="absolute bottom-full z-20 mb-1 max-h-60 w-56 overflow-y-auto rounded-md border border-border bg-popover p-1 text-popover-foreground shadow-lg">
              {(kbs ?? []).length === 0 ? (
                <div className="px-2 py-1.5 text-caption text-faint-foreground">暂无知识库</div>
              ) : (
                (kbs ?? []).map((kb) => {
                  const checked = refKbs.includes(kb.id);
                  return (
                    <label key={kb.id} className="flex cursor-pointer items-center gap-2 rounded px-2 py-1 hover:bg-muted/60">
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={() =>
                          setRefKbs((prev) =>
                            checked ? prev.filter((x) => x !== kb.id) : [...prev, kb.id]
                          )
                        }
                        className="accent-foreground"
                      />
                      <span className="truncate text-small text-foreground">{kb.name}</span>
                    </label>
                  );
                })
              )}
            </div>
          )}
        </div>
        {/* 已附附件 chips */}
        {files.map((f, i) => (
          <span
            key={i}
            className="inline-flex items-center gap-1 rounded bg-muted px-2 py-0.5 text-caption text-muted-foreground"
          >
            <FileText className="h-3 w-3" /> {f.name}
            <button data-ui-control="button"
              onClick={() => onRemoveFile(i)}
              className="transition-colors hover:text-destructive"
              aria-label="移除附件"
            >
              <X className="h-3 w-3" />
            </button>
          </span>
        ))}
      </div>

      <div className="flex items-end gap-2 rounded-lg border border-input bg-muted/40 p-2 transition-colors focus-within:border-ring focus-within:bg-card focus-within:ring-2 focus-within:ring-ring/20">
        <textarea
          value={input}
          onChange={(e) => {
            leaveHistory(e.target.value);
            setInput(e.target.value);
          }}
          onKeyDown={(e) => {
            onHistoryKeyDown(e);
            if (e.defaultPrevented) return;
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              onSend();
            }
          }}
          rows={1}
          placeholder="输入消息…"
          className="max-h-32 flex-1 resize-none bg-transparent px-2 py-1.5 text-body outline-none placeholder:text-faint-foreground"
        />
        {sending ? (
          <Button
            onClick={onStop}
            variant="ghost"
            className="h-9 w-9 p-0"
            aria-label="停止"
            disabled={stopping}
          >
            {stopping ? <Loader2 className="h-4 w-4 animate-spin" /> : <Square className="h-4 w-4" />}
          </Button>
        ) : (
          <Button
            onClick={onSend}
            disabled={!input.trim() && files.length === 0}
            className="h-9 w-9 p-0"
            aria-label="发送"
          >
            <Send className="h-4 w-4" />
          </Button>
        )}
      </div>
      <SkillPickerDialog open={skillsOpen} onClose={() => setSkillsOpen(false)} skills={skills}
        selected={refSkills} onChange={setRefSkills} skillInputs={skillInputs} setSkillInputs={setSkillInputs} />
    </div>
  );
}
