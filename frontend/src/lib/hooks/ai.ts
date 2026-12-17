// AI 对话（含 SSE 流式机制）。
import { mutate } from "swr";
import api from "../api";
import { useApi } from "../swr";
export * from "./aiConfig";

export interface ChatSessionItem {
  id: number;
  title: string;
  llm_config_id?: number | null;
  message_count: number;
  created_at?: string | null;
  /** aborted = 手动停止或后端进程关停（模型侧没报错），与 failed 区分开显示。 */
  generation_status?: "idle" | "processing" | "completed" | "failed" | "aborted";
  generation_error?: string | null;
  generation_started_at?: string | null;
  /**
   * 后端此刻真有一条在跑的生成任务。与 processing 不同：状态位可能是上个进程留下的孤儿，
   * 只有 live 为真时重新挂流才拿得到内容。
   */
  live?: boolean;
}

export function useChatSessions() {
  return useApi<ChatSessionItem[]>("/ai/sessions", {
    refreshInterval: 3000,
  });
}

/** 手动解除会话的「处理中」状态。已生成的消息不动，只改状态位。 */
export async function resetChatGeneration(sessionId: number) {
  const res = (await api.post(
    `/ai/sessions/${sessionId}/reset-generation`,
    {}
  )) as {
    code: number;
    message: string;
    data: {
      id: number;
      previous_status: string;
      elapsed_seconds?: number;
      generation_error?: string | null;
    };
  };
  await mutate("/ai/sessions");
  return res;
}

export interface ChatMsg {
  id: number;
  role: string;
  content: string;
  attachments: unknown[];
  meta?: {
    files?: { name: string; url: string; content_type?: string; size?: number }[];
    kb?: number[];
    skills?: string[];
    mcp?: number[];
    /** assistant 消息：本轮知识库引用来源（[n] 与正文里的标注对应） */
    citations?: {
      kb_id: number;
      kb_name?: string;
      doc_id: number;
      doc_name?: string;
      seq: number;
      chunk_id: number;
      score: number;
      snippet?: string;
    }[];
  } | null;
  created_at: string | null;
  /** 这条回复实际由哪个模型产出。null 表示一个配置都没连上（正文是降级文案，不能填试过的模型名）。 */
  model?: string | null;
  provider?: string | null;
  /** 这一轮生成花了多久（毫秒）。没连上模型也照记：那是"卡了多久"唯一有用的数字。 */
  duration_ms?: number | null;
}

/** AI 对话引用的文件附件（已上传）。 */
export interface ChatFileRef {
  name: string;
  url: string;
  content_type?: string | null;
  size: number;
}

/** 上传 AI 对话文件，返回可引用的 url。上限由后端 `settings.MAX_UPLOAD_SIZE_MB` 决定
 * （前端预检请读 `useUploadLimits()`，别写死）。 */
export async function uploadChatFile(file: File): Promise<ChatFileRef> {
  const token =
    typeof window !== "undefined" ? localStorage.getItem("atp_token") : null;
  const form = new FormData();
  form.append("file", file);
  const resp = await fetch("/api/v1/ai/upload", {
    method: "POST",
    headers: token ? { Authorization: `Bearer ${token}` } : {},
    body: form,
  });
  if (!resp.ok) {
    let msg = `HTTP ${resp.status}`;
    try {
      const j = (await resp.json()) as { message?: string };
      if (j.message) msg = j.message;
    } catch {
      /* ignore */
    }
    throw new Error(msg);
  }
  const res = (await resp.json()) as { code: number; data: ChatFileRef };
  return res.data;
}

/* 非流式 sendChat 已删除：前端只用 sendChatStream；后端 /ai/chat 端点仍保留供脚本/外部调用。 */

/** 流式生成的收尾诊断（后端 `data: {"diag": ...}` 帧）：实际用了哪个供应商、试了几个。 */
export interface ChatStreamDiag {
  succeeded: string | null;
  model: string | null;
  attempts: { name: string; provider: string; ok: boolean; error?: string }[];
  chars: number;
  duration_ms: number;
  /** 这一轮真正跑起来的技能名（没跑技能则为 null；跑了但崩了也有名字）。 */
  skill: string | null;
  /** 技能原始输出的字数。有它才能区分"回答里有多少是技能实打实产出的"。 */
  skill_chars: number;
  /** 技能中途失败的原因（跑完没报错则为 null）。非空时上面那些字是**残缺**的。 */
  skill_error: string | null;
  /**
   * 本轮命中的导出契约技能 id（引用的是普通技能/可执行技能时为 null/缺省）。
   * 回复生成完成后前端凭它询问是否导出，确认后跳转格式页。
   */
  export_skill_id?: number | null;
  /**
   * 这一轮找到的可用模型候选数。0 = 一条可用配置都没有；null = 没走到模型调用那一步。
   */
  candidate_count: number | null;
  mcp_servers?: string[];
  mcp_calls?: Array<{
    server: string;
    tool: string;
    status: "completed" | "failed";
    duration_ms: number;
  }>;
}

/**
 * SSE 帧处理回调。发起生成与重新挂流共用一套：两边帧格式相同，解析只有一份。
 */
export interface ChatStreamHandlers {
  onMeta?: (m: { session_id: number; model: string | null }) => void;
  onToken: (t: string) => void;
  onError?: (e: string) => void;
  onDiag?: (d: ChatStreamDiag) => void;
  /** 后端确认这一轮被停止（手动停止或进程关停）。已生成的部分照样保留。 */
  onStopped?: (reason: string) => void;
  /** 后端没有在跑的 run：`{"live": false}` 帧。用来把"没在生成"和"在生成"分开。 */
  onIdle?: () => void;
  /** 本地退订（切页面/组件卸载）。**注意：这不再等于停止生成**，后端会继续跑完。 */
  onAbort?: () => void;
  onDone?: () => void;
}

/** 读一条 SSE 响应到底。分帧、派发、收尾都在这，两个入口共用。 */
async function consumeSse(resp: Response, handlers: ChatStreamHandlers): Promise<void> {
  if (!resp.ok || !resp.body) {
    let msg = `HTTP ${resp.status}`;
    try {
      // 409（该会话正在生成中）这类业务错误的正文里有可读文案，别只把状态码丢给用户
      const j = (await resp.json()) as { message?: string };
      if (j.message) msg = j.message;
    } catch {
      /* 非 JSON 正文：保留状态码 */
    }
    handlers.onError?.(msg);
    handlers.onDone?.();
    return;
  }
  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buf = "";
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    // 按 SSE 双换行分帧
    const frames = buf.split("\n\n");
    buf = frames.pop() ?? "";
    for (const frame of frames) {
      const line = frame.trim();
      if (!line.startsWith("data:")) continue; // 心跳是注释帧（": keep-alive"），跳过
      const payload = line.slice(5).trim();
      if (payload === "[DONE]") {
        handlers.onDone?.();
        return;
      }
      try {
        const obj = JSON.parse(payload);
        if ("live" in obj && obj.live === false) handlers.onIdle?.();
        else if ("session_id" in obj) handlers.onMeta?.(obj);
        else if ("stopped" in obj) handlers.onStopped?.(obj.reason ?? "生成已被停止");
        else if ("error" in obj) handlers.onError?.(obj.error);
        else if ("diag" in obj) handlers.onDiag?.(obj.diag);
        else if ("txt" in obj) handlers.onToken(obj.txt);
      } catch {
        /* 忽略无法解析的帧 */
      }
    }
  }
  handlers.onDone?.();
}

function runSse(
  input: string,
  init: RequestInit,
  handlers: ChatStreamHandlers
): AbortController {
  const controller = new AbortController();
  const token =
    typeof window !== "undefined" ? localStorage.getItem("atp_token") : null;
  (async () => {
    try {
      const resp = await fetch(input, {
        ...init,
        signal: controller.signal,
        headers: {
          ...(init.headers ?? {}),
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
        },
      });
      await consumeSse(resp, handlers);
    } catch (e) {
      if ((e as Error).name === "AbortError") {
        handlers.onAbort?.();
        handlers.onDone?.();
        return;
      }
      handlers.onError?.(e instanceof Error ? e.message : "未知错误");
      handlers.onDone?.();
    }
  })();
  return controller;
}

/**
 * 流式对话（SSE）。返回 AbortController。
 * abort 只是退订：生成跑在后端后台 run 里，断连不中断生成（真停调 stopChatGeneration）。
 *
 * 后端 SSE 帧：session_id/model 首帧、txt 增量、error 错误、stopped 被停止、diag 收尾诊断、[DONE] 结束。
 */
export function sendChatStream(
  data: {
    session_id?: number;
    content: string;
    llm_config_id?: number;
    ref_kbs?: number[];
    ref_skills?: string[];
    files?: ChatFileRef[];
    /** 导出契约技能的产物格式（多选）。省略 = 按技能默认清单；空数组 = 不导出。 */
    export_formats?: string[];
    /**
     * 历史上下文模式：auto = 最近 20 条（默认，现状）；none = 仅本次不结合历史；
     * pick = 只结合 context_message_ids 指定的消息（后端自动配对每条回复的用户提问）。
     */
    context_mode?: "auto" | "none" | "pick";
    /** context_mode="pick" 时要结合的历史消息 id（助手回复即可，配对提问后端自动带上） */
    context_message_ids?: number[];
    /** 本轮允许模型调用的 MCP 服务。 */
    mcp_server_ids?: number[];
    /** 本轮要注入的预设提示词 id（null/undefined = 不注入）。 */
    prompt_preset_id?: number | null;
    /** 本轮要启用的领域专家 id（null/undefined = 不启用）。 */
    expert_id?: number | null;
  },
  handlers: ChatStreamHandlers
): AbortController {
  return runSse(
    "/api/v1/ai/chat",
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...data, stream: true }),
    },
    handlers
  );
}

/**
 * 重新挂上某会话正在跑的后台生成：`from=0` 会先重放已产出的全部内容再跟随增量。
 *
 * 没有在跑的 run 时后端立刻回 `{"live": false}` + `[DONE]`，不会把连接吊着。
 */
export function attachChatStream(
  sessionId: number,
  fromIndex: number,
  handlers: ChatStreamHandlers
): AbortController {
  return runSse(
    `/api/v1/ai/sessions/${sessionId}/stream?from=${Math.max(0, fromIndex)}`,
    { method: "GET" },
    handlers
  );
}

/** 真停止：取消后端的后台生成任务（已生成的半截回复会保留下来）。 */
export async function stopChatGeneration(sessionId: number) {
  const res = (await api.post(`/ai/sessions/${sessionId}/stop`, {})) as {
    code: number;
    message: string;
    data: { stopped: boolean; reset?: boolean; run_id?: string };
  };
  await mutate("/ai/sessions");
  return res;
}

export async function deleteChatSession(id: number) {
  await api.delete(`/ai/sessions/${id}`);
  await mutate("/ai/sessions");
}



/** 预设提示词：选中后发送时注入本轮 system prompt。 */
export interface PromptPreset {
  id: number;
  name: string;
  content: string;
  is_default: boolean;
  created_by: number | null;
  created_at: string;
  updated_at: string;
}

export function usePromptPresets() {
  const res = useApi<PromptPreset[]>("/ai/prompt-presets");
  const list = res.data ?? [];

  async function create(input: { name: string; content: string; is_default: boolean }) {
    await api.post("/ai/prompt-presets", input);
    await mutate("/ai/prompt-presets");
  }
  async function update(id: number, input: { name: string; content: string; is_default: boolean }) {
    await api.put(`/ai/prompt-presets/${id}`, input);
    await mutate("/ai/prompt-presets");
  }
  async function remove(id: number) {
    await api.delete(`/ai/prompt-presets/${id}`);
    await mutate("/ai/prompt-presets");
  }

  return { presets: list, loading: res.isLoading, create, update, remove, mutate: res.mutate };
}


/** 领域专家：system prompt + 技能 + 知识库 + 模型偏好的组合，发送时整体生效。 */
export interface AIExpert {
  id: number;
  name: string;
  description: string | null;
  system_prompt: string;
  skill_names: string[];
  kb_ids: number[];
  llm_config_id: number | null;
  is_default: boolean;
  created_by: number | null;
  created_at: string;
  updated_at: string;
}

export interface ExpertInput {
  name: string;
  description: string | null;
  system_prompt: string;
  skill_names: string[];
  kb_ids: number[];
  llm_config_id: number | null;
  is_default: boolean;
}

/** 领域专家 CRUD hook（照 usePromptPresets 模式）。 */
export function useExperts() {
  const res = useApi<AIExpert[]>("/ai/experts");
  const list = res.data ?? [];

  async function create(input: ExpertInput) {
    await api.post("/ai/experts", input);
    await mutate("/ai/experts");
  }
  async function update(id: number, input: ExpertInput) {
    await api.put(`/ai/experts/${id}`, input);
    await mutate("/ai/experts");
  }
  async function remove(id: number) {
    await api.delete(`/ai/experts/${id}`);
    await mutate("/ai/experts");
  }

  return { experts: list, loading: res.isLoading, create, update, remove, mutate: res.mutate };
}

/** 任务式对话：后台「计划-逐步执行」任务的读侧形状（与后端 _task_view 对齐）。 */
export interface ChatTaskStep {
  index: number;
  title: string;
  status: "pending" | "running" | "done" | "failed";
  output?: string | null;
}

export interface ChatTask {
  id: number;
  session_id: number | null;
  expert_id: number | null;
  goal: string;
  steps: ChatTaskStep[];
  status: "planning" | "running" | "completed" | "failed" | "aborted";
  current_step: number | null;
  result: string | null;
  error: string | null;
  project_id?: number | null;
  flow_id?: number | null;
  created_by?: number | null;
  created_at: string;
  updated_at: string;
}

/** 创建任务式对话任务：后台自动生成计划并逐步执行，进度轮询 `/ai/tasks/{id}`。 */
export async function createChatTask(input: {
  goal: string;
  expert_id?: number;
  llm_config_id?: number;
  session_id?: number;
  project_id?: number;
}) {
  const res = (await api.post("/ai/tasks", input)) as {
    code: number;
    message: string;
    data: ChatTask;
  };
  return res.data;
}

/** ===== 协同项目空间（项目 + 流程模板） ===== */

export interface AIProject {
  id: number;
  name: string;
  description: string | null;
  status: "active" | "archived";
  task_count: number;
  task_done: number;
  task_running: number;
  task_failed: number;
  created_by: number | null;
  created_at: string;
  updated_at: string;
}

/** 单个项目下的任务列表（后端直接返回 _task_view 数组，跑动中 5s 轮询）。 */
export function useProjectTasks(projectId: number | null) {
  const res = useApi<ChatTask[]>(projectId == null ? null : `/ai/projects/${projectId}/tasks`, {
    refreshInterval: 5000,
  });
  return { tasks: res.data ?? [], loading: res.isLoading };
}

/** 流程模板步骤：与任务计划步骤同形，另带步骤级专家与并行组。 */
export interface FlowStep extends ChatTaskStep {
  expert_id?: number | null;
  parallel_group?: number | null;
}

export interface AIFlow {
  id: number;
  name: string;
  description: string | null;
  steps: FlowStep[];
  created_by: number | null;
  created_at: string;
  updated_at: string;
}

/** 协同项目 CRUD hook（命名加 AI 前缀避免与项目管理 useProjects 冲突）。 */
export function useAIProjects() {
  const res = useApi<AIProject[]>("/ai/projects");
  const list = res.data ?? [];

  async function create(input: { name: string; description?: string | null }) {
    const r = (await api.post("/ai/projects", input)) as { code: number; data: AIProject };
    await mutate("/ai/projects");
    return r.data;
  }
  async function update(id: number, input: { name?: string; description?: string | null }) {
    await api.put(`/ai/projects/${id}`, input);
    await mutate("/ai/projects");
  }
  async function archive(id: number) {
    await api.post(`/ai/projects/${id}/archive`, {});
    await mutate("/ai/projects");
  }
  async function remove(id: number) {
    await api.delete(`/ai/projects/${id}`);
    await mutate("/ai/projects");
  }

  return { projects: list, loading: res.isLoading, create, update, archive, remove };
}

/** 流程模板 CRUD + 从任务沉淀 + 从模板发起。 */
export function useFlows() {
  const res = useApi<AIFlow[]>("/ai/flows");
  const list = res.data ?? [];

  async function create(input: { name: string; description?: string | null; steps: FlowStep[] }) {
    await api.post("/ai/flows", input);
    await mutate("/ai/flows");
  }
  async function update(
    id: number,
    input: { name?: string; description?: string | null; steps?: FlowStep[] }
  ) {
    await api.put(`/ai/flows/${id}`, input);
    await mutate("/ai/flows");
  }
  async function remove(id: number) {
    await api.delete(`/ai/flows/${id}`);
    await mutate("/ai/flows");
  }
  async function saveFromTask(taskId: number, input: { name: string; description?: string | null }) {
    const r = (await api.post(`/ai/flows/from-task/${taskId}`, input)) as {
      code: number;
      data: AIFlow;
    };
    await mutate("/ai/flows");
    return r.data;
  }
  async function runFlow(
    flowId: number,
    input: { goal: string; llm_config_id?: number; session_id?: number; project_id?: number }
  ) {
    const r = (await api.post(`/ai/flows/${flowId}/run`, input)) as {
      code: number;
      data: ChatTask;
    };
    await mutate(`/ai/tasks/${r.data.id}`);
    return r.data;
  }

  return { flows: list, loading: res.isLoading, create, update, remove, saveFromTask, runFlow };
}
/** 跨会话记忆：后端 /ai/memories 返回结构。 */
export interface UserMemory {
  id: number;
  content: string;
  is_manual: boolean;
  created_at: string;
  updated_at: string;
}

export interface MemoriesPayload {
  items: UserMemory[];
  enabled: boolean;
}

/** 跨会话记忆 CRUD + 开关（照 usePromptPresets 模式）。 */
export function useMemories() {
  const res = useApi<MemoriesPayload>("/ai/memories");
  const payload = res.data ?? { items: [], enabled: true };

  async function create(content: string) {
    await api.post("/ai/memories", { content });
    await mutate("/ai/memories");
  }
  async function update(id: number, content: string) {
    await api.put(`/ai/memories/${id}`, { content });
    await mutate("/ai/memories");
  }
  async function remove(id: number) {
    await api.delete(`/ai/memories/${id}`);
    await mutate("/ai/memories");
  }
  async function toggle(enabled: boolean) {
    await api.put("/ai/memories/toggle", { enabled });
    await mutate("/ai/memories");
  }

  return { items: payload.items, enabled: payload.enabled, loading: res.isLoading, create, update, remove, toggle, mutate: res.mutate };
}


export interface ChatExportArtifact {
  id: number;
  filename: string;
  size_bytes: number;
  content_type: string | null;
}

export interface ChatExportResult {
  code: number;
  message: string;
  data: {
    files: string[];
    artifacts: ChatExportArtifact[];
    errors: string[];
    message_id: number;
    content_organization?: {
      requested: boolean;
      applied: boolean;
      model: string | null;
      usage: { prompt_tokens: number | null; completion_tokens: number | null } | null;
    };
  };
}

/** 普通对话的回复导出（不依赖技能）：POST /ai/chat/sessions/{id}/export。 */
export async function exportChatReply(
  sessionId: number,
  formats: string[],
  messageId?: number | null,
  organizeContent = false,
): Promise<ChatExportResult> {
  const res = (await api.post(`/ai/chat/sessions/${sessionId}/export`, {
    formats,
    ...(messageId != null ? { message_id: messageId } : {}),
    organize_content: organizeContent,
  })) as ChatExportResult;
  await Promise.all([
    mutate("/skills/artifacts"),
    mutate(`/skills/artifacts?session_id=${sessionId}`),
  ]);
  return res;
}
