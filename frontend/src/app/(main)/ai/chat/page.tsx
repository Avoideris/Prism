"use client";

import { useState, useEffect, useRef } from "react";
import useSWR, { mutate as mutateCache } from "swr";
import { AlertTriangle, CheckCircle2, Send, Plus, Trash2, MessageSquare, Bot, User, Loader2, Sparkles, Square, Paperclip, X, BookOpen, FileText, RefreshCw, XCircle } from "lucide-react";
import { fetcher } from "@/lib/swr";
import { Button, Select } from "@/components/ui";
import {
  useChatSessions,
  sendChatStream,
  deleteChatSession,
  resetChatGeneration,
  useLLMConfigs,
  useSkills,
  useKnowledgeBases,
  uploadChatFile,
  type ChatMsg,
  type ChatFileRef,
  type ChatStreamDiag,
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

type PendingChatMessage = {
  sessionId: number | null;
  message: ChatMsg;
  baselineUserCount: number;
};

/** AI 对话 —— 编辑式墨色:无渐变;user 气泡墨、assistant 气泡 muted;会话列表横向 chip(<lg)/侧栏(lg+)。 */
export default function AIChatPage() {
  const { data: sessions, mutate: mutateSessions } = useChatSessions();
  const { data: llmConfigs } = useLLMConfigs();
  const [activeSession, setActiveSession] = useState<number | null>(null);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [selectedLLM, setSelectedLLM] = useState<number | null>(null);
  const [statusNow, setStatusNow] = useState(() => Date.now());
  const [streamText, setStreamText] = useState("");
  // 本次流式的收尾诊断（谁连上了、试了几个、多少字），切会话时清掉
  const [lastDiag, setLastDiag] = useState<ChatStreamDiag | null>(null);
  const [resetting, setResetting] = useState(false);
  const abortRef = useRef<AbortController | null>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const sessionInitializedRef = useRef(false);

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
  const [skillsOpen, setSkillsOpen] = useState(false);
  const [kbsOpen, setKbsOpen] = useState(false);
  const skillsPickerRef = useRef<HTMLDivElement>(null);
  const kbsPickerRef = useRef<HTMLDivElement>(null);
  const [optimisticMessages, setOptimisticMessages] = useState<PendingChatMessage[]>([]);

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
    if (!sessions || sessionInitializedRef.current) return;
    sessionInitializedRef.current = true;
    if (activeSession === null && sessions.length > 0) {
      setActiveSession(sessions[0].id);
    }
  }, [sessions, activeSession]);

  useEffect(() => {
    const timer = window.setInterval(() => setStatusNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => {
    scrollRef.current?.scrollTo({ top: scrollRef.current.scrollHeight, behavior: "smooth" });
  }, [messages, optimisticMessages, streamText, sending]);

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
    }

    function handleKeyDown(e: KeyboardEvent) {
      if (e.key !== "Escape") return;
      setSkillsOpen(false);
      setKbsOpen(false);
    }

    document.addEventListener("pointerdown", handlePointerDown);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("pointerdown", handlePointerDown);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, []);

  async function handleSend() {
    const content = input.trim();
    if ((!content && files.length === 0) || sending) return;
    const messageContent = content || "(见附件)";
    const pendingFiles = files;
    const pendingSkills = refSkills;
    const pendingKbs = refKbs;
    let responseSessionId = activeSession;
    let finished = false;
    const optimisticId = -Date.now();

    setOptimisticMessages((current) => [
      ...current,
      {
        sessionId: activeSession,
        baselineUserCount: activeSession
          ? (messages ?? []).filter((m) => m.role === "user").length
          : 0,
        message: {
          id: optimisticId,
          role: "user",
          content: messageContent,
          llm_config_id: selectedLLM ?? undefined,
          attachments: [],
          meta: {
            files: pendingFiles.map((file) => ({
              name: file.name,
              url: file.url,
              size: file.size,
              ...(file.content_type ? { content_type: file.content_type } : {}),
            })),
            kb: pendingKbs,
            skills: pendingSkills,
          },
          created_at: new Date().toISOString(),
        },
      },
    ]);
    setInput("");
    setSending(true);
    setStreamText("");

    const finish = async (sid = responseSessionId) => {
      if (finished) return;
      finished = true;
      setStreamText("");
      setSending(false);
      abortRef.current = null;
      if (sid && sid !== activeSession) setActiveSession(sid);
      try {
        await mutateSessions();
        if (sid) {
          const key = `/ai/sessions/${sid}/messages`;
          const refreshed = (await fetcher(key)) as ChatMsg[];
          await mutateCache(key, refreshed, false);
          const userCount = refreshed.filter((m) => m.role === "user").length;
          setOptimisticMessages((current) =>
            current.filter((pending) => {
              if (pending.message.id !== optimisticId || pending.sessionId !== sid) return true;
              return userCount <= pending.baselineUserCount;
            })
          );
        } else {
          await mutateMessages();
        }
      } catch {
        // 请求失败时保留本地用户消息，避免输入内容从界面消失。
      }
    };

    try {
      abortRef.current = await sendChatStream(
        {
          session_id: activeSession ?? undefined,
          content: messageContent,
          ref_skills: pendingSkills,
          ref_kbs: pendingKbs,
          files: pendingFiles,
        },
        {
          onMeta: (m) => {
            responseSessionId = m.session_id;
            setOptimisticMessages((current) =>
              current.map((pending) =>
                pending.message.id === optimisticId
                  ? { ...pending, sessionId: m.session_id }
                  : pending
              )
            );
            if (m.session_id !== activeSession) setActiveSession(m.session_id);
            void mutateSessions();
          },
          onToken: (t) => {
            setStreamText((prev) => prev + t);
          },
          onError: async (e) => {
            alert("回答失败：" + e);
            await finish();
          },
          onDiag: (d) => setLastDiag(d),
          onDone: () => finish(),
        }
      );
      // 发送成功，清空附件与引用（一个回合只绑定一次）
      setFiles([]);
      setRefSkills([]);
      setRefKbs([]);
    } catch (e) {
      alert("发送失败：" + (e instanceof Error ? e.message : "未知错误"));
      await finish(responseSessionId ?? undefined);
    }
  }

  function handleStop() {
    abortRef.current?.abort();
    abortRef.current = null;
    setSending(false);
    setStreamText("");
    // 后端会把会话记成 aborted 并保留已生成的部分内容，稍后拉一次就能看到
    setTimeout(() => { void mutateSessions(); if (activeSession) void mutateMessages(); }, 600);
  }

  async function handleResetGeneration() {
    if (!activeSession) return;
    setResetting(true);
    try {
      const res = await resetChatGeneration(activeSession);
      await mutateSessions();
      await mutateMessages();
      if (res.message) alert(res.message);
    } catch (e) {
      alert("重置失败：" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setResetting(false);
    }
  }

  function handleNewSession() {
    setActiveSession(null);
  }

  async function handleDeleteSession(id: number, e: React.MouseEvent) {
    e.stopPropagation();
    if (!confirm("删除该会话？")) return;
    await deleteChatSession(id);
    if (activeSession === id) setActiveSession(null);
    await mutateSessions();
  }

  const hasKey = llmConfigs?.some((c) => c.has_key && c.enabled);
  const activeSessionInfo = sessions?.find((session) => session.id === activeSession);
  const generationStatus = activeSessionInfo?.generation_status ?? "idle";
  const processingSeconds = activeSessionInfo?.generation_started_at
    ? Math.max(0, Math.round((statusNow - new Date(activeSessionInfo.generation_started_at).getTime()) / 1000))
    : 0;
  useEffect(() => {
    setSelectedLLM(activeSessionInfo?.llm_config_id ?? null);
    setLastDiag(null); // 诊断只对应刚跑完的那次生成，切会话即失效
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeSession]);
  const visibleMessages = [...(activeSession ? (messages ?? []) : [])];
  visibleMessages.push(
    ...optimisticMessages
      .filter((pending) => pending.sessionId === activeSession)
      .map((pending) => pending.message)
  );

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
                  {s.generation_status === "processing" ? (
                    <span className="inline-flex shrink-0 items-center gap-1 text-caption text-muted-foreground">
                      <Loader2 className="h-3 w-3 animate-spin" /> 处理中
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
            {/* 用 Select 原语而不是手写 <select>：原先那份把 h-8/rounded-md/border-input
                照抄了一遍，却漏了聚焦环，跟别处的下拉不是一个样子。改走原语后主题 token
                和聚焦态由一处统一维护，浅色/深色都不会再单独跑偏。 */}
            <Select
              aria-label="选择大模型"
              value={selectedLLM ?? ""}
              onChange={(e) => setSelectedLLM(e.target.value ? Number(e.target.value) : null)}
              className="max-w-44 text-caption"
            >
              <option value="">自动选择（故障转移）</option>
              {(llmConfigs ?? []).filter((c) => c.enabled).map((c) => (
                <option key={c.id} value={c.id}>{c.name} · {c.model}</option>
              ))}
            </Select>
            {activeSessionInfo && generationStatus !== "idle" ? (
              <span
                className={
                  "ml-1 inline-flex items-center gap-1 rounded px-2 py-0.5 text-caption " +
                  (generationStatus === "failed"
                    ? "bg-destructive/10 text-destructive"
                    : generationStatus === "aborted"
                      ? "bg-warning/10 text-warning"
                      : generationStatus === "processing"
                        ? "bg-muted text-muted-foreground"
                        : "bg-success/10 text-success")
                }
              >
                {generationStatus === "processing" ? (
                  <><Loader2 className="h-3 w-3 animate-spin" /> 处理中</>
                ) : generationStatus === "failed" ? (
                  <><AlertTriangle className="h-3 w-3" /> 生成失败</>
                ) : generationStatus === "aborted" ? (
                  <><XCircle className="h-3 w-3" /> 已中断</>
                ) : (
                  <><CheckCircle2 className="h-3 w-3" /> 已完成</>
                )}
              </span>
            ) : null}
            {!hasKey && (
              <span className="ml-1 inline-flex h-1.5 w-1.5 rounded-full bg-vermilion" />
            )}
          </div>
        </div>

        {/* 消息 */}
        <div ref={scrollRef} className="flex-1 space-y-4 overflow-y-auto p-5">
          {visibleMessages.length === 0 ? (
            <div className="flex h-full flex-col items-center justify-center text-center text-muted-foreground">
              <Bot className="mb-3 h-12 w-12 text-faint-foreground" />
              <p className="text-body">我是 AI 测试助手,可以帮你设计测试用例、分析接口、编写断言。</p>
              <p className="mt-1 text-small text-faint-foreground">在下方输入你的问题开始对话</p>
            </div>
          ) : (
            visibleMessages.map((m) => (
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
                  <span className="ml-0.5 inline-block h-3.5 w-1.5 translate-y-0.5 animate-pulse rounded-[2px] bg-foreground/60" />
                </div>
              ) : (
                <div className="flex items-center gap-2 rounded-2xl bg-muted px-4 py-2.5 text-small text-faint-foreground">
                  <Loader2 className="h-4 w-4 animate-spin" /> 思考中…
                </div>
              )}
            </div>
          )}
          {!sending && generationStatus === "processing" ? (
            <div className="flex flex-wrap items-center gap-2 rounded-md border border-border bg-muted/40 px-3 py-2 text-small text-muted-foreground">
              <Loader2 className="h-4 w-4 animate-spin" />
              <span>该会话仍在处理中（已 {processingSeconds}s），页面会自动更新结果。</span>
              <button
                className="ml-auto inline-flex items-center gap-1 text-caption text-foreground hover:text-accent"
                onClick={() => { void mutateSessions(); if (activeSession) void mutateMessages(); }}
              ><RefreshCw className="h-3 w-3" />刷新</button>
              {/* 不必干等看门狗到点：一键解除状态位，已生成的消息不动 */}
              <button
                className="inline-flex items-center gap-1 rounded border border-border px-2 py-0.5 text-caption text-foreground transition-colors hover:border-destructive hover:text-destructive disabled:opacity-50"
                disabled={resetting}
                onClick={handleResetGeneration}
              >
                {resetting ? <Loader2 className="h-3 w-3 animate-spin" /> : <XCircle className="h-3 w-3" />}
                终止并重置
              </button>
            </div>
          ) : null}
          {!sending && generationStatus === "aborted" ? (
            <div className="rounded-md border border-warning/30 bg-warning/5 px-3 py-2 text-small text-warning">
              <div className="flex items-center gap-2 font-medium">
                <XCircle className="h-4 w-4" /> 生成已中断
              </div>
              <p className="mt-1 text-caption opacity-90">
                连接在生成过程中断开（点了停止、切走页面或前端热重载），不是模型或网络故障。
                已生成的部分内容已保存在上方消息里，可直接重发继续。
              </p>
              {activeSessionInfo?.generation_error ? (
                <p className="mt-1 break-words text-caption opacity-75">
                  {activeSessionInfo.generation_error}
                </p>
              ) : null}
            </div>
          ) : null}
          {!sending && generationStatus === "failed" ? (
            <div className="rounded-md border border-destructive/30 bg-destructive/5 px-3 py-2 text-small text-destructive">
              <div className="flex items-center gap-2 font-medium">
                <AlertTriangle className="h-4 w-4" /> 生成失败
              </div>
              {activeSessionInfo?.generation_error ? (
                <p className="mt-1 break-words text-caption opacity-90">
                  {activeSessionInfo.generation_error}
                </p>
              ) : null}
            </div>
          ) : null}
          {/* 收尾诊断：本次流式实际用了哪个供应商、试了几个、产出多少字 */}
          {!sending && lastDiag ? (
            <div className="rounded-md border border-border bg-muted/30 px-3 py-2 text-caption text-muted-foreground">
              <div className="font-medium text-foreground">本次生成诊断</div>
              <p className="mt-0.5">
                {lastDiag.succeeded
                  ? `实际使用：${lastDiag.succeeded}${lastDiag.model ? ` · ${lastDiag.model}` : ""}`
                  : "没有任何模型配置连接成功，返回的是本地降级文案"}
                {` · 输出 ${lastDiag.chars} 字 · 耗时 ${(lastDiag.duration_ms / 1000).toFixed(1)}s`}
              </p>
              {lastDiag.attempts.length > 1 || !lastDiag.succeeded ? (
                <ul className="mt-1 space-y-0.5">
                  {lastDiag.attempts.map((a, i) => (
                    <li key={i} className={a.ok ? "text-success" : "text-destructive"}>
                      {a.name}（{a.provider}）→ {a.ok ? "已连接" : a.error || "失败"}
                    </li>
                  ))}
                </ul>
              ) : null}
            </div>
          ) : null}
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
            <div ref={skillsPickerRef} className="relative">
              <button
                type="button"
                aria-expanded={skillsOpen}
                onClick={() => {
                  setSkillsOpen((open) => !open);
                  setKbsOpen(false);
                }}
                className="flex h-7 items-center gap-1 rounded px-2 text-caption text-muted-foreground transition-colors hover:bg-muted/60"
              >
                <Sparkles className="h-3.5 w-3.5" /> 技能{refSkills.length ? ` (${refSkills.length})` : ""}
              </button>
              {skillsOpen && (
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
                }}
                className="flex h-7 items-center gap-1 rounded px-2 text-caption text-muted-foreground transition-colors hover:bg-muted/60"
              >
                <BookOpen className="h-3.5 w-3.5" /> 知识库{refKbs.length ? ` (${refKbs.length})` : ""}
              </button>
              {kbsOpen && (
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
