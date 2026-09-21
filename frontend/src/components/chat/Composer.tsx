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
  Loader2,
  Paperclip,
  Send,
  Sparkles,
  Square,
  X,
} from "lucide-react";
import { Button } from "@/components/ui";
import type { ChatFileRef, KnowledgeBaseItem, SkillItem } from "@/lib/hooks";
import type { UiContextMode } from "@/lib/chatTurnMeta";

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
  kbs,
  refKbs,
  setRefKbs,
  contextMode,
  setContextMode,
  pickedIds,
  setPickedIds,
  onOpenPickModal,
  messages,
}: ComposerProps) {
  // 三个下拉的开关状态与 refs：输入区私有，外点关闭/Escape 的 effect 也在这里
  const [skillsOpen, setSkillsOpen] = useState(false);
  const [hoveredSkillId, setHoveredSkillId] = useState<number | null>(null);
  const [kbsOpen, setKbsOpen] = useState(false);
  const [contextOpen, setContextOpen] = useState(false);
  const skillsPickerRef = useRef<HTMLDivElement>(null);
  const kbsPickerRef = useRef<HTMLDivElement>(null);
  const contextPickerRef = useRef<HTMLDivElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    function handlePointerDown(e: PointerEvent) {
      const target = e.target as Node | null;
      if (!target) return;
      if (skillsPickerRef.current && !skillsPickerRef.current.contains(target)) {
        setSkillsOpen(false);
      }
      if (kbsPickerRef.current && !kbsPickerRef.current.contains(target)) {
        setKbsOpen(false);
      }
      if (contextPickerRef.current && !contextPickerRef.current.contains(target)) {
        setContextOpen(false);
      }
    }
    function handleKeyDown(e: KeyboardEvent) {
      if (e.key !== "Escape") return;
      setSkillsOpen(false);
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

  useEffect(() => {
    if (!skillsOpen) setHoveredSkillId(null);
  }, [skillsOpen]);

  const hoveredSkill = hoveredSkillId != null ? (skills ?? []).find((s) => s.id === hoveredSkillId) : undefined;
  const hoveredDesc = hoveredSkill?.description?.trim() || "";

  return (
    <div className="border-t border-border p-4">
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
                <button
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
          <button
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
        <Button
          size="sm"
          variant="ghost"
          className="h-7 gap-1 px-2 text-caption text-muted-foreground"
          onClick={() => fileInputRef.current?.click()}
          disabled={uploading}
        >
          {uploading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Paperclip className="h-3.5 w-3.5" />}
          附件
        </Button>
        {/* 引用 skills：下拉多选 */}
        <div ref={skillsPickerRef} className="relative">
          <button
            type="button"
            aria-expanded={skillsOpen}
            onClick={() => {
              setSkillsOpen((open) => !open);
              setKbsOpen(false);
              setContextOpen(false);
            }}
            className="flex h-7 items-center gap-1 rounded px-2 text-caption text-muted-foreground transition-colors hover:bg-muted/60"
          >
            <Sparkles className="h-3.5 w-3.5" /> 技能{refSkills.length ? ` (${refSkills.length})` : ""}
          </button>
          {skillsOpen && (
            <div className="absolute bottom-full z-20 mb-1">
              <div className="max-h-60 w-56 overflow-y-auto rounded-md border border-border bg-popover p-1 text-popover-foreground shadow-lg">
                {(skills ?? []).length === 0 ? (
                  <div className="px-2 py-1.5 text-caption text-faint-foreground">暂无已安装技能</div>
                ) : (
                  (skills ?? []).map((s) => {
                    const checked = refSkills.includes(s.name);
                    return (
                      <label
                        key={s.id}
                        className="flex cursor-pointer items-center gap-2 rounded px-2 py-1 hover:bg-muted/60"
                        onMouseEnter={() => setHoveredSkillId(s.id)}
                        onMouseLeave={() =>
                          setHoveredSkillId((id) => (id === s.id ? null : id))
                        }
                      >
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={() =>
                            setRefSkills((prev) =>
                              checked ? prev.filter((x) => x !== s.name) : [...prev, s.name]
                            )
                          }
                          className="accent-foreground"
                        />
                        <span className="truncate text-small text-foreground">{s.name}</span>
                      </label>
                    );
                  })
                )}
              </div>
              {hoveredSkill ? (
                <div
                  role="tooltip"
                  data-surface="overlay"
                  className="pointer-events-none absolute left-full top-0 z-30 ml-2 w-64 rounded-md border border-border bg-popover px-3 py-2 text-small text-popover-foreground shadow-lg"
                >
                  <p className="font-medium text-foreground">{hoveredSkill.name}</p>
                  {hoveredDesc ? (
                    <p className="mt-1 whitespace-pre-wrap text-caption text-muted-foreground">{hoveredDesc}</p>
                  ) : null}
                </div>
              ) : null}
            </div>
          )}
        </div>
        {/* 结合历史：仅本次 / 自选 */}
        <div ref={contextPickerRef} className="relative">
          <button
            type="button"
            aria-expanded={contextOpen}
            onClick={() => {
              setContextOpen((open) => !open);
              setSkillsOpen(false);
              setKbsOpen(false);
            }}
            className={
              "flex h-7 items-center gap-1 rounded px-2 text-caption transition-colors hover:bg-muted/60 " +
              (contextMode === "none" ? "text-muted-foreground" : "text-accent")
            }
            title="控制本轮对话结合哪些历史内容"
          >
            <History className="h-3.5 w-3.5" />
            {contextMode === "none"
              ? "仅本次"
              : `已选 ${pickedIds.length} 条`}
          </button>
          {contextOpen && (
            <div className="absolute bottom-full z-20 mb-1 w-56 rounded-md border border-border bg-popover p-1 text-popover-foreground shadow-lg">
              <button
                type="button"
                onClick={() => {
                  setContextMode("none");
                  setPickedIds([]);
                  setContextOpen(false);
                }}
                className="block w-full rounded px-2 py-1.5 text-left text-small text-foreground hover:bg-muted/60"
              >
                仅本次
                <span className="block text-caption text-faint-foreground">不结合任何历史，独立回答</span>
              </button>
              <button
                type="button"
                onClick={() => {
                  onOpenPickModal();
                  setContextOpen(false);
                }}
                className="block w-full rounded px-2 py-1.5 text-left text-small text-foreground hover:bg-muted/60"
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
          <button
            type="button"
            aria-expanded={kbsOpen}
            onClick={() => {
              setKbsOpen((open) => !open);
              setSkillsOpen(false);
              setContextOpen(false);
            }}
            className="flex h-7 items-center gap-1 rounded px-2 text-caption text-muted-foreground transition-colors hover:bg-muted/60"
          >
            <BookOpen className="h-3.5 w-3.5" /> 知识库{refKbs.length ? ` (${refKbs.length})` : ""}
          </button>
          {kbsOpen && (
            <div className="absolute bottom-full z-20 mb-1 max-h-60 w-56 overflow-y-auto rounded-md border border-border bg-popover p-1 text-popover-foreground shadow-lg">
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
            <button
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
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              onSend();
            }
          }}
          rows={1}
          placeholder="输入消息,Enter 发送,Shift+Enter 换行（可为空，仅发附件）"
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
    </div>
  );
}
