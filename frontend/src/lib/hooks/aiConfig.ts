// AI 模型配置、MCP 服务与 cc-switch 导入。
import { mutate } from "swr";
import api from "../api";
import { useApi } from "../swr";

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
  /** 计价单价（每 1M token 金额，货币无关）。null = 没配价，用量统计费用算 0。 */
  price_input?: number | null;
  price_output?: number | null;
  /** 创建人 id；null = 系统配置（created_by IS NULL）。 */
  created_by?: number | null;
  /** 创建人用户名；系统配置为 null。列表"创建人"列直接渲染，免去前端逐个查用户。 */
  created_by_name?: string | null;
  /** 后端算好的"可编辑"判据（归属 + llm:manage）。false 时禁用编辑/删除按钮。 */
  editable?: boolean;
}

export function useLLMConfigs() {
  return useApi<LLMConfigItem[]>("/ai/llm-configs");
}

/** 按模型名从 LiteLLM 价格表自动查单价（每 100 万 token 美元）。找不到时 found=false。 */
export async function resolveModelPrice(model: string): Promise<{
  found: boolean;
  matched: string | null;
  price_input: number | null;
  price_output: number | null;
  message: string;
}> {
  const res = (await api.get(`/ai/llm-configs/resolve-price?model=${encodeURIComponent(model)}`)) as {
    code: number;
    message: string;
    data: { found: boolean; matched: string | null; price_input: number | null; price_output: number | null };
  };
  return { ...res.data, message: res.message };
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

/** 按用户输入反查供应商预设；匹配不到返回 OpenAI 兼容通用形态兜底。返回的 matched 含命中依据。 */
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
  price_input?: number | null;
  price_output?: number | null;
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
    price_input?: number | null;
    price_output?: number | null;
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

/** 一键自动检测供应商：多端点×多鉴权头轮试，探通后反推供应商并带回模型列表。 */
export async function autoDetectProvider(data: LLMRemoteProbeInput): Promise<{
  provider: string;
  provider_label: string;
  matched_by: string;
  auth_style: string;
  endpoint: string;
  models: string[];
}> {
  const res = (await api.post("/ai/llm-configs/auto-detect", data)) as {
    code: number;
    data: {
      provider: string;
      provider_label: string;
      matched_by: string;
      auth_style: string;
      endpoint: string;
      models: string[];
    };
  };
  return res.data;
}

export async function deleteLLMConfig(id: number) {
  await api.delete(`/ai/llm-configs/${id}`);
  await mutate("/ai/llm-configs");
}

// ---------- MCP ----------
export interface McpServerItem {
  id: number;
  name: string;
  transport: "streamable_http";
  url: string;
  enabled: boolean;
  allow_private: boolean;
  verify_tls: boolean;
  timeout_seconds: number;
  allowed_tools: string[];
  header_names: string[];
  has_headers: boolean;
  last_tools: Array<{ name: string; description?: string; inputSchema?: object }>;
  tool_count: number;
  last_error: string | null;
  last_checked_at: string | null;
}

export interface McpAvailableItem {
  id: number;
  name: string;
  transport: "streamable_http";
  tool_count: number;
  last_error: string | null;
  last_checked_at: string | null;
}

export interface McpServerInput {
  name: string;
  transport?: "streamable_http";
  url: string;
  headers?: Record<string, string>;
  enabled?: boolean;
  allow_private?: boolean;
  verify_tls?: boolean;
  timeout_seconds?: number;
  allowed_tools?: string[];
  keep_headers?: boolean;
}

export function useMcpServers() {
  return useApi<McpServerItem[]>("/ai/mcp/servers");
}

export function useAvailableMcpServers() {
  return useApi<McpAvailableItem[]>("/ai/mcp/available");
}

export async function createMcpServer(data: McpServerInput) {
  const response = (await api.post("/ai/mcp/servers", data)) as { data: McpServerItem };
  await Promise.all([mutate("/ai/mcp/servers"), mutate("/ai/mcp/available")]);
  return response.data;
}

export async function updateMcpServer(id: number, data: McpServerInput) {
  const response = (await api.put(`/ai/mcp/servers/${id}`, data)) as { data: McpServerItem };
  await Promise.all([mutate("/ai/mcp/servers"), mutate("/ai/mcp/available")]);
  return response.data;
}

export async function deleteMcpServer(id: number) {
  await api.delete(`/ai/mcp/servers/${id}`);
  await Promise.all([mutate("/ai/mcp/servers"), mutate("/ai/mcp/available")]);
}

export async function probeMcpServer(id: number) {
  const response = (await api.post(`/ai/mcp/servers/${id}/probe`, {})) as {
    message: string;
    data: McpServerItem;
  };
  await Promise.all([mutate("/ai/mcp/servers"), mutate("/ai/mcp/available")]);
  return response;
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

