"use client";

import { useState, useEffect, useRef } from "react";
import useSWR from "swr";
import { Send, Plus, Trash2, MessageSquare, Bot, User, Loader2, Sparkles, Square, Paperclip, X, BookOpen, FileText } from "lucide-react";
import { fetcher } from "@/lib/swr";
import { Button } from "@/components/ui";
import {
  useChatSessions,
  sendChat,
  sendChatStream,
  deleteChatSession,
  useLLMConfigs,
  useSkills,
  useKnowledgeBases,
  uploadChatFile,
  type ChatMsg,
  type ChatFileRef,
} from "@/lib/hooks";

const MAX_UPLOAD_MB = 100;

/** 把消息正文按 ``` 围栏代码块拆成段（text/code），就地轻量格式化查看。 */
function renderContent(content: string) {
  const parts: { code: boolean; text: string; lang?: string }[] = [];
  const re = /```(\w+)?\n([\s\S]*?)```/g;
  let last = 0;
  let m: RegExpExecArray | null;
  while ((m = re.exec(content)) !== null) {
    if (m.index > last) parts.push({ code: false, text: content.slice(last, m.index) });
    parts.push({ code: true, text: m[2], lang: m[1] });
    last = re.lastIndex;
  }
  if (last < content.length) parts.push({ code: false, text: content.slice(last) });
  if (parts.length === 0) parts.push({ code: false, text: content });
  return parts;
}

function CodeBlock({ code, lang }: { code: string; lang?: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="my-1.5 overflow-hidden rounded-md border border-border bg-background/60">
      <div className="flex items-center justify-between border-b border-border px-2.5 py-1">
        <span className="font-mono text-caption text-muted-foreground">{lang || "code"}</span>
        <button
          onClick={() => {
            void navigator.clipboard?.writeText(code);
            setCopied(true);
            setTimeout(() => setCopied(false), 1200);
          }}
          className="text-caption text-muted-foreground transition-colors hover:text-foreground"
        >
          {copied ? "已复制" : "复制"}
        </button>
      </div>
      <pre className="overflow-x-auto px-3 py-2 text-small leading-relaxed">
        <code className="font-mono">{code.replace(/\n$/, "")}</code>
      </pre>
    </div>
  );
}

/** AI 对话 —— 编辑式墨色:无渐变;user 气泡墨、assistant 气泡 muted;会话列表横向 chip(<lg)/侧栏(lg+)。 */
export default function AIChatPage() {
  const { data: sessions, mutate: mutateSessions } = useChatSessions();
  const { data: llmConfigs } = useLLMConfigs();
  const [activeSession, setActiveSession] = useState<number | null>(null);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [streamText, setStreamText] = useState("");
  const abortRef = useRef<AbortController | null>(null);
  const scrollRef = useRef<HTMLDivElement>(null);

  const { data: messages, mutate: mutateMessages } = useSWR<ChatMsg[]>(
    activeSession ? `/ai/sessions/${activeSession}/messages` : null,
    fetcher
  );

  // 引用 skills / 知识库 数据（可多选挂到下一次发送）
  const { data: skills } = useSkills();
  const { data: kbs } = useKnowledgeBases();
  const [refSkills, setRefSkills] = useState<string[]>([]);
  const [refKbs, setRefKbs] = useState<number[]>([]);
  // 已上传待发附件
  const [files, setFiles] = useState<ChatFileRef[]>([]);
  const [uploading, setUploading] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);

  async function handleAddFile(file: File) {
    if (file.size > MAX_UPLOAD_MB * 1024 * 1024) {
      alert(`文件超过限制（最大 ${MAX_UPLOAD_MB}MB）`);
      return;
    }
    setUploading(true);
    try {
      const ref = await uploadChatFile(file);
      setFiles((prev) => [...prev, ref]);
    } catch (e) {
      alert("上传失败：" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setUploading(false);
    }
  }

  useEffect(() => {
    if (activeSession === null && sessions && sessions.length > 0) {
      setActiveSession(sessions[0].id);
    }
  }, [sessions, activeSession]);

  useEffect(() => {
    scrollRef.current?.scrollTo({ top: scrollRef.current.scrollHeight, behavior: "smooth" });
  }, [messages, sending]);

  async function handleSend() {
    const content = input.trim();
    if ((!content && files.length === 0) || sending) return;
    setInput("");
    setSending(true);
    setStreamText("");
    // 发送时把已上传附件、引用 skills/kb 一并发出
    const pendingFiles = files;
    const pendingSkills = refSkills;
    const pendingKbs = refKbs;

    const finish = async (sid?: number) => {
      setStreamText("");
      setSending(false);
      abortRef.current = null;
      if (sid && sid !== activeSession) setActiveSession(sid);
      await mutateSessions();
      await mutateMessages();
    };

    try {
      let gotToken = false;
      abortRef.current = await sendChatStream(
        {
          session_id: activeSession ?? undefined,
          content: content || "(见附件)",
          ref_skills: pendingSkills,
          ref_kbs: pendingKbs,
          files: pendingFiles,
        },
        {
          onMeta: (m) => {
            if (m.session_id && !activeSession) setActiveSession(m.session_id);
          },
          onToken: (t) => {
            gotToken = true;
            setStreamText((prev) => prev + t);
          },
          onError: async (e) => {
            // 流式通道异常：回退非流式拿完整回复
            if (!gotToken) {
              try {
                const res = await sendChat({
                  session_id: activeSession ?? undefined,
                  content,
                });
                setStreamText(res.reply);
              } catch {
                alert("发送失败：" + e);
              }
            }
            await finish(activeSession ?? undefined);
          },
          onDone: () => finish(activeSession ?? undefined),
        }
      );
      // 发送成功，清空附件与引用（一个回合只绑定一次）
      setFiles([]);
      setRefSkills([]);
      setRefKbs([]);
    } catch (e) {
      alert("发送失败：" + (e instanceof Error ? e.message : "未知错误"));
      await finish();
    }
  }

  function handleStop() {
    abortRef.current?.abort();
    abortRef.current = null;
    setSending(false);
    setStreamText("");
  }

  async function handleNewSession() {
    setActiveSession(null);
    await mutateMessages(undefined, false);
  }

  async function handleDeleteSession(id: number, e: React.MouseEvent) {
    e.stopPropagation();
    if (!confirm("删除该会话？")) return;
    await deleteChatSession(id);
    if (activeSession === id) setActiveSession(null);
    await mutateSessions();
  }

  const hasKey = llmConfigs?.some((c) => c.has_key && c.enabled);

  return (
    <div className="flex flex-col gap-4 lg:flex-row lg:h-[calc(100vh-7rem)]">
      {/* 会话：<lg 横向 chip scroller;lg+ 侧栏 */}
      <aside className="lg:w-64 lg:shrink-0 lg:flex lg:flex-col">
        {/* <lg chip 行 */}
        <div className="flex items-center gap-2 lg:hidden">
          <Button size="sm" onClick={handleNewSession}>
            <Plus className="h-3.5 w-3.5" /> 新建
          </Button>
          <div className="scrollbar-none flex flex-1 gap-2 overflow-x-auto pb-1">
            {(sessions ?? []).map((s) => (
              <button
                key={s.id}
                onClick={() => setActiveSession(s.id)}
                className={
                  "shrink-0 rounded-full border px-3 py-1.5 text-small transition-colors " +
                  (activeSession === s.id
                    ? "border-foreground bg-foreground text-background"
                    : "border-border text-muted-foreground hover:bg-muted/60")
                }
              >
                {s.title}
              </button>
            ))}
          </div>
        </div>

        {/* lg+ 完整侧栏 */}
        <div className="hidden flex-1 flex-col rounded-lg border border-border bg-card lg:flex">
          <div className="p-3">
            <Button className="w-full" onClick={handleNewSession}>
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
                  onClick={() => setActiveSession(s.id)}
                  className={
                    "group flex cursor-pointer items-center gap-2.5 rounded-md px-2.5 py-2 text-small transition-colors " +
                    (activeSession === s.id
                      ? "bg-muted font-medium text-foreground"
                      : "text-muted-foreground hover:bg-muted/60")
                  }
                >
                  <MessageSquare className="h-4 w-4 shrink-0 text-faint-foreground" />
                  <span className="flex-1 truncate">{s.title}</span>
                  <button
                    onClick={(e) => handleDeleteSession(s.id, e)}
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

      {/* 对话区 */}
      <div className="flex min-h-[60vh] flex-1 flex-col rounded-lg border border-border bg-card lg:min-h-0">
        {/* 顶栏 */}
        <div className="flex items-center justify-between border-b border-border px-5 py-3">
          <div className="flex items-center gap-3">
            <div className="flex h-8 w-8 items-center justify-center rounded-md bg-foreground text-background">
              <Sparkles className="h-4 w-4" />
            </div>
            <div className="leading-tight">
              <div className="text-small font-semibold text-foreground">AI 测试助手</div>
              <div className="text-caption text-muted-foreground">
                {hasKey ? "已接入大模型" : "未配置 API Key(本地降级模式)"}
              </div>
            </div>
            {!hasKey && (
              <span className="ml-1 inline-flex h-1.5 w-1.5 rounded-full bg-vermilion" />
            )}
          </div>
        </div>

        {/* 消息 */}
        <div ref={scrollRef} className="flex-1 space-y-4 overflow-y-auto p-5">
          {!messages || messages.length === 0 ? (
            <div className="flex h-full flex-col items-center justify-center text-center text-muted-foreground">
              <Bot className="mb-3 h-12 w-12 text-faint-foreground" />
              <p className="text-body">我是 AI 测试助手,可以帮你设计测试用例、分析接口、编写断言。</p>
              <p className="mt-1 text-small text-faint-foreground">在下方输入你的问题开始对话</p>
            </div>
          ) : (
            messages.map((m) => (
              <div
                key={m.id}
                className={"flex gap-3 " + (m.role === "user" ? "flex-row-reverse" : "")}
              >
                <div
                  className={
                    "flex h-8 w-8 shrink-0 items-center justify-center rounded-md " +
                    (m.role === "user" ? "bg-foreground text-background" : "bg-muted text-foreground")
                  }
                >
                  {m.role === "user" ? <User className="h-4 w-4" /> : <Bot className="h-4 w-4" />}
                </div>
                <div
                  className={
                    /* 对话气泡保留 rounded-2xl 软丸,与全站 rounded-lg 不同——可读性优先,本页例外 */
                    "max-w-[75%] rounded-2xl px-4 py-2.5 text-small leading-relaxed " +
                    (m.role === "user" ? "bg-foreground text-background" : "bg-muted text-foreground")
                  }
                >
                  {/* 已上传附件 chips（来自用户消息 meta.files） */}
                  {m.meta?.files && m.meta.files.length > 0 && (
                    <div className="mb-1.5 flex flex-wrap gap-1.5">
                      {m.meta.files.map((f, i) => (
                        <a
                          key={i}
                          href={f.url}
                          target="_blank"
                          rel="noreferrer"
                          className="inline-flex items-center gap-1 rounded bg-background/15 px-2 py-0.5 text-caption transition-colors hover:bg-background/25"
                        >
                          <FileText className="h-3 w-3" /> {f.name}
                        </a>
                      ))}
                    </div>
                  )}
                  {renderContent(m.content).map((p, i) =>
                    p.code ? (
                      <CodeBlock key={i} code={p.text} lang={p.lang} />
                    ) : (
                      <span key={i} className="whitespace-pre-wrap">
                        {p.text}
                      </span>
                    )
                  )}
                </div>
              </div>
            ))
          )}
          {sending && (
            <div className="flex gap-3">
              <div className="flex h-8 w-8 items-center justify-center rounded-md bg-muted text-foreground">
                <Bot className="h-4 w-4" />
              </div>
              {streamText ? (
                <div className="max-w-[75%] whitespace-pre-wrap rounded-2xl bg-muted px-4 py-2.5 text-small leading-relaxed text-foreground">
                  {streamText}
                  <span className="ml-0.5 inline-block h-3.5 w-1.5 translate-y-0.5 animate-pulse rounded-sm bg-foreground/60" />
                </div>
              ) : (
                <div className="flex items-center gap-2 rounded-2xl bg-muted px-4 py-2.5 text-small text-faint-foreground">
                  <Loader2 className="h-4 w-4 animate-spin" /> 思考中…
                </div>
              )}
            </div>
          )}
        </div>

        {/* 输入 */}
        <div className="border-t border-border p-4">
          {/* 附件 + 引用 skills / 知识库 toolbar */}
          <div className="mb-2 flex flex-wrap items-center gap-2">
            <input
              ref={fileInputRef}
              type="file"
              multiple
              className="hidden"
              onChange={(e) => {
                const list = Array.from(e.target.files ?? []);
                list.forEach((f) => handleAddFile(f));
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
            <details className="group relative">
              <summary className="flex h-7 cursor-pointer list-none items-center gap-1 rounded px-2 text-caption text-muted-foreground transition-colors hover:bg-muted/60">
                <Sparkles className="h-3.5 w-3.5" /> 技能{refSkills.length ? ` (${refSkills.length})` : ""}
              </summary>
              <div className="absolute z-20 mt-1 max-h-60 w-56 overflow-y-auto rounded-md border border-border bg-card p-1 shadow-lg">
                {(skills ?? []).length === 0 ? (
                  <div className="px-2 py-1.5 text-caption text-faint-foreground">暂无已安装技能</div>
                ) : (
                  (skills ?? []).map((s) => {
                    const checked = refSkills.includes(s.name);
                    return (
                      <label key={s.id} className="flex cursor-pointer items-center gap-2 rounded px-2 py-1 hover:bg-muted/60">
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
            </details>
            {/* 引用知识库：下拉多选 */}
            <details className="group relative">
              <summary className="flex h-7 cursor-pointer list-none items-center gap-1 rounded px-2 text-caption text-muted-foreground transition-colors hover:bg-muted/60">
                <BookOpen className="h-3.5 w-3.5" /> 知识库{refKbs.length ? ` (${refKbs.length})` : ""}
              </summary>
              <div className="absolute z-20 mt-1 max-h-60 w-56 overflow-y-auto rounded-md border border-border bg-card p-1 shadow-lg">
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
            </details>
            {/* 已附附件 chips */}
            {files.map((f, i) => (
              <span
                key={i}
                className="inline-flex items-center gap-1 rounded bg-muted px-2 py-0.5 text-caption text-muted-foreground"
              >
                <FileText className="h-3 w-3" /> {f.name}
                <button
                  onClick={() => setFiles((prev) => prev.filter((_, idx) => idx !== i))}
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
                  handleSend();
                }
              }}
              rows={1}
              placeholder="输入消息,Enter 发送,Shift+Enter 换行（可为空，仅发附件）"
              className="max-h-32 flex-1 resize-none bg-transparent px-2 py-1.5 text-body outline-none placeholder:text-faint-foreground"
            />
            {sending ? (
              <Button onClick={handleStop} variant="ghost" className="h-9 w-9 p-0" aria-label="停止">
                <Square className="h-4 w-4" />
              </Button>
            ) : (
              <Button
                onClick={handleSend}
                disabled={!input.trim() && files.length === 0}
                className="h-9 w-9 p-0"
              >
                <Send className="h-4 w-4" />
              </Button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
