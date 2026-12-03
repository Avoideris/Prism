"use client";

import { useState, useEffect, useRef } from "react";
import { useRouter } from "next/navigation";
import useSWR from "swr";
import { AlertTriangle, CheckCircle2, Loader2, Sparkles, XCircle } from "lucide-react";
import { fetcher } from "@/lib/swr";
import { readParam, useDeepLinkParam, pushDeepLink } from "@/lib/deepLink";
import { normalizeUiContextMode } from "@/lib/chatTurnMeta";
import { useBulkSelection, BulkToolbar, BulkCheckbox } from "@/components/ui/BulkActions";
import { Button, Modal, Select } from "@/components/ui";
import {
  useChatSessions,
  deleteChatSession,
  useLLMConfigs,
  useSkills,
  useKnowledgeBases,
  useAvailableMcpServers,
  uploadChatFile,
  useUploadLimits,
  getSkillArtifact,
  type ChatMsg,
  type ChatFileRef,
  type SkillArtifactItem,
  type SkillArtifactDetail,
} from "@/lib/hooks";
import { error as toastError } from "@/lib/toast";
import { PreviewModal } from "@/components/artifacts/PreviewModal";
import { Composer } from "@/components/chat/Composer";
import { SessionSidebar, processingSecondsOf } from "@/components/chat/SessionSidebar";
import { PickHistoryDialog } from "@/components/chat/PickHistoryDialog";
import { MessageList } from "@/components/chat/MessageList";
import { useChatRuns } from "@/components/ai-chat/useChatRuns";

/** AI 对话 —— run 生命周期（发送/挂流/停止/善后 + 乐观消息 + 诊断）抽进 useChatRuns，
 *  本组件只管会话导航、composer 输入侧状态、以及渲染。 */
export default function AIChatPage() {
  const router = useRouter();
  const { data: sessions, mutate: mutateSessions } = useChatSessions();
  const { data: llmConfigs } = useLLMConfigs();
  const { data: uploadLimits } = useUploadLimits();
  const [activeSession, setActiveSession] = useState<number | null>(null);
  const [input, setInput] = useState("");
  const [selectedLLM, setSelectedLLM] = useState<number | null>(null);
  /** 引用来源展开的 assistant 消息 id（一次只展开一条，再点收起）。 */
  const [openCitationId, setOpenCitationId] = useState<string | null>(null);

  // keepPreviousData=false：切会话/新建会话时宁可短暂空白，也不能把上一个会话的
  // 消息和产物挂在当前会话名下显示。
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

  // 本轮技能命中后询问是否导出；确认则跳转格式页。null = 不显示条带。
  const [exportPrompt, setExportPrompt] = useState<{
    sessionId: number;
    skillId: number;
    messageId: number;
  } | null>(null);

  // ==== run 生命周期（发送/挂流/停止/重置/善后 + 乐观消息 + 诊断）====
  const {
    activeRun,
    sending,
    sendingSeconds,
    quietSecs,
    backgroundSessionIds,
    statusNow,
    optimisticMessages,
    stopping,
    resetting,
    send,
    stop: handleStop,
    reset: handleResetGeneration,
    attach: attachSession,
    clearDraftView,
  } = useChatRuns({
    activeSession,
    setActiveSession,
    sessions,
    mutateSessions,
    mutateMessages,
    setExportPrompt,
  });

  const scrollRef = useRef<HTMLDivElement>(null);
  const sessionInitializedRef = useRef(false);
  /** 深链：`?session=<id>` 指定要打开哪个会话（铃铛通知点进来）。 */
  const deepSession = useDeepLinkParam("session");
  const handledSessionRef = useRef<string | null>(null);

  // 引用 skills / 知识库 数据（可多选挂到下一次发送）
  const { data: skills } = useSkills();
  const { data: kbs } = useKnowledgeBases();
  const { data: mcpServers } = useAvailableMcpServers();
  const [refSkills, setRefSkills] = useState<string[]>([]);
  const [refKbs, setRefKbs] = useState<number[]>([]);
  const [selectedMcpServers, setSelectedMcpServers] = useState<number[]>([]);
  /**
   * 上下文结合方式：仅本次 / 自选。历史「自动结合」已下线，读到 auto 一律当 none。
   * 按会话存 localStorage：切回会话仍是上次的选择，删会话清键。
   */
  const [contextMode, setContextMode] = useState<"none" | "pick">("none");
  const [pickedIds, setPickedIds] = useState<number[]>([]);
  /** 自选历史回复的弹框 */
  const [pickModalOpen, setPickModalOpen] = useState(false);
  // 已上传待发附件
  const [files, setFiles] = useState<ChatFileRef[]>([]);
  const [uploading, setUploading] = useState(false);
  /** 导出部分失败的后端原句，按 session 持有；切回会话仍显示，切会话不串台。 */
  const [artifactErrors] = useState<Record<number, string[]>>({});
  const activeArtifactErrors = activeSession ? artifactErrors[activeSession] ?? [] : [];
  const [previewingArtifact, setPreviewingArtifact] = useState<SkillArtifactDetail | null>(null);
  const [previewLoadingId, setPreviewLoadingId] = useState<number | null>(null);
  const [kbPreview, setKbPreview] = useState<{
    id: number;
    name: string;
    description: string | null;
    doc_count: number | null;
  } | null>(null);

  // contextMode/pickedIds 的 localStorage 持久化（按会话）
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

  // MCP 勾选按会话持久化；新会话默认不启用，避免工具在用户不知情时自动加入。
  useEffect(() => {
    if (activeSession === null) { setSelectedMcpServers([]); return; }
    try {
      const raw = window.localStorage.getItem(`prism:chat:mcp:${activeSession}`);
      const parsed = raw ? JSON.parse(raw) : [];
      setSelectedMcpServers(Array.isArray(parsed) ? parsed.filter(Number.isInteger) : []);
    } catch {
      setSelectedMcpServers([]);
    }
  }, [activeSession]);
  useEffect(() => {
    if (activeSession === null) return;
    try {
      window.localStorage.setItem(
        `prism:chat:mcp:${activeSession}`,
        JSON.stringify(selectedMcpServers),
      );
    } catch {
      // 隐私模式或配额不足不阻断对话。
    }
  }, [activeSession, selectedMcpServers]);

  /** 切到某个已有会话。 */
  function openSession(id: number) {
    setActiveSession(id);
  }

  /** 打开一个干净的「新对话」：交还草稿视图归属（run 状态在 useChatRuns 里）。 */
  function openNewDraft() {
    setActiveSession(null);
    clearDraftView();
  }

  async function handleAddFile(file: File) {
    // 上限由后端给（`/system/upload-limits`），前端**不写死**。值还没到就跳过预检：
    // 这里只是省一次白传，真正的拦截在服务端，超限同样返回这句提示。
    const maxBytes = uploadLimits?.max_upload_size_bytes;
    if (maxBytes != null && file.size > maxBytes) {
      toastError(`文件超过限制（最大 ${uploadLimits!.max_upload_size_mb}MB）`);
      return;
    }
    setUploading(true);
    try {
      const ref = await uploadChatFile(file);
      setFiles((prev) => [...prev, ref]);
    } catch (e) {
      toastError("上传失败：" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setUploading(false);
    }
  }

  useEffect(() => {
    if (!sessions) return;
    // 深链：铃铛里点一条 AI 通知会带 ?session=<id> 进来，它必须**赢过**"默认打开第一个"。
    if (deepSession && handledSessionRef.current !== deepSession) {
      handledSessionRef.current = deepSession;
      const id = Number(deepSession);
      if (Number.isFinite(id) && id > 0 && sessions.some((s) => s.id === id)) {
        sessionInitializedRef.current = true;
        openSession(id);
        return;
      }
      // 会话已被删掉：往下走默认逻辑，别留白屏
    }
    if (sessionInitializedRef.current) return;
    // 地址明明带着 ?session= 却先把第一个会话打开会闪一下别人的对话；先读一次地址让给上面那段。
    if (handledSessionRef.current === null && readParam(window.location.search, "session")) {
      return;
    }
    sessionInitializedRef.current = true;
    if (activeSession === null && sessions.length > 0) {
      openSession(sessions[0].id);
    }
  }, [sessions, activeSession, deepSession]);

  useEffect(() => {
    scrollRef.current?.scrollTo({ top: scrollRef.current.scrollHeight, behavior: "smooth" });
  }, [messages, optimisticMessages, activeRun?.text, sending]);

  function handleSend() {
    const content = input.trim();
    if (!content && files.length === 0) return;
    // 只挡**眼前这一个**视图：别的会话在生成时照样能发
    if (sending) return;
    void send(
      { content, files, skills: refSkills, kbs: refKbs, mcpServers: selectedMcpServers, contextMode, pickedIds, llmConfigId: selectedLLM },
      {
        onCommit: () => {
          setExportPrompt(null);
          // 发送即消费掉一次性的自选结合（chips 也随之消失），none 是常驻态不用清
          if (contextMode === "pick") { setPickedIds([]); setContextMode("none"); }
          // 清空输入与附件跟着发送走；确认弹框已下线，走到这里就是真发送。
          setInput("");
          setFiles([]);
        },
        // 发送成功后清附件 + 知识库引用（技能勾选是会话级状态，不随发送清空）。
        onAccepted: () => { setFiles([]); setRefKbs([]); },
      }
    );
  }

  function handleNewSession() {
    openNewDraft();
  }

  async function handleDeleteSession(id: number, e: React.MouseEvent) {
    e.stopPropagation();
    if (!confirm("删除该会话？")) return;
    await deleteChatSession(id);
    if (activeSessionRef.current === id) openNewDraft();
    await mutateSessions();
  }

  const activeSessionRef = useRef(activeSession); activeSessionRef.current = activeSession;
  async function onBulkDelete(id: number) {
    const session = sessions?.find((row) => row.id === id);
    if (!session || session.generation_status === "processing" || session.live || backgroundSessionIds.includes(id) || (sending && activeSession === id)) {
      throw new Error("会话正在生成或已不可见，请先停止生成再删除");
    }
    await deleteChatSession(id);
    if (activeSessionRef.current === id) openNewDraft();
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
  // 乐观消息与真实消息去重：按内容比对，库里已有同文用户消息就不再渲染乐观副本
  // （后端拒收 409 时库里没有同文，乐观副本照常显示，用户输入不会凭空消失）。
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
  const promptHistory = visibleMessages
    .filter((message) => message.role === "user")
    .map((message) => message.content);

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
      toastError("预览失败：" + (error instanceof Error ? error.message : "未知错误"));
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
        onBulkDelete={onBulkDelete}
        protectedIds={new Set(backgroundSessionIds)}
        sendingSessionId={sending ? activeSession : null}
      />

      {/* 对话区 */}
      <div data-surface="panel" className="flex min-h-[60vh] min-w-0 flex-1 flex-col overflow-hidden rounded-md border border-border bg-card lg:min-h-0">
        {/* 顶栏 */}
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border px-4 py-3 sm:px-5">
          <div className="flex min-w-0 flex-wrap items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded-md bg-foreground text-background">
              <Sparkles className="h-4 w-4" />
            </div>
            <div className="leading-tight">
              <div className="text-small font-semibold text-foreground">AI 测试助手</div>
              <div className="text-caption text-muted-foreground">
                {hasKey ? "已接入大模型" : "未配置 API Key(本地降级模式)"}
              </div>
            </div>
            <Select
              aria-label="选择大模型"
              value={selectedLLM ?? ""}
              onChange={(e) => setSelectedLLM(e.target.value ? Number(e.target.value) : null)}
              className="min-w-0 max-w-full text-caption sm:max-w-52"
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
          promptHistory={promptHistory}
          historyScope={activeSession ?? "new"}
          mcpServers={mcpServers}
          selectedMcpServers={selectedMcpServers}
          setSelectedMcpServers={setSelectedMcpServers}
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
