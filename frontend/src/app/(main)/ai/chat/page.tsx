"use client";

import { useState, useEffect, useRef } from "react";
import useSWR, { mutate as mutateCache } from "swr";
import { AlertTriangle, CheckCircle2, Send, Plus, Trash2, MessageSquare, Bot, User, Loader2, Sparkles, Square, Paperclip, X, BookOpen, FileText, RefreshCw, XCircle } from "lucide-react";
import { fetcher } from "@/lib/swr";
import { readParam, useDeepLinkParam } from "@/lib/deep-link";
import { parseServerTime } from "@/lib/utils";
import { Button, Select } from "@/components/ui";
import {
  useChatSessions,
  sendChatStream,
  attachChatStream,
  stopChatGeneration,
  deleteChatSession,
  resetChatGeneration,
  useLLMConfigs,
  useSkills,
  useKnowledgeBases,
  uploadChatFile,
  type ChatMsg,
  type ChatFileRef,
  type ChatSessionItem,
} from "@/lib/hooks";
import {
  appendToken,
  bindSession,
  draftKey,
  dropRun,
  elapsedSeconds,
  EMPTY_RUNS,
  finishRun,
  markStopping,
  quietSeconds as runQuietSeconds,
  runForKey,
  runForSession,
  sessionKey,
  setDiag,
  setError as setRunError,
  settleRun,
  startRun,
  streamingSessionIds,
  type RunMap,
} from "@/components/ai-chat/runs";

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

/**
 * 静默多久才提示「无新输出」。技能（如基金审计）会边跑边逐行吐进度，
 * 但单个取数步骤可能几十秒不出声——只报总耗时的话，用户分不清是在等远端
 * 还是已经卡死。低于这个阈值不提示，免得正常流式时一直闪。
 */
const QUIET_HINT_SECONDS = 10;

/** 侧栏/chip 上「处理中 · N s」用的秒数（按服务端 generation_started_at 算，切页面也不会归零）。 */
function processingSecondsOf(s: ChatSessionItem, now: number): number {
  const startedAt = parseServerTime(s.generation_started_at);
  if (startedAt === null) return 0;
  return Math.max(0, Math.round((now - startedAt) / 1000));
}

/** AI 对话 —— 编辑式墨色:无渐变;user 气泡墨、assistant 气泡 muted;会话列表横向 chip(<lg)/侧栏(lg+)。 */
export default function AIChatPage() {
  const { data: sessions, mutate: mutateSessions } = useChatSessions();
  const { data: llmConfigs } = useLLMConfigs();
  const [activeSession, setActiveSession] = useState<number | null>(null);
  const [input, setInput] = useState("");
  const [selectedLLM, setSelectedLLM] = useState<number | null>(null);
  const [statusNow, setStatusNow] = useState(() => Date.now());
  /**
   * 每个会话一条 run。以前这里是单值 `sending`/`streamText`/`sentAt`/`lastDiag`，
   * 于是 A 在生成时 B 发不出去、切到 B 还看得到 A 的文字、A 的诊断挂在 B 下面。
   */
  const [runs, setRuns] = useState<RunMap>(EMPTY_RUNS);
  /**
   * 「新对话」这个空白视图当下拥有的草稿 run（`new:<n>`），没有就是 null。
   * 必须显式记：新会话的 run 在拿到 id 之前没有会话号，靠"随便找一条未绑定的草稿"
   * 会让刚点开的空白页显示上一条草稿的流式态（停止按钮 + 别人的文字），还挡住发送。
   */
  const [draftInView, setDraftInView] = useState<string | null>(null);
  const [resetting, setResetting] = useState(false);
  const [stopping, setStopping] = useState(false);
  /** 每条流的 AbortController。**abort 只退订**，后端那条 run 照跑（第二十轮的核心改动）。 */
  const controllersRef = useRef<Map<string, AbortController>>(new Map());
  /** 新会话在拿到 id 之前的草稿序号。 */
  const draftSeqRef = useRef(0);
  /** 已经挂过流的会话：会话列表每 3 秒轮询一次，没这个会被反复触发重挂。 */
  const attachedRef = useRef<Set<number>>(new Set());
  const scrollRef = useRef<HTMLDivElement>(null);
  const sessionInitializedRef = useRef(false);
  /** 深链：`?session=<id>` 指定要打开哪个会话（铃铛通知点进来）。 */
  const deepSession = useDeepLinkParam("session");
  const handledSessionRef = useRef<string | null>(null);

  const { data: messages, mutate: mutateMessages } = useSWR<ChatMsg[]>(
    activeSession ? `/ai/sessions/${activeSession}/messages` : null,
    fetcher
  );

  // 当前正在看的那个会话的流式态（其余会话的 run 照样在跑，只是不显示）
  const activeRun =
    activeSession !== null ? runForSession(runs, activeSession) : runForKey(runs, draftInView);
  const sending = activeRun?.status === "streaming";
  const sendingSeconds = elapsedSeconds(activeRun, statusNow);
  // 距上次收到内容多久。技能是逐行流的，这个数一直很小就说明确实在推进。
  const quietSecs = runQuietSeconds(activeRun, statusNow);
  const backgroundSessionIds = streamingSessionIds(runs).filter((id) => id !== activeSession);
  // 回调里要读"用户此刻在看哪个会话/哪条草稿"，闭包捕获的值会过期
  const runsRef = useRef(runs);
  runsRef.current = runs;
  const activeSessionRef = useRef(activeSession);
  activeSessionRef.current = activeSession;
  const draftInViewRef = useRef(draftInView);
  draftInViewRef.current = draftInView;

  /** 切到某个已有会话。 */
  function openSession(id: number) {
    setActiveSession(id);
  }

  /** 打开一个干净的「新对话」：这一页还没有自己的草稿 run。 */
  function openNewDraft() {
    setActiveSession(null);
    draftInViewRef.current = null;
    setDraftInView(null);
  }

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
    if (!sessions) return;

    // 深链：铃铛里点一条 AI 通知会带 ?session=<id> 进来，它必须**赢过**"默认打开第一个"。
    // 折进同一个 effect 而不是新开一个，就没有两个 effect 抢 sessions 的时序问题。
    if (deepSession && handledSessionRef.current !== deepSession) {
      handledSessionRef.current = deepSession;
      const id = Number(deepSession);
      if (Number.isFinite(id) && id > 0 && sessions.some((s) => s.id === id)) {
        sessionInitializedRef.current = true;
        openSession(id);
        return;
      }
      // 会话已被删掉（站内通知是流水账，不随会话删除一起消失）：往下走默认逻辑，别留白屏
    }

    if (sessionInitializedRef.current) return;
    // useDeepLinkParam 的值要等挂载后的 effect 才有（初值给 null 是为了不撞 hydration），
    // 而 sessions 可能已在 SWR 缓存里。地址明明带着 ?session= 却先把第一个会话打开，
    // 会闪一下别人的对话。所以这里直接读一次地址，把默认逻辑让给上面那段。
    if (handledSessionRef.current === null && readParam(window.location.search, "session")) {
      return;
    }
    sessionInitializedRef.current = true;
    if (activeSession === null && sessions.length > 0) {
      openSession(sessions[0].id);
    }
  }, [sessions, activeSession, deepSession]);

  useEffect(() => {
    const timer = window.setInterval(() => setStatusNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => {
    scrollRef.current?.scrollTo({ top: scrollRef.current.scrollHeight, behavior: "smooth" });
  }, [messages, optimisticMessages, activeRun?.text, sending]);

  /**
   * 切到某个会话时，如果后端正有一条 run 在跑（`live`），就把它挂回来：`from=0`
   * 会先重放已经产出的全部内容，所以"切走再切回"看到的是完整的，不是从此刻开始的半截。
   * 只挂当前在看的这一个——浏览器对同源 HTTP/1.1 只给约 6 个并发连接，全挂上会把
   * 3 秒一次的会话轮询饿死。
   */
  useEffect(() => {
    if (activeSession === null || !sessions) return;
    const info = sessions.find((s) => s.id === activeSession);
    if (!info?.live) return;
    // 本页已经在跑/已挂上。按 sessionId 找而不是按 `s:<id>` 找：新会话那条 run 的 key
    // 一直是 `new:<n>`，按 key 判断会以为"没挂上"，于是给自己正在跑的流再挂一条。
    if (runForSession(runsRef.current, activeSession)) return;
    if (attachedRef.current.has(activeSession)) return;
    attachSession(activeSession, info.generation_started_at ?? null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeSession, sessions]);

  // 会话不再 live 之后放开重挂闸门（否则同一个会话第二轮生成就挂不上了）
  useEffect(() => {
    if (!sessions) return;
    for (const s of sessions) {
      if (!s.live) attachedRef.current.delete(s.id);
    }
  }, [sessions]);

  // 卸载时只退订，不停生成——这正是本轮要的「离开页面也继续生成」
  useEffect(
    () => () => {
      controllersRef.current.forEach((c) => c.abort());
      controllersRef.current.clear();
    },
    []
  );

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

  /**
   * 一条流收尾后的统一善后：拉一次会话列表 + 把这个会话的消息重新取回来，
   * 再清掉本地流式文字（数据库那条消息接手显示，模型/耗时也在它身上）。
   */
  async function settleAfterStream(sessionId: number | null, key: string, optimisticId?: number) {
    setRuns((prev) => finishRun(prev, key));
    try {
      await mutateSessions();
      if (sessionId) {
        const cacheKey = `/ai/sessions/${sessionId}/messages`;
        const refreshed = (await fetcher(cacheKey)) as ChatMsg[];
        // 先清本地文字再灌新消息：反过来会有一帧同时显示两份正文，看着像回答重复了
        setRuns((prev) => settleRun(prev, key));
        await mutateCache(cacheKey, refreshed, false);
        if (optimisticId !== undefined) {
          const userCount = refreshed.filter((m) => m.role === "user").length;
          setOptimisticMessages((current) =>
            current.filter((pending) => {
              if (pending.message.id !== optimisticId || pending.sessionId !== sessionId) return true;
              return userCount <= pending.baselineUserCount;
            })
          );
        }
      } else {
        await mutateMessages();
      }
    } catch {
      // 拉取失败时保留本地文字与乐观用户消息，别让已经看到的内容从界面上消失
    }
  }

  /**
   * 把某会话正在跑的后台生成挂回本页（切回页面 / 首次加载时用）。
   * `from=0`：先重放已产出的内容，再跟随增量。
   */
  function attachSession(sessionId: number, startedAtIso: string | null) {
    const key = sessionKey(sessionId);
    attachedRef.current.add(sessionId);
    setRuns((prev) =>
      startRun(prev, key, {
        sessionId,
        // 秒数按服务端起点算，不然切回来会从 0 重新数，看着像刚开始
        startedAt: parseServerTime(startedAtIso) ?? Date.now(),
        attached: true,
      })
    );
    const controller = attachChatStream(sessionId, 0, {
      // 后端说没在跑（状态位是上个进程留下的孤儿）：撤掉假的"思考中"
      onIdle: () => setRuns((prev) => dropRun(prev, key)),
      onToken: (t) => setRuns((prev) => appendToken(prev, key, t, Date.now())),
      onDiag: (d) => setRuns((prev) => setDiag(prev, key, d)),
      onStopped: (reason) => setRuns((prev) => setRunError(prev, key, reason)),
      onError: (e) => setRuns((prev) => setRunError(prev, key, e)),
      onDone: () => {
        controllersRef.current.delete(key);
        void settleAfterStream(sessionId, key);
      },
    });
    controllersRef.current.set(key, controller);
  }

  async function handleSend() {
    const content = input.trim();
    if (!content && files.length === 0) return;
    // 只挡**眼前这一个**视图：别的会话在生成时照样能发（本轮核心诉求）
    if (sending) return;
    const messageContent = content || "(见附件)";
    const pendingFiles = files;
    const pendingSkills = refSkills;
    const pendingKbs = refKbs;
    // 顶栏选中的模型必须随请求上行，否则后端只能按 is_default/priority 自选，
    // 顶栏那个下拉就是个纯装饰（本轮取证：带则会话落库 llm_config_id、不带恒为 null）。
    const pendingLLM = selectedLLM;
    const sessionAtSend = activeSession;
    let responseSessionId = sessionAtSend;
    let finished = false;
    const optimisticId = -Date.now();
    /**
     * 这条流的 run key，**从头到尾不变**（含拿到会话 id 之后）。
     * 必须是 const：下面每个回调里的 `setRuns(prev => ...)` 都是延迟执行的，
     * 让它们捕获一个会被改写的变量，等 React 真跑更新函数时读到的就是新值，
     * 结果是在一个不存在的 key 上静默空转（本轮实测过：草稿永远绑不上会话）。
     */
    const runKey =
      sessionAtSend !== null ? sessionKey(sessionAtSend) : draftKey(++draftSeqRef.current);
    if (sessionAtSend === null) {
      // 这条草稿归眼前这个空白页所有；用户再点「新建对话」就换成下一条
      draftInViewRef.current = runKey;
      setDraftInView(runKey);
    }

    setOptimisticMessages((current) => [
      ...current,
      {
        sessionId: sessionAtSend,
        baselineUserCount: sessionAtSend
          ? (messages ?? []).filter((m) => m.role === "user").length
          : 0,
        message: {
          id: optimisticId,
          role: "user",
          content: messageContent,
          llm_config_id: pendingLLM ?? undefined,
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
    // 新建 run 会覆盖上一轮的残留（含诊断）。不覆盖的话，这轮出错或被停止时回答下面
    // 会挂着上一轮模型的「实际使用：xxx」，等于给一次没调模型的生成配了张模型的凭证。
    setRuns((prev) => startRun(prev, runKey, { sessionId: sessionAtSend, startedAt: Date.now() }));

    const finish = async (sid = responseSessionId) => {
      if (finished) return;
      finished = true;
      controllersRef.current.delete(runKey);
      await settleAfterStream(sid, runKey, optimisticId);
    };

    try {
      const controller = sendChatStream(
        {
          session_id: sessionAtSend ?? undefined,
          content: messageContent,
          llm_config_id: pendingLLM ?? undefined,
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
            // 把会话 id 写进这条 run（key 不动）
            setRuns((prev) => bindSession(prev, runKey, m.session_id));
            // 这条草稿从此按会话取用，草稿视图的归属就该交还了
            if (draftInViewRef.current === runKey) {
              // 只在用户**还停在这个空白页**时才跟着跳过去。他要是已经切到别的会话
              // （或又点了「新建对话」写下一条），把视图拽回来就是抢他的方向盘。
              const stillOnDraftView = activeSessionRef.current === null;
              draftInViewRef.current = null;
              setDraftInView(null);
              if (stillOnDraftView) setActiveSession(m.session_id);
            }
            void mutateSessions();
          },

          onToken: (t) => setRuns((prev) => appendToken(prev, runKey, t, Date.now())),
          onError: async (e) => {
            // 409（该会话正在生成中）这类文案是可读的，照实弹给用户
            alert("回答失败：" + e);
            setRuns((prev) => setRunError(prev, runKey, e));
            await finish();
          },
          onStopped: (reason) => setRuns((prev) => setRunError(prev, runKey, reason)),
          onDiag: (d) => setRuns((prev) => setDiag(prev, runKey, d)),
          onDone: () => finish(),
        }
      );
      controllersRef.current.set(runKey, controller);
      // 发送成功，清空附件与引用（一个回合只绑定一次）
      setFiles([]);
      setRefSkills([]);
      setRefKbs([]);
    } catch (e) {
      alert("发送失败：" + (e instanceof Error ? e.message : "未知错误"));
      await finish(responseSessionId ?? undefined);
    }
  }

  /**
   * 停止：调后端的 stop 端点真取消那条后台 run。
   *
   * 以前这里只 abort 了 fetch —— 在新架构下断开连接只是退订，生成会继续跑到底，
   * 那样点了「停止」什么也没停。本地这条流不 abort：还要靠它收下 stopped 帧和
   * [DONE] 走正常收尾（已生成的半截回复由后端保留）。
   */
  async function handleStop() {
    if (activeSession === null) {
      // 新会话的 id 还没回来（头帧之前的极短窗口）：没法定位后端那条 run
      alert("会话还在创建中，请等一两秒再点停止");
      return;
    }
    // 这条 run 的 key 可能仍是草稿号（`new:<n>`）：绑定会话时不搬 key，只能按会话查回来
    const runKey = activeRun?.key ?? sessionKey(activeSession);
    setStopping(true);
    setRuns((prev) => markStopping(prev, runKey));
    try {
      const res = await stopChatGeneration(activeSession);
      if (!res.data?.stopped) {
        // 后端没有在跑的 run：要么刚好自己跑完了，要么状态位是进程重启留下的孤儿
        alert(res.message || "后端已没有正在运行的生成任务");
        setRuns((prev) => finishRun(prev, runKey));
      }
    } catch (e) {
      alert("停止失败：" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setStopping(false);
    }
    // 已生成的部分内容后端会保留，稍后拉一次就能看到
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
    openNewDraft();
  }

  async function handleDeleteSession(id: number, e: React.MouseEvent) {
    e.stopPropagation();
    if (!confirm("删除该会话？")) return;
    await deleteChatSession(id);
    if (activeSession === id) openNewDraft();
    await mutateSessions();
  }

  const hasKey = llmConfigs?.some((c) => c.has_key && c.enabled);
  const activeSessionInfo = sessions?.find((session) => session.id === activeSession);
  const generationStatus = activeSessionInfo?.generation_status ?? "idle";
  const processingSeconds = activeSessionInfo
    ? processingSecondsOf(activeSessionInfo, statusNow)
    : 0;
  const activeDiag = activeRun?.diag ?? null;
  useEffect(() => {
    setSelectedLLM(activeSessionInfo?.llm_config_id ?? null);
    // 诊断不再是单值：它挂在各自会话的 run 上，切会话自然只看得到本会话那份
  }, [activeSession, activeSessionInfo?.llm_config_id]);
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
                onClick={() => openSession(s.id)}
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
                  onClick={() => openSession(s.id)}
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
                  <><Loader2 className="h-3 w-3 animate-spin" /> 处理中 {processingSeconds > 0 ? `${processingSeconds}s` : ""}</>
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
                  {/* 谁答的、答了多久：跟着消息落库，刷新和切会话都还在（以前只有一帧 diag，一走就没）。
                      model 为空说明一个配置都没连上，正文是本地降级文案——照实写，不编模型名。 */}
                  {m.role === "assistant" && (m.model || m.duration_ms != null) ? (
                    <div className="mt-1.5 text-caption text-faint-foreground">
                      {m.model || "无模型收口"}
                      {m.duration_ms != null ? ` · ${(m.duration_ms / 1000).toFixed(1)}s` : ""}
                    </div>
                  ) : null}
                </div>
              </div>
            ))
          )}
          {/* 流式气泡：收尾后文字先留着（等落库那条消息取回来再撤），免得闪一下空白 */}
          {activeRun && (activeRun.status === "streaming" || activeRun.text) && (
            <div className="flex gap-3">
              <div className="flex h-8 w-8 items-center justify-center rounded-md bg-muted text-foreground">
                <Bot className="h-4 w-4" />
              </div>
              {activeRun.text ? (
                <div className="max-w-[75%] rounded-2xl bg-muted px-4 py-2.5 text-small leading-relaxed text-foreground">
                  <div className="whitespace-pre-wrap">
                    {activeRun.text}
                    {sending ? (
                      <span className="ml-0.5 inline-block h-3.5 w-1.5 translate-y-0.5 animate-pulse rounded-[2px] bg-foreground/60" />
                    ) : null}
                  </div>
                  <div className="mt-1.5 text-caption text-faint-foreground">
                    已 {sendingSeconds}s
                    {activeRun.attached ? " · 已接回后台生成" : ""}
                    {sending && quietSecs >= QUIET_HINT_SECONDS ? ` · 最近 ${quietSecs}s 无新输出` : ""}
                  </div>
                </div>
              ) : (
                <div className="flex items-center gap-2 rounded-2xl bg-muted px-4 py-2.5 text-small text-faint-foreground">
                  <Loader2 className="h-4 w-4 animate-spin" />
                  {activeRun.attached ? "正在接回该会话的生成…" : "思考中…"}（已 {sendingSeconds}s）
                </div>
              )}
            </div>
          )}
          {activeRun?.error ? (
            <div className="rounded-md border border-warning/30 bg-warning/5 px-3 py-2 text-caption text-warning">
              {activeRun.error}
            </div>
          ) : null}
          {backgroundSessionIds.length > 0 ? (
            <div className="flex flex-wrap items-center gap-1.5 rounded-md border border-border bg-muted/30 px-3 py-2 text-caption text-muted-foreground">
              <Loader2 className="h-3 w-3 animate-spin" />
              <span>另有 {backgroundSessionIds.length} 个会话在后台生成：</span>
              {backgroundSessionIds.map((id) => (
                <button
                  key={id}
                  onClick={() => openSession(id)}
                  className="rounded border border-border px-1.5 py-0.5 text-foreground transition-colors hover:border-accent hover:text-accent"
                >
                  {sessions?.find((s) => s.id === id)?.title ?? `会话 ${id}`}
                </button>
              ))}
            </div>
          ) : null}
          {!sending && generationStatus === "processing" ? (
            activeSessionInfo?.live ? (
              <div className="flex flex-wrap items-center gap-2 rounded-md border border-border bg-muted/40 px-3 py-2 text-small text-muted-foreground">
                <Loader2 className="h-4 w-4 animate-spin" />
                <span>该会话正在后台生成（已 {processingSeconds}s），正在把输出接回本页。</span>
                <button
                  className="ml-auto inline-flex items-center gap-1 text-caption text-foreground hover:text-accent"
                  onClick={() => activeSession && attachSession(activeSession, activeSessionInfo.generation_started_at ?? null)}
                ><RefreshCw className="h-3 w-3" />重新接入</button>
              </div>
            ) : (
              <div className="flex flex-wrap items-center gap-2 rounded-md border border-border bg-muted/40 px-3 py-2 text-small text-muted-foreground">
                <AlertTriangle className="h-4 w-4" />
                {/* live=false 而状态位还停在 processing：后端根本没有在跑的任务，
                    只可能是生成期间后端进程重启过。别再说"页面会自动更新结果"——不会。 */}
                <span>状态停在处理中（已 {processingSeconds}s），但后端已没有在跑的生成任务（生成期间后端重启过）。</span>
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
            )
          ) : null}
          {!sending && generationStatus === "aborted" ? (
            <div className="rounded-md border border-warning/30 bg-warning/5 px-3 py-2 text-small text-warning">
              <div className="flex items-center gap-2 font-medium">
                <XCircle className="h-4 w-4" /> 生成已中断
              </div>
              <p className="mt-1 text-caption opacity-90">
                这一轮被停止了（点了「停止」，或后端进程在生成期间关停/重启），不是模型或网络故障。
                切走页面、关掉标签页都不会中断生成。已生成的部分内容保存在上方消息里，可直接重发继续。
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
          {/* 收尾诊断：本次流式实际用了哪个供应商、试了几个、产出多少字。
              它挂在本会话的 run 上（不是全局单值），所以切到别的会话看不到这一份。
              持久的「模型 · 耗时」在每条助手气泡下面，这里只多给失败/多次尝试的细节。 */}
          {!sending && activeDiag ? (
            <div className="rounded-md border border-border bg-muted/30 px-3 py-2 text-caption text-muted-foreground">
              <div className="font-medium text-foreground">本次生成诊断</div>
              {activeDiag.skill ? (
                <p className="mt-0.5">
                  {activeDiag.skill_error
                    ? /* 技能崩了就别说"已执行"：那几个字曾经配着一条 RuntimeError 一起显示，
                         读起来像技能跑完了、是别处出的问题。产出字数照报，但要标明是残缺的。 */
                      `技能 ${activeDiag.skill} 中途失败 · 已产出 ${activeDiag.skill_chars} 字（残缺）`
                    : `技能 ${activeDiag.skill} 已执行 · 原始输出 ${activeDiag.skill_chars} 字`}
                </p>
              ) : null}
              {activeDiag.skill_error ? (
                <p className="mt-0.5 break-words text-destructive">{activeDiag.skill_error}</p>
              ) : null}
              <p className="mt-0.5">
                {activeDiag.succeeded
                  ? `实际使用：${activeDiag.succeeded}${activeDiag.model ? ` · ${activeDiag.model}` : ""}`
                  : /* 技能轮次不能报"返回的是本地降级文案"——正文里那段是技能实打实
                       跑出来的产出，缺的只是模型解读。混着说会把一次成功的技能执行
                       误标成假回答，用户会去查一个根本不存在的问题。 */
                    activeDiag.skill
                    ? "没有模型收口：以上为技能原始输出，未经模型解读"
                    : "没有任何模型配置连接成功，返回的是本地降级文案"}
                {` · 输出 ${activeDiag.chars} 字 · 耗时 ${(activeDiag.duration_ms / 1000).toFixed(1)}s`}
              </p>
              {activeDiag.attempts.length > 1 || !activeDiag.succeeded ? (
                <ul className="mt-1 space-y-0.5">
                  {activeDiag.attempts.map((a, i) => (
                    <li key={i} className={a.ok ? "text-success" : "text-destructive"}>
                      {a.name}（{a.provider}）→ {a.ok ? "已连接" : a.error || "失败"}
                    </li>
                  ))}
                  {/* attempts 为空有两种完全不同的原因，以前一律说成"没有已启用的大模型配置"。
                      那句在"库里明明启用着两条、只是这一轮没走到模型"时就是假话，会把人
                      推去查一个不存在的配置问题（candidate_count 就是为了分开这两种）。 */}
                  {activeDiag.attempts.length === 0 ? (
                    <li className="text-destructive">
                      {activeDiag.candidate_count === 0
                        ? "没有可用的大模型配置：启用着、且填了 Key 的一条都没有"
                        : "这一轮没走到模型调用那一步"}
                    </li>
                  ) : null}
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
              <Button
                onClick={handleStop}
                variant="ghost"
                className="h-9 w-9 p-0"
                aria-label="停止"
                disabled={stopping}
              >
                {stopping ? <Loader2 className="h-4 w-4 animate-spin" /> : <Square className="h-4 w-4" />}
              </Button>
            ) : (
              <Button
                onClick={handleSend}
                disabled={!input.trim() && files.length === 0}
                className="h-9 w-9 p-0"
                aria-label="发送"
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
