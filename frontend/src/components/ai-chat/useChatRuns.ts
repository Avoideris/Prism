import { useState, useEffect, useRef } from "react";
import { mutate as mutateCache } from "swr";
import { fetcher } from "@/lib/swr";
import { parseServerTime } from "@/lib/utils";
import {
  sendChatStream,
  attachChatStream,
  stopChatGeneration,
  resetChatGeneration,
  type ChatMsg,
  type ChatFileRef,
  type ChatSessionItem,
} from "@/lib/hooks";
import { success, error as toastError } from "@/lib/toast";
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

export type PendingChatMessage = {
  sessionId: number | null;
  message: ChatMsg;
};

/** doSend 需要的一次性快照：发送那一刻的输入/附件/引用/上下文/模型。 */
export interface ChatSendPayload {
  content: string;
  files: ChatFileRef[];
  skills: string[];
  skillInputs: Record<number, Record<string, string>>;
  kbs: number[];
  mcpServers: number[];
  contextMode: "none" | "pick" | "auto";
  pickedIds: number[];
  llmConfigId: number | null;
  promptPresetId: number | null;
  expertId: number | null;
}

/** 发送流程里对 composer 侧状态的两处清理。 */
export interface ChatSendComposerHooks {
  /** 提交发送那一刻：清导出条、清一次性自选结合、清输入与附件。 */
  onCommit: () => void;
  /** 流已成功挂上（拿到 controller）后：再清一次附件 + 清知识库引用。 */
  onAccepted: () => void;
}

export interface UseChatRunsArgs {
  activeSession: number | null;
  setActiveSession: (id: number | null) => void;
  sessions: ChatSessionItem[] | undefined;
  mutateSessions: () => Promise<unknown>;
  mutateMessages: () => Promise<unknown>;
  setExportPrompt: (
    prompt: { sessionId: number; skillId: number; messageId: number } | null
  ) => void;
}

export function useChatRuns({
  activeSession,
  setActiveSession,
  sessions,
  mutateSessions,
  mutateMessages,
  setExportPrompt,
}: UseChatRunsArgs) {
  const [runs, setRuns] = useState<RunMap>(EMPTY_RUNS);
  const [draftInView, setDraftInView] = useState<string | null>(null);
  const [resetting, setResetting] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [statusNow, setStatusNow] = useState(() => Date.now());
  const [optimisticMessages, setOptimisticMessages] = useState<PendingChatMessage[]>([]);

  /** 每条流的 AbortController。**abort 只退订**，后端那条 run 照跑。 */
  const controllersRef = useRef<Map<string, AbortController>>(new Map());
  /** 新会话在拿到 id 之前的草稿序号。 */
  const draftSeqRef = useRef(0);
  /** 已经挂过流的会话：会话列表每 3 秒轮询一次，没这个会被反复触发重挂。 */
  const attachedRef = useRef<Set<number>>(new Set());

  // 当前正在看的那个会话的流式态（其余会话的 run 照样在跑，只是不显示）
  const activeRun =
    activeSession !== null ? runForSession(runs, activeSession) : runForKey(runs, draftInView);
  const sending = activeRun?.status === "streaming";
  const sendingSeconds = elapsedSeconds(activeRun, statusNow);
  const quietSecs = runQuietSeconds(activeRun, statusNow);
  const backgroundSessionIds = streamingSessionIds(runs).filter((id) => id !== activeSession);
  // 回调里要读"用户此刻在看哪个会话/哪条草稿"，闭包捕获的值会过期
  const runsRef = useRef(runs);
  runsRef.current = runs;
  const activeSessionRef = useRef(activeSession);
  activeSessionRef.current = activeSession;
  const draftInViewRef = useRef(draftInView);
  draftInViewRef.current = draftInView;

  /** 交还草稿视图归属（「新建对话」/绑定会话后调用）。 */
  function clearDraftView() {
    draftInViewRef.current = null;
    setDraftInView(null);
  }

  useEffect(() => {
    const timer = window.setInterval(() => setStatusNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);

  // 切到某个会话时，如果后端正有一条 run 在跑（live），把它挂回来（from=0 先重放已产出内容）。
  // 只挂当前在看这一个：同源 HTTP/1.1 只给约 6 个并发，全挂会把 3 秒一次的会话轮询饿死。
  useEffect(() => {
    if (activeSession === null || !sessions) return;
    const info = sessions.find((s) => s.id === activeSession);
    if (!info?.live) return;
    // 按 sessionId 找而不是按 `s:<id>` 找：新会话那条 run 的 key 一直是 `new:<n>`。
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

  // 卸载时只退订，不停生成——「离开页面也继续生成」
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
  async function settleAfterStream(
    sessionId: number | null,
    key: string,
    optimisticId?: number
  ): Promise<ChatMsg[] | null> {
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
          // 清除判定按内容对账，不按计数：库里已有同文用户消息 = 真身已落库，乐观副本退场。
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

  /** 把某会话正在跑的后台生成挂回本页（切回页面 / 首次加载时用）。from=0 先重放再跟随。 */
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

  /**
   * 发送一条消息。产物导出在回复完成后询问，发送阶段不再前置。
   * payload 是发送那一刻 composer 的快照；composer.onCommit/onAccepted 负责清理输入侧状态。
   */
  async function send(payload: ChatSendPayload, composer: ChatSendComposerHooks) {
    if (sending) return;
    composer.onCommit();
    const messageContent = payload.content || "(见附件)";
    const pendingFiles = payload.files;
    const pendingSkills = payload.skills;
    const pendingSkillInputs = payload.skillInputs;
    const pendingKbs = payload.kbs;
    const pendingMcpServers = payload.mcpServers;
    const pendingContextMode = payload.contextMode;
    const pendingPickedIds = payload.pickedIds;
    const pendingLLM = payload.llmConfigId;
    const pendingPresetId = payload.promptPresetId;
    const pendingExpertId = payload.expertId;
    const sessionAtSend = activeSession;
    let responseSessionId = sessionAtSend;
    let finished = false;
    const optimisticId = -Date.now();
    /**
     * 这条流的 run key，从头到尾不变（含拿到会话 id 之后）。必须是 const：
     * 回调里的 setRuns 都是延迟执行的，捕获会被改写的变量会在不存在的 key 上空转。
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
            mcp: pendingMcpServers,
          },
          created_at: new Date().toISOString(),
        },
      },
    ]);
    // 新建 run 覆盖上一轮残留（含诊断），否则出错/停止时回答下面会挂着上一轮的"实际使用：xxx"。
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
      const requestPayload: Parameters<typeof sendChatStream>[0] & { skill_inputs: Record<number, Record<string, string>> } = {
          session_id: sessionAtSend ?? undefined,
          content: messageContent,
          llm_config_id: pendingLLM ?? undefined,
          ref_skills: pendingSkills,
          skill_inputs: pendingSkillInputs,
          ref_kbs: pendingKbs,
          mcp_server_ids: pendingMcpServers,
          files: pendingFiles,
          context_mode: pendingContextMode,
          context_message_ids: pendingContextMode === "pick" ? pendingPickedIds : [],
          prompt_preset_id: pendingPresetId ?? undefined,
          expert_id: pendingExpertId ?? undefined,
      };
      const controller = sendChatStream(
        requestPayload,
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
              // 只在用户**还停在这个空白页**时才跟着跳过去；他已切走就别抢方向盘。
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
            toastError("回答失败：" + e);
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
      // 发送成功，清空附件 + 知识库引用（技能勾选是会话级状态，不随发送清空）。
      composer.onAccepted();
    } catch (e) {
      toastError("发送失败：" + (e instanceof Error ? e.message : "未知错误"));
      await finish(responseSessionId ?? undefined);
    }
  }

  /**
   * 停止：调后端 stop 端点真取消那条后台 run。本地这条流不 abort：还要靠它收下 stopped 帧和
   * [DONE] 走正常收尾（已生成的半截回复由后端保留）。
   */
  async function stop() {
    if (activeSession === null) {
      // 新会话的 id 还没回来（头帧之前的极短窗口）：没法定位后端那条 run
      toastError("会话还在创建中，请等一两秒再点停止");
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
        toastError(res.message || "后端已没有正在运行的生成任务");
        setRuns((prev) => finishRun(prev, runKey));
      }
    } catch (e) {
      toastError("停止失败：" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setStopping(false);
    }
    // 已生成的部分内容后端会保留，稍后拉一次就能看到
    setTimeout(() => {
      void mutateSessions();
      if (activeSession) void mutateMessages();
    }, 600);
  }

  async function reset() {
    if (!activeSession) return;
    setResetting(true);
    try {
      const res = await resetChatGeneration(activeSession);
      await mutateSessions();
      await mutateMessages();
      if (res.message) success(res.message);
    } catch (e) {
      toastError("重置失败：" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setResetting(false);
    }
  }

  return {
    runs,
    activeRun,
    sending,
    sendingSeconds,
    quietSecs,
    backgroundSessionIds,
    statusNow,
    draftInView,
    optimisticMessages,
    stopping,
    resetting,
    send,
    stop,
    reset,
    attach: attachSession,
    clearDraftView,
  };
}
