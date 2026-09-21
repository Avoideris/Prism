// 从 lib/hooks.ts 拆分（2026-09-06）：AI 对话（含 SSE 流式机制）。
import { mutate } from "swr";
import api from "../api";
import { useApi } from "../swr";

// ==================== AI ====================
export interface LLMConfigItem {
  id: number;
  name: string;
  provider: string;
  model: string;
  base_url: string | null;
  user_agent: string | null;
  enabled: boolean;
  is_default: boolean;
  /** 故障转移优先级：数字小的先试。列表已按此升序返回。 */
  priority: number;
  has_key: boolean;
  /** 来源：null/"manual" 为页面手工新增，"cc-switch" 为从 cc-switch 导入。 */
  source?: string | null;
  /** 单轮生成上限。null/未返回 = 未配置（Anthropic 仍发 2048，OpenAI 兼容不传）。 */
  max_tokens?: number | null;
}

export function useLLMConfigs() {
  return useApi<LLMConfigItem[]>("/ai/llm-configs");
}

/** 供应商预设：后端 LLM_PROVIDER_PRESETS 的投影，新增供应商前端无需改代码。 */
export interface LLMProviderPreset {
  value: string;
  label: string;
  protocol: string;
  base_url: string;
  model_example: string;
  requires_key: boolean;
  // §3.1 反查供应商用：后端预设里的认证字段/api 格式标识
  auth_header?: string;
  api_format?: string;
}

export function useLLMProviders() {
  return useApi<LLMProviderPreset[]>("/ai/llm-providers");
}

/** 按用户输入（base_url/api_key/认证字段/api 格式）反查供应商预设。§3.1 新能力。
 *  匹配不到后端返回 OpenAI 兼容通用形态兜底。返回的 matched 含 matched_by 命中依据。
 */
export async function matchLLMProvider(input: {
  base_url?: string;
  api_key?: string;
  auth_header?: string;
  api_format?: string;
}): Promise<LLMProviderPreset & { matched_by?: string }> {
  const res = (await api.post("/ai/llm-providers/match", input)) as {
    code: number;
    data: LLMProviderPreset & { matched_by?: string };
  };
  return res.data;
}

export async function createLLMConfig(data: {
  name: string;
  provider: string;
  model: string;
  api_key?: string;
  base_url: string;
  user_agent?: string;
  enabled?: boolean;
  is_default?: boolean;
  priority?: number;
  max_tokens?: number | null;
}) {
  await api.post("/ai/llm-configs", data);
  await mutate("/ai/llm-configs");
}

/** §3.4 更新大模型配置。api_key 传空后端保留原值；is_default 互斥（后端清其它默认）。 */
export async function updateLLMConfig(
  id: number,
  data: {
    name: string;
    provider: string;
    model: string;
    api_key?: string;
    base_url: string;
    user_agent?: string;
    enabled?: boolean;
    is_default?: boolean;
    priority?: number;
    max_tokens?: number | null;
  }
) {
  await api.put(`/ai/llm-configs/${id}`, data);
  await mutate("/ai/llm-configs");
}

/** 一次写完整个故障转移顺序（后端按 10 步长重排 priority）。
 *  整单提交而非逐条 PUT：中途失败不会留下两个配置同优先级的半成品状态。 */
export async function reorderLLMConfigs(ids: number[]) {
  await api.post("/ai/llm-configs/reorder", { ids });
  await mutate("/ai/llm-configs");
}

/** 一键切换默认模型（大模型配置页「设为默认」，无需带全量字段）。 */
export async function setDefaultLLMConfig(id: number) {
  const res = (await api.post(`/ai/llm-configs/${id}/set-default`, {})) as {
    code: number;
    message: string;
    data: LLMConfigItem;
  };
  await mutate("/ai/llm-configs");
  return res;
}

export interface LLMRemoteProbeInput {
  config_id?: number;
  provider: string;
  base_url: string;
  api_key?: string;
  user_agent?: string;
}

export async function discoverLLMModels(data: LLMRemoteProbeInput): Promise<{
  models: string[];
  endpoint: string;
  /** 非空 = 按当前「认证字段」发的头被拒、换另一种才通，文案里写明该改成哪种。 */
  auth_hint?: string;
}> {
  const res = (await api.post("/ai/llm-configs/discover-models", data)) as {
    code: number;
    data: { models: string[]; endpoint: string; auth_hint?: string };
  };
  return res.data;
}

export async function deleteLLMConfig(id: number) {
  await api.delete(`/ai/llm-configs/${id}`);
  await mutate("/ai/llm-configs");
}

// ---------- cc-switch 导入（§3.1）----------
/** 一条待导入的 cc-switch 供应商。key_masked 是**唯一**的 Key 呈现方式，后端不回明文。 */
export interface CCSwitchItem {
  ref: string;
  app_type: string;
  name: string;
  provider: string;
  model: string;
  base_url: string;
  key_masked: string;
  user_agent: string | null;
  priority: number;
  in_failover_queue: boolean;
  /** new 可导入 / exists 库里已有 / needs_review 缺字段或协议不支持 */
  status: "new" | "exists" | "needs_review";
  existing_id: number | null;
  reason: string;
}

/** cc-switch 自带的本地反代（它自己记账、自己做故障转移），可作为 Prism 的调用底座。 */
export interface CCSwitchProxy {
  available: boolean;
  base_url?: string;
  /** 主开关；与 app_enabled 是两个开关，两个都开才真的在监听。 */
  enabled?: boolean;
  app_enabled?: boolean;
  auto_failover?: boolean;
  running?: boolean;
  reason: string;
}

export interface CCSwitchPreview {
  dry_run: boolean;
  source: string;
  app_types?: string[];
  items: CCSwitchItem[];
  counts: {
    total: number;
    new: number;
    exists: number;
    needs_review: number;
    imported: number;
    updated: number;
  };
  proxy: CCSwitchProxy;
  /** 被 app_types 收窄掉的条目计数（codex/gemini 等）。不显示出来就等于静默丢数据。 */
  skipped_app_types?: Record<string, number>;
  created_ids?: number[];
  proxy_config?: (LLMConfigItem & { proxy_running: boolean; hint: string }) | null;
}

/** 预览/执行 cc-switch 导入。
 *
 *  两段式且默认 dry_run：落库会把 cc-switch 里的 API Key **明文复制**进 Prism 库，
 *  是一次不可逆的凭据扩散，必须先让用户看清导的是哪几条再确认。
 */
export async function importCCSwitch(input: {
  source?: "db" | "json";
  path?: string;
  content?: string;
  app_types?: string[];
  dry_run?: boolean;
  selected?: string[];
  include_proxy?: boolean;
  on_conflict?: "skip" | "update";
}): Promise<{ message: string; data: CCSwitchPreview }> {
  const res = (await api.post("/ai/llm-configs/import/cc-switch", input)) as {
    code: number;
    message: string;
    data: CCSwitchPreview;
  };
  if (input.dry_run === false) await mutate("/ai/llm-configs");
  return { message: res.message, data: res.data };
}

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
   * 后端此刻真有一条在跑的生成任务（`app/services/chat_runs.py` 的注册表）。
   * 与 `generation_status === "processing"` 不同：状态位可能是上个进程留下的孤儿，
   * 只有 `live` 为真时重新挂流才拿得到内容。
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
  /**
   * 这条回复实际由哪个模型产出。**null 表示一个配置都没连上**，正文是本地降级文案——
   * 此时绝不能拿"试过的那个模型名"来填（后端 `_reply_stats` 同一条铁律）。
   */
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

/* 非流式 `sendChat`（POST /ai/chat）已于第十五轮删除：AI 对话页只用 sendChatStream，
   这份客户端零调用挂了多轮。后端 /ai/chat 端点保留（脚本/外部调用仍可用），
   前端要再用就照端点重写，别把死代码当"能力已就绪"的证据。 */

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
   * 这一轮找到的可用模型候选数。
   * `0` = 真的一条可用配置都没有（没启用，或启用了但没填 Key）；
   * `null` = 压根没走到模型调用那一步。两者不能混着说成"没有已启用的配置"。
   */
  candidate_count: number | null;
}

/**
 * SSE 帧处理回调。发起生成（POST /ai/chat）与重新挂流（GET .../stream）走同一套：
 * 两边帧格式逐字节相同（后端两条路径都是同一个 run 的订阅者），解析只能有一份。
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
 *
 * **abort 只是退订**：第二十轮起生成跑在后端的后台 run 里，断开连接不再中断生成
 * （要真停请调 `stopChatGeneration`）。切回页面用 `attachChatStream` 把已产出的内容补齐。
 *
 * 后端 SSE 帧格式：
 *   data: {"session_id":..,"model":..}      首帧元信息
 *   data: {"txt":"..."}                     增量 token
 *   data: {"error":"..."}                   错误
 *   data: {"stopped":true,"reason":".."}    被停止
 *   data: {"diag":{...}}                    收尾诊断（供应商尝试记录）
 *   data: [DONE]                            结束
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

