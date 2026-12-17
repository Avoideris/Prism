"use client";

/**
 * AI 对话的消息列表：历史消息气泡（附件 chips/本轮技能与知识库/引用来源/模型耗时）、本会话产物卡片、
 * 流式气泡、后台生成提示、终态横幅（中断/失败/诊断）与滚动容器。
 * 从 chat 页面抽离——组件只吃数据与回调，不持有状态（scrollRef 由页面传入，
 * 页面保有"消息变化自动滚到底"的 effect）。
 */
import { AlertTriangle, BookOpen, Bot, ChevronDown, ChevronRight, Eye, FileDown, FileText, Loader2, RefreshCw, Sparkles, User, XCircle } from "lucide-react";
import { Button } from "@/components/ui";
import { AssistantContent, artifactIcon } from "@/components/chat/MessageContent";
import { humanSize } from "@/components/artifacts/PreviewModal";
import { QUIET_HINT_SECONDS } from "@/components/chat/quiet";
import { collectTurnRefs } from "@/lib/chatTurnMeta";
import type { ChatMsg, ChatStreamDiag, KnowledgeBaseItem, SkillArtifactItem, ChatSessionItem, SkillItem } from "@/lib/hooks";
import type { ChatRunView } from "@/components/ai-chat/runs";

export interface MessageListProps {
  visibleMessages: ChatMsg[];
  scrollRef: React.RefObject<HTMLDivElement>;
  activeRun: ChatRunView | null;
  sending: boolean;
  sendingSeconds: number;
  quietSecs: number;
  sessionArtifacts: SkillArtifactItem[] | undefined;
  previewLoadingId: number | null;
  onArtifactPreview: (artifact: SkillArtifactItem) => void;
  artifactDownloadingId: number | null;
  onArtifactDownload: (artifact: SkillArtifactItem) => void;
  activeArtifactErrors: string[];
  backgroundSessionIds: number[];
  sessions: ChatSessionItem[] | undefined;
  onOpenSession: (id: number) => void;
  generationStatus: string;
  activeSessionInfo: ChatSessionItem | null | undefined;
  processingSeconds: number;
  resetting: boolean;
  onResetGeneration: () => void;
  onReattach: () => void;
  onRefreshAfterRestart: () => void;
  activeDiag: ChatStreamDiag | null;
  openCitationId: string | null;
  setOpenCitationId: (v: string | null) => void;
  /** 助手气泡 id → 可导出技能 id；没有入口就不渲染「导出」。 */
  exportSkillIdByMessageId?: Record<number, number>;
  onExportReply?: (messageId: number, skillId: number) => void;
  /** 普通对话导出：任意助手回复都能导出（不依赖技能）。给了就每条助手消息都有「导出」入口。 */
  onExportMessage?: (messageId: number) => void;
  /** 解析本轮用户消息 meta.skills / meta.kb 的目录。 */
  skills?: SkillItem[];
  kbs?: KnowledgeBaseItem[];
  /** 点知识库芯片：弹简介并可跳到知识库页。 */
  onKbChipClick?: (kb: { id: number; name: string; description: string | null; doc_count: number | null }) => void;
}

export function MessageList({
  visibleMessages,
  scrollRef,
  activeRun,
  sending,
  sendingSeconds,
  quietSecs,
  sessionArtifacts,
  previewLoadingId,
  onArtifactPreview,
  artifactDownloadingId,
  onArtifactDownload,
  activeArtifactErrors,
  backgroundSessionIds,
  sessions,
  onOpenSession,
  generationStatus,
  activeSessionInfo,
  processingSeconds,
  resetting,
  onResetGeneration,
  onReattach,
  onRefreshAfterRestart,
  activeDiag,
  openCitationId,
  setOpenCitationId,
  exportSkillIdByMessageId,
  onExportReply,
  onExportMessage,
  skills,
  kbs,
  onKbChipClick,
}: MessageListProps) {
  return (
    <>
      {/* 消息 */}
      <div ref={scrollRef} className="min-h-0 flex-1 space-y-4 overflow-y-auto px-4 py-5 sm:px-6">
          {visibleMessages.length === 0 ? (
            <div className="flex h-full flex-col items-center justify-center text-center text-muted-foreground">
              <Bot className="mb-3 h-9 w-9 text-muted-foreground" />
              <p className="text-body font-medium text-foreground">新对话</p>
            </div>
          ) : (
            visibleMessages.map((m, i) => {
              const prev = i > 0 ? visibleMessages[i - 1] : undefined;
              const turnRefs =
                m.role === "assistant" && prev?.role === "user"
                  ? collectTurnRefs(prev.meta?.skills, prev.meta?.kb, skills, kbs)
                  : { skills: [], kbs: [] };
              return (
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
                    "min-w-0 max-w-[calc(100%-2.75rem)] break-words rounded-md px-4 py-3 text-small leading-relaxed sm:max-w-[min(80%,860px)] " +
                    (m.role === "user" ? "bg-foreground text-background" : "border border-border bg-muted/30 text-foreground")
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
                  {m.role === "assistant" ? (
                    <AssistantContent content={m.content} />
                  ) : (
                    <span className="whitespace-pre-wrap">{m.content}</span>
                  )}
                  {m.role === "assistant" && (turnRefs.skills.length > 0 || turnRefs.kbs.length > 0) ? (
                    <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
                      {turnRefs.skills.map((s) => (
                        <span
                          key={`skill-${s.key}`}
                          title={s.description || s.name}
                          className="inline-flex items-center gap-1 rounded-full border border-border bg-background/60 px-2 py-0.5 text-caption text-muted-foreground"
                        >
                          <Sparkles className="h-3 w-3" /> {s.name}
                        </span>
                      ))}
                      {turnRefs.kbs.map((kb) => (
                        <button
                          key={`kb-${kb.id}`}
                          type="button"
                          onClick={() => onKbChipClick?.(kb)}
                          title={kb.description || kb.name}
                          className="inline-flex items-center gap-1 rounded-full border border-border bg-background/60 px-2 py-0.5 text-caption text-muted-foreground transition-colors hover:border-accent hover:text-primary"
                        >
                          <BookOpen className="h-3 w-3" /> {kb.name}
                        </button>
                      ))}
                    </div>
                  ) : null}
                  {/* 知识库引用来源：[n] 与正文里的标注对应，展开核对出处 */}
                  {m.role === "assistant" && m.meta?.citations && m.meta.citations.length > 0 ? (
                    <div className="mt-1.5">
                      <button
                        type="button"
                        onClick={() =>
                          setOpenCitationId(openCitationId === String(m.id) ? null : String(m.id))
                        }
                        className="inline-flex items-center gap-1 text-caption text-muted-foreground transition-colors hover:text-foreground"
                      >
                        <BookOpen className="h-3 w-3" /> 引用来源 ({m.meta.citations.length})
                        {openCitationId === String(m.id) ? (
                          <ChevronDown className="h-3 w-3" />
                        ) : (
                          <ChevronRight className="h-3 w-3" />
                        )}
                      </button>
                      {openCitationId === String(m.id) ? (
                        <ol className="mt-1.5 space-y-1.5 rounded-lg bg-background/60 p-2.5">
                          {m.meta.citations.map((c, i) => (
                            <li key={c.chunk_id} className="text-caption text-muted-foreground">
                              <span className="font-medium text-foreground">[{i + 1}]</span>{" "}
                              {c.doc_name || `文档${c.doc_id}`} · 片段#{c.seq} · score {c.score}
                              {c.snippet ? (
                                <div className="mt-0.5 line-clamp-2 opacity-80">{c.snippet}</div>
                              ) : null}
                            </li>
                          ))}
                        </ol>
                      ) : null}
                    </div>
                  ) : null}
                  {m.role === "assistant" && sessionArtifacts?.some((artifact) => artifact.message_id === m.id) ? (
                    <section className="mt-3 space-y-2 rounded-lg border border-border bg-card/70 p-2.5" aria-label="此回复生成的产物">
                      <p className="text-caption font-medium text-foreground">此回复生成的文件</p>
                      {sessionArtifacts.filter((artifact) => artifact.message_id === m.id).map((artifact) => (
                        <div key={artifact.id} className="flex min-w-0 items-center gap-2 rounded-md border border-border/70 bg-background/70 px-2.5 py-2">
                          {artifactIcon(artifact.filename)}
                          <div className="min-w-0 flex-1">
                            <p className="truncate text-small font-medium text-foreground">{artifact.filename}</p>
                            <p className="text-caption text-muted-foreground">{humanSize(artifact.size_bytes)}</p>
                          </div>
                          <Button size="sm" variant="ghost" disabled={previewLoadingId === artifact.id} onClick={() => onArtifactPreview(artifact)}><Eye className="h-3.5 w-3.5" />预览</Button>
                          <Button size="sm" variant="ghost" disabled={artifactDownloadingId === artifact.id} onClick={() => onArtifactDownload(artifact)}>{artifactDownloadingId === artifact.id ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <FileDown className="h-3.5 w-3.5" />}下载</Button>
                        </div>
                      ))}
                    </section>
                  ) : null}
                  {/* 模型/耗时在左，主题主色导出按钮贴气泡右下。 */}
                  {m.role === "assistant" &&
                  ((m.model || m.duration_ms != null) ||
                    (m.id > 0 && (exportSkillIdByMessageId?.[m.id] != null || onExportMessage))) ? (
                    <div className="mt-1.5 flex items-center justify-between gap-2">
                      <div className="text-caption text-faint-foreground">
                        {m.model || (m.duration_ms != null ? "无模型收口" : "")}
                        {m.duration_ms != null ? ` · ${(m.duration_ms / 1000).toFixed(1)}s` : ""}
                      </div>
                      {m.id > 0 && (exportSkillIdByMessageId?.[m.id] != null || onExportMessage) ? (
                        <Button
                          size="sm"
                          variant="primary"
                          onClick={() => {
                            const skillId = exportSkillIdByMessageId?.[m.id];
                            if (skillId != null && onExportReply) onExportReply(m.id, skillId);
                            else onExportMessage?.(m.id);
                          }}
                        >
                          <FileDown className="h-3.5 w-3.5" />
                          导出
                        </Button>
                      ) : null}
                    </div>
                  ) : null}
                </div>
              </div>
              );
            })
          )}
          {sessionArtifacts && sessionArtifacts.some((artifact) => artifact.message_id == null) ? (
            <section className="ml-11 max-w-[860px] space-y-3 rounded-xl border border-border bg-card/80 p-3 shadow-sm" aria-label="本会话生成的 AI 产物">
              <div className="flex items-start justify-between gap-3">
                <div>
                  <p className="text-small font-semibold text-foreground">生成的 AI 产物</p>
                  <p className="mt-0.5 text-caption text-muted-foreground">本次对话已生成，可直接预览或下载</p>
                </div>
                <span className="shrink-0 rounded-full bg-primary/10 px-2 py-0.5 text-caption font-medium text-primary">{sessionArtifacts.filter((artifact) => artifact.message_id == null).length} 个文件</span>
              </div>
              <div className="grid gap-2 sm:grid-cols-2">
                {sessionArtifacts.filter((artifact) => artifact.message_id == null).map((artifact) => (
                  <div
                    key={artifact.id}
                    className="flex min-w-0 items-center gap-2 rounded-lg border border-border bg-background/60 px-3 py-2"
                  >
                    {artifactIcon(artifact.filename)}
                    <div className="min-w-0 flex-1">
                      <p className="truncate text-small font-medium text-foreground">{artifact.filename}</p>
                      <p className="text-caption text-muted-foreground">{humanSize(artifact.size_bytes)}</p>
                    </div>
                    <div className="flex shrink-0 items-center gap-1">
                      <Button
                        size="sm"
                        variant="ghost"
                        disabled={previewLoadingId === artifact.id}
                        onClick={() => onArtifactPreview(artifact)}
                      >
                      {previewLoadingId === artifact.id ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <Eye className="h-3.5 w-3.5" />
                      )}
                      预览
                      </Button>
                      <Button
                        size="sm"
                        variant="ghost"
                        disabled={artifactDownloadingId === artifact.id}
                        onClick={() => onArtifactDownload(artifact)}
                      >
                        {artifactDownloadingId === artifact.id ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <FileDown className="h-3.5 w-3.5" />}
                        下载
                      </Button>
                    </div>
                  </div>
                ))}
              </div>
            </section>
          ) : null}
          {activeArtifactErrors.length > 0 ? (
            <div className="ml-11 max-w-[75%] space-y-1">
              {activeArtifactErrors.map((error, index) => (
                <div
                  key={`${error}-${index}`}
                  className="flex items-start gap-2 rounded-md border border-warning/30 bg-warning/5 px-3 py-2 text-caption text-warning"
                >
                  <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                  <span>{error}</span>
                </div>
              ))}
            </div>
          ) : null}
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
                  onClick={() => onOpenSession(id)}
                  className="rounded border border-border px-1.5 py-0.5 text-foreground transition-colors hover:border-accent hover:text-primary"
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
                  className="ml-auto inline-flex items-center gap-1 text-caption text-foreground hover:text-primary"
                  onClick={onReattach}
                ><RefreshCw className="h-3 w-3" />重新接入</button>
              </div>
            ) : (
              <div className="flex flex-wrap items-center gap-2 rounded-md border border-border bg-muted/40 px-3 py-2 text-small text-muted-foreground">
                <AlertTriangle className="h-4 w-4" />
                {/* live=false 而状态位还停在 processing：后端根本没有在跑的任务，
                    只可能是生成期间后端进程重启过。别再说"页面会自动更新结果"——不会。 */}
                <span>状态停在处理中（已 {processingSeconds}s），但后端已没有在跑的生成任务（生成期间后端重启过）。</span>
                <button
                  className="ml-auto inline-flex items-center gap-1 text-caption text-foreground hover:text-primary"
                  onClick={onRefreshAfterRestart}
                ><RefreshCw className="h-3 w-3" />刷新</button>
                {/* 不必干等看门狗到点：一键解除状态位，已生成的消息不动 */}
                <button
                  className="inline-flex items-center gap-1 rounded border border-border px-2 py-0.5 text-caption text-foreground transition-colors hover:border-destructive hover:text-destructive disabled:opacity-50"
                  disabled={resetting}
                  onClick={onResetGeneration}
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
              {(activeDiag.mcp_calls?.length ?? 0) > 0 ? (
                <div className="mt-1">
                  <p>MCP：{activeDiag.mcp_servers?.join("、")}</p>
                  <ul className="mt-0.5 space-y-0.5">
                    {activeDiag.mcp_calls?.map((call, index) => (
                      <li key={`${call.server}-${call.tool}-${index}`} className={call.status === "completed" ? "text-success" : "text-destructive"}>
                        {call.server} / {call.tool} → {call.status === "completed" ? "完成" : "失败"} · {(call.duration_ms / 1000).toFixed(1)}s
                      </li>
                    ))}
                  </ul>
                </div>
              ) : null}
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
    </>
  );
}
