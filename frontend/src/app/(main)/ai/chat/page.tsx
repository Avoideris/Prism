"use client";

import { useState, useEffect, useRef } from "react";
import { useRouter } from "next/navigation";
import useSWR, { mutate as mutateCache } from "swr";
import { AlertTriangle, CheckCircle2, Loader2, Sparkles, XCircle } from "lucide-react";
import { fetcher } from "@/lib/swr";
import { readParam, useDeepLinkParam, pushDeepLink } from "@/lib/deepLink";
import { normalizeUiContextMode } from "@/lib/chatTurnMeta";
import { cn, parseServerTime } from "@/lib/utils";
import { Button, Modal, Select } from "@/components/ui";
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
  useUploadLimits,
  getSkillArtifact,
  type ChatMsg,
  type ChatFileRef,
  type ChatSessionItem,
  type SkillArtifactItem,
  type SkillArtifactDetail,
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
import { PreviewModal } from "@/components/artifacts/PreviewModal";
import { Composer } from "@/components/chat/Composer";
import { SessionSidebar, processingSecondsOf } from "@/components/chat/SessionSidebar";
import { PickHistoryDialog } from "@/components/chat/PickHistoryDialog";
import { MessageList } from "@/components/chat/MessageList";

type PendingChatMessage = {
  sessionId: number | null;
  message: ChatMsg;
};


/** AI 对话 —— 编辑式墨色:无渐变;user 气泡墨、assistant 气泡 muted;会话列表横向 chip(<lg)/侧栏(lg+)。 */
export default function AIChatPage() {
  const router = useRouter();
  const { data: sessions, mutate: mutateSessions } = useChatSessions();
  const { data: llmConfigs } = useLLMConfigs();
  const { data: uploadLimits } = useUploadLimits();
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
  /** 引用来源展开的 assistant 消息 id（一次只展开一条，再点收起）。 */
  const [openCitationId, setOpenCitationId] = useState<string | null>(null);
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

  // keepPreviousData=false：切会话/新建会话时宁可短暂空白，也不能把上一个会话的
  // 消息和产物挂在当前会话名下显示（全局 swrConfig 的 keepPreviousData 会跨 key
  // 保留旧数据，正是"新增会话显示上个会话缓存"的根源）。
  const { data: messages, mutate: mutateMessages } = useSWR<ChatMsg[]>(
    activeSession ? `/ai/sessions/${activeSession}/messages` : null,
    fetcher,
    { keepPreviousData: false }
  );
  const { data: sessionArtifacts } = useSWR<SkillArtifactItem[]>(
    activeSession ? `/skills/artifacts?session_id=${activeSession}` : null,
    fetcher,
    { keepPreviousData: false }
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


  /**
   * 上下文结合方式：仅本次 / 自选。历史「自动结合」已下线，读到 auto 一律当 none。
   * 按会话存 localStorage：切回会话仍是上次的选择，删会话清键。
   */
  const [contextMode, setContextMode] = useState<"none" | "pick">("none");
  const [pickedIds, setPickedIds] = useState<number[]>([]);
  useEffect(() => {
    if (activeSession === null) { setContextMode("none"); setPickedIds([]); return; }
    const key = `prism:chat:ctx:${activeSession}`;
    try {
      const raw = typeof window !== "undefined" ? window.localStorage.getItem(key) : null;
      if (raw) {
        const parsed = JSON.parse(raw) as { mode?: string; ids?: number[] };
        setContextMode(normalizeUiContextMode(parsed.mode));
        setPickedIds(parsed.ids ?? []);
        return;
      }
    } catch {
      // 坏数据不阻断使用，回退默认 none。
    }
    setContextMode("none");
    setPickedIds([]);
  }, [activeSession]);
  useEffect(() => {
    if (activeSession === null) return;
    const key = `prism:chat:ctx:${activeSession}`;
    try {
      window.localStorage.setItem(key, JSON.stringify({ mode: contextMode, ids: pickedIds }));
    } catch {
      // 配额满或隐私模式不阻断发送。
    }
  }, [activeSession, contextMode, pickedIds]);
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
  // 技能勾选按会话持久化：老会话回到页面仍保持勾选（可取消）；新会话默认全不勾。
  useEffect(() => {
    if (activeSession === null) { setRefSkills([]); return; }
    const key = `prism:chat:skills:${activeSession}`;
    try {
      const raw = typeof window !== "undefined" ? window.localStorage.getItem(key) : null;
      if (raw) {
        const parsed = JSON.parse(raw) as string[];
        setRefSkills(Array.isArray(parsed) ? parsed : []);
        return;
      }
    } catch {
      // 坏数据不阻断使用。
    }
    setRefSkills([]);
  }, [activeSession]);
  useEffect(() => {
    if (activeSession === null) return;
    const key = `prism:chat:skills:${activeSession}`;
    try {
      window.localStorage.setItem(key, JSON.stringify(refSkills));
    } catch {
      // 配额满或隐私模式不阻断发送。
    }
  }, [activeSession, refSkills]);
  const [refKbs, setRefKbs] = useState<number[]>([]);
  // ---- 结合历史（上下文模式）----
  // contextMode/pickedIds 的声明与 localStorage 持久化在组件上部（281-309 行）。
  /** 自选历史回复的弹框 */
  const [pickModalOpen, setPickModalOpen] = useState(false);
  // 已上传待发附件
  const [files, setFiles] = useState<ChatFileRef[]>([]);
  const [uploading, setUploading] = useState(false);
  // 本轮技能命中后询问是否导出；确认则跳转格式页。null = 不显示条带。
  const [exportPrompt, setExportPrompt] = useState<{
    sessionId: number;
    skillId: number;
    messageId: number;
  } | null>(null);
  /** 导出部分失败的后端原句，按 session 持有；切回会话仍显示，切会话不串台。 */
  const [artifactErrors, setArtifactErrors] = useState<Record<number, string[]>>({});
  const activeArtifactErrors = activeSession ? artifactErrors[activeSession] ?? [] : [];
  const [previewingArtifact, setPreviewingArtifact] = useState<SkillArtifactDetail | null>(null);
  const [previewLoadingId, setPreviewLoadingId] = useState<number | null>(null);
  const [kbPreview, setKbPreview] = useState<{ id: number; name: string; description: string | null; doc_count: number | null } | null>(null);
  const [optimisticMessages, setOptimisticMessages] = useState<PendingChatMessage[]>([]);

  async function handleAddFile(file: File) {
    // 上限由后端给（`/system/upload-limits`），前端**不写死**——后端调高上限时写死的前端
    // 会把用户拦住，那是功能性错误而不只是提示不准。值还没到就跳过预检：这里只是省一次
    // 白传，真正的拦截在服务端，超限同样返回这句提示。
    const maxBytes = uploadLimits?.max_upload_size_bytes;
    if (maxBytes != null && file.size > maxBytes) {
      alert(`文件超过限制（最大 ${uploadLimits!.max_upload_size_mb}MB）`);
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

  /**
   * 一条流收尾后的统一善后：拉一次会话列表 + 把这个会话的消息重新取回来，
   * 再清掉本地流式文字（数据库那条消息接手显示，模型/耗时也在它身上）。
   */
  async function settleAfterStream(sessionId: number | null, key: string, optimisticId?: number): Promise<ChatMsg[] | null> {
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
          // 清除判定按内容对账，不按计数：库里已经有同文的用户消息 = 真身已落库，
          // 乐观副本该退场了。计数法在"发送时消息列表还没加载完"（baseline 记 0）
          // 的场景会失准，宁可多留一轮也不误删真消息——渲染层已有内容去重兜底。
          const dbUserTexts = new Set(
            refreshed.filter((m) => m.role === "user").map((m) => m.content)
          );
          setOptimisticMessages((current) =>
            current.filter(
              (pending) =>
                !(
                  pending.message.id === optimisticId &&
                  pending.sessionId === sessionId &&
                  dbUserTexts.has(pending.message.content)
                )
            )
          );
        }
        return refreshed;
      }
      await mutateMessages();
      return null;
    } catch {
      // 拉取失败时保留本地文字与乐观用户消息，别让已经看到的内容从界面上消失
      return null;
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
    void doSend();
  }

  /** 真正发送。产物导出在回复完成后询问，发送阶段不再前置。 */
  async function doSend() {
    const content = input.trim();
    if (!content && files.length === 0) return;
    if (sending) return;
    setExportPrompt(null);
    const messageContent = content || "(见附件)";
    const pendingFiles = files;
    const pendingSkills = refSkills;
    const pendingKbs = refKbs;
    // 结合历史快照：none/pick 显式上行（UI 不再发 auto）
    const pendingContextMode = contextMode;
    const pendingPickedIds = pickedIds;
    // 发送即消费掉一次性的自选结合（chips 也随之消失），none 是常驻态不用清
    if (contextMode === "pick") {
      setPickedIds([]);
      setContextMode("none");
    }
    // 清空输入与附件要跟着发送走：确认弹框取消时输入必须原样保留。
    setInput("");
    setFiles([]);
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
    // 输入与附件已在 doSend 开头清掉（确认弹框取消时必须保留原输入，所以清空
    // 不能放在这里——走到这里说明已经真发送了）。
    // 新建 run 会覆盖上一轮的残留（含诊断）。不覆盖的话，这轮出错或被停止时回答下面
    // 会挂着上一轮模型的「实际使用：xxx」，等于给一次没调模型的生成配了张模型的凭证。
    setRuns((prev) => startRun(prev, runKey, { sessionId: sessionAtSend, startedAt: Date.now() }));

    // 本轮命中的导出技能 id（onDiag 的 diag.export_skill_id 带出）。
    let diagExportSkillId: number | null = null;

    const finish = async (sid = responseSessionId) => {
      if (finished) return;
      finished = true;
      controllersRef.current.delete(runKey);
      const refreshed = await settleAfterStream(sid, runKey, optimisticId);
      // 生成完成、回复已落库：引用的是导出型技能时询问是否导出，不自动弹框。
      if (sid !== null && diagExportSkillId !== null) {
        const msgs = refreshed ?? [];
        const lastUserId = [...msgs].reverse().find((m) => m.role === "user" && m.id > 0)?.id;
        const assistantId =
          lastUserId != null
            ? [...msgs].reverse().find((m) => m.role === "assistant" && m.id > lastUserId)?.id
            : undefined;
        if (assistantId != null) {
          setExportPrompt({ sessionId: sid, skillId: diagExportSkillId, messageId: assistantId });
        }
      }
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
          context_mode: pendingContextMode,
          context_message_ids: pendingContextMode === "pick" ? pendingPickedIds : [],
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
          onDiag: (d) => {
            setRuns((prev) => setDiag(prev, runKey, d));
            // diag 帧带出本轮命中的导出技能：完成后 finish() 据此询问是否导出
            if (d && typeof d.export_skill_id === "number") {
              diagExportSkillId = d.export_skill_id;
            }
          },
          onDone: () => finish(),
        }
      );
      controllersRef.current.set(runKey, controller);
      // 发送成功，清空附件（一个回合只绑定一次）。技能勾选是**会话级**状态：
      // 用户明确要求老会话保持勾选、可手动取消，新会话才从全不勾开始——不再随发送清空。
      setFiles([]);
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
  // 乐观消息与真实消息去重：activeSession 绑定后 SWR 会立刻拉到数据库里那条
  // 真实用户消息，而乐观副本要等生成结束的 settle 才清——这期间同一条消息
  // 会一真一假显示两个气泡（实测复现）。按内容比对：库里已有同文用户消息，
  // 乐观副本就不再渲染。后端拒收（409）时库里没有同文，乐观副本照常显示，
  // 用户的输入不会凭空消失。
  const realUserTexts = new Set(
    (activeSession ? (messages ?? []) : [])
      .filter((m) => m.role === "user")
      .map((m) => m.content)
  );
  visibleMessages.push(
    ...optimisticMessages
      .filter((pending) => pending.sessionId === activeSession)
      .filter((pending) => !realUserTexts.has(pending.message.content))
      .map((pending) => pending.message)
  );

  const exportSkillIdByMessageId: Record<number, number> = {};
  if (skills) {
    const byName = new Map(
      skills
        .filter((s) => (s.export_formats?.length ?? 0) > 0)
        .map((s) => [s.name, s.id]),
    );
    for (let i = 0; i < visibleMessages.length; i++) {
      const m = visibleMessages[i];
      if (m.role !== "assistant" || m.id <= 0) continue;
      const prev = i > 0 ? visibleMessages[i - 1] : undefined;
      if (!prev || prev.role !== "user") continue;
      const names = prev.meta?.skills ?? [];
      for (const name of names) {
        const skillId = byName.get(name);
        if (skillId != null) {
          exportSkillIdByMessageId[m.id] = skillId;
          break;
        }
      }
    }
  }

  function openExportPage(sessionId: number, skillId: number, messageId: number) {
    router.push(`/ai/export?session=${sessionId}&skill=${skillId}&message=${messageId}`);
    setExportPrompt(null);
  }

  async function handleArtifactPreview(artifact: SkillArtifactItem) {
    setPreviewLoadingId(artifact.id);
    try {
      setPreviewingArtifact(await getSkillArtifact(artifact.id));
    } catch (error) {
      alert("预览失败：" + (error instanceof Error ? error.message : "未知错误"));
    } finally {
      setPreviewLoadingId(null);
    }
  }
  return (
    <div className="flex flex-col gap-4 lg:flex-row lg:h-[calc(100vh-7rem)]">
      <SessionSidebar
        sessions={sessions}
        activeSession={activeSession}
        statusNow={statusNow}
        onOpen={openSession}
        onNew={handleNewSession}
        onDelete={handleDeleteSession}
      />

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

        <MessageList
          visibleMessages={visibleMessages}
          scrollRef={scrollRef}
          activeRun={activeRun}
          sending={sending}
          sendingSeconds={sendingSeconds}
          quietSecs={quietSecs}
          sessionArtifacts={sessionArtifacts}
          previewLoadingId={previewLoadingId}
          onArtifactPreview={(artifact) => void handleArtifactPreview(artifact)}
          activeArtifactErrors={activeArtifactErrors}
          backgroundSessionIds={backgroundSessionIds}
          sessions={sessions}
          onOpenSession={openSession}
          generationStatus={generationStatus}
          activeSessionInfo={activeSessionInfo}
          processingSeconds={processingSeconds}
          resetting={resetting}
          onResetGeneration={handleResetGeneration}
          onReattach={() => activeSession && attachSession(activeSession, activeSessionInfo?.generation_started_at ?? null)}
          onRefreshAfterRestart={() => { void mutateSessions(); if (activeSession) void mutateMessages(); }}
          activeDiag={activeDiag}
          openCitationId={openCitationId}
          setOpenCitationId={setOpenCitationId}
          exportSkillIdByMessageId={exportSkillIdByMessageId}
          onExportReply={(messageId, skillId) => {
            if (activeSession) openExportPage(activeSession, skillId, messageId);
          }}
          skills={skills}
          kbs={kbs}
          onKbChipClick={(kb) => setKbPreview(kb)}
        />

        {exportPrompt && exportPrompt.sessionId === activeSession ? (
          <div className="mx-5 mb-2 flex items-center justify-between gap-3 rounded-lg border border-border bg-muted/40 px-4 py-2.5">
            <p className="text-small text-foreground">是否导出这份回复？</p>
            <div className="flex items-center gap-2">
              <Button size="sm" variant="ghost" onClick={() => setExportPrompt(null)}>
                不用
              </Button>
              <Button
                size="sm"
                onClick={() =>
                  openExportPage(exportPrompt.sessionId, exportPrompt.skillId, exportPrompt.messageId)
                }
              >
                导出
              </Button>
            </div>
          </div>
        ) : null}

        <Composer
          input={input}
          setInput={setInput}
          sending={sending}
          stopping={stopping}
          onSend={handleSend}
          onStop={handleStop}
          files={files}
          uploading={uploading}
          onAddFiles={(list) => list.forEach((f) => handleAddFile(f))}
          onRemoveFile={(index) => setFiles((prev) => prev.filter((_, idx) => idx !== index))}
          skills={skills}
          refSkills={refSkills}
          setRefSkills={setRefSkills}
          kbs={kbs}
          refKbs={refKbs}
          setRefKbs={setRefKbs}
          contextMode={contextMode}
          setContextMode={setContextMode}
          pickedIds={pickedIds}
          setPickedIds={setPickedIds}
          onOpenPickModal={() => setPickModalOpen(true)}
          messages={messages}
        />
      </div>

      {pickModalOpen && (
        <PickHistoryDialog
          messages={messages}
          initialPicked={pickedIds}
          onClose={() => setPickModalOpen(false)}
          onConfirm={(ids) => {
            setPickedIds(ids);
            setContextMode("pick");
            setPickModalOpen(false);
          }}
        />
      )}

      {previewingArtifact && (
        <PreviewModal
          detail={previewingArtifact}
          onClose={() => setPreviewingArtifact(null)}
        />
      )}
      <Modal
        open={kbPreview != null}
        onClose={() => setKbPreview(null)}
        title={kbPreview?.name ?? "知识库"}
        footer={
          <>
            <Button variant="default" onClick={() => setKbPreview(null)}>
              关闭
            </Button>
            {kbPreview ? (
              <Button
                onClick={() => {
                  const id = kbPreview.id;
                  setKbPreview(null);
                  pushDeepLink(router.push, "/ai/knowledge", "kb", id);
                }}
              >
                打开知识库
              </Button>
            ) : null}
          </>
        }
      >
        <p className="whitespace-pre-wrap text-body text-foreground">
          {kbPreview?.description?.trim() || "暂无描述"}
        </p>
        <p className="mt-2 text-caption text-muted-foreground">
          文档 {kbPreview?.doc_count ?? "—"} 篇
        </p>
      </Modal>
    </div>
  );
}
