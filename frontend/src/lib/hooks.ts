"use client";

import { mutate } from "swr";
export { mutate };
import api from "./api";
import { useApi } from "./swr";

// ==================== 类型 ====================
export interface Project {
  id: number;
  name: string;
  description: string | null;
  owner_id: number | null;
  created_at?: string;
  env_count: number;
  case_count: number;
}

export interface Environment {
  id: number;
  project_id: number;
  name: string;
  base_url: string;
  headers: string | null;
}

export interface ApiItem {
  id: number;
  project_id: number;
  module_id: number | null;
  name: string;
  method: string;
  path: string;
  headers: string | null;
  params: string | null;
  body: string | null;
  assertions: string | null;
  /** 接口级前置：纯脚本 setup，每次本接口被步骤引用时执行。无引用用例项——
      资产反向依赖编排会成环，「先跑另一个用例」属用例级前置（§3.11）。 */
  pre_language: string;
  pre_script: string | null;
  pre_dependencies: string | null;
}

/** 用例（后端 CaseOut 全字段）。列表页只读前几个字段，详情页读全部。 */
export interface TestCaseItem {
  id: number;
  project_id: number;
  name: string;
  case_type: string;
  method: string | null;
  url: string | null;
  api_id: number | null;
  request: string | null;
  assertions: string | null;
  extractors: string | null;
  ui_steps: string | null;
  script_source: string | null;
  api_steps: string | null;
  pre_language: string;
  pre_script: string | null;
  pre_ref_case_id: number | null;
  pre_dependencies: string | null;
  post_language: string;
  post_script: string | null;
  post_dependencies: string | null;
  post_db_conn_id: number | null;
  /** SQL 用例绑定的数据库连接；后端 TestCaseOut 一直返回它，此处漏声明导致
      parseCase(data) 类型不匹配（CaseApiPayload 要求该字段）。 */
  db_conn_id: number | null;
  created_at?: string;
}

export interface DashboardStats {
  project_total: number;
  case_total: number;
  exec_total: number;
  pass_rate: number;
}

// ==================== 项目 ====================
export function useProjects() {
  return useApi<Project[]>("/projects");
}

export async function createProject(data: { name: string; description?: string }) {
  await api.post("/projects", data);
  await mutate("/projects");
}

export async function updateProject(id: number, data: { name?: string; description?: string }) {
  await api.put(`/projects/${id}`, data);
  await mutate("/projects");
}

export async function deleteProject(id: number) {
  await api.delete(`/projects/${id}`);
  await mutate("/projects");
}

// ==================== 环境 ====================
export function useEnvironments(projectId: number | null) {
  return useApi<Environment[]>(projectId ? `/projects/${projectId}/environments` : null);
}

export async function createEnvironment(
  projectId: number,
  data: { name: string; base_url: string; headers?: string }
) {
  await api.post(`/projects/${projectId}/environments`, data);
  await mutate(`/projects/${projectId}/environments`);
}

export async function updateEnvironment(
  projectId: number,
  envId: number,
  data: { name?: string; base_url?: string; headers?: string | null }
) {
  await api.put(`/projects/environments/${envId}`, data);
  await mutate(`/projects/${projectId}/environments`);
}

export async function deleteEnvironment(projectId: number, envId: number) {
  await api.delete(`/projects/environments/${envId}`);
  await mutate(`/projects/${projectId}/environments`);
}

// ==================== 接口 ====================
/**
 * 接口列表。moduleId 传 0 查「未分组」（后端约定 module_id=0 → module_id is null），
 * 传 null/undefined 查全部。
 */
export function useApis(
  projectId: number | null,
  keyword?: string,
  moduleId?: number | null
) {
  const params = new URLSearchParams();
  if (projectId) params.set("project_id", String(projectId));
  if (keyword) params.set("keyword", keyword);
  if (moduleId !== null && moduleId !== undefined) {
    params.set("module_id", String(moduleId));
  }
  const qs = params.toString();
  return useApi<ApiItem[]>(`/design/apis${qs ? `?${qs}` : ""}`);
}

export async function createApi(data: {
  project_id: number;
  name: string;
  method: string;
  path: string;
  module_id?: number | null;
  headers?: string | null;
  params?: string | null;
  body?: string | null;
  assertions?: string | null;
  pre_language?: string;
  pre_script?: string | null;
  pre_dependencies?: string | null;
}) {
  await api.post("/design/apis", data);
  await mutate((k) => typeof k === "string" && k.startsWith("/design/apis"));
}

export async function updateApi(
  id: number,
  data: {
    name?: string;
    method?: string;
    path?: string;
    module_id?: number | null;
    headers?: string | null;
    params?: string | null;
  body?: string | null;
  assertions?: string | null;
    pre_language?: string;
    pre_script?: string | null;
    pre_dependencies?: string | null;
  }
) {
  await api.put(`/design/apis/${id}`, data);
  await mutate((k) => typeof k === "string" && k.startsWith("/design/apis"));
}

export async function deleteApiItem(id: number) {
  await api.delete(`/design/apis/${id}`);
  await mutate((k) => typeof k === "string" && k.startsWith("/design/apis"));
}

/** 单接口调试响应（后端 /design/apis/debug）。 */
export interface ApiDebugResult {
  ok: boolean;
  status: number | null;
  headers: Record<string, string>;
  body: unknown;
  elapsed_ms: number;
  error?: string;
}

/** 单接口调试：发一次真实请求，不落库、不做断言。选 env_id 时用其 base_url 拼前缀。 */
export async function debugApi(data: {
  method: string;
  path: string;
  headers?: string | null;
  params?: string | null;
  body?: string | null;
  env_id?: number | null;
}): Promise<ApiDebugResult> {
  return api.post("/design/apis/debug", data);
}

// ==================== 用例 ====================
export function useCases(projectId: number | null, keyword?: string) {
  const params = new URLSearchParams();
  if (projectId) params.set("project_id", String(projectId));
  if (keyword) params.set("keyword", keyword);
  const qs = params.toString();
  return useApi<TestCaseItem[]>(`/design/cases${qs ? `?${qs}` : ""}`);
}

export async function createCase(data: {
  project_id: number;
  name: string;
  case_type?: string;
}): Promise<TestCaseItem> {
  return api.post("/design/cases", data);
}

/** 单条用例详情（详情页用）。 */
export function useCase(id: number | null) {
  return useApi<TestCaseItem>(id ? `/design/cases/${id}` : null);
}

/** 更新用例。同时失效详情与列表两处缓存。 */
export async function updateCase(id: number, data: Record<string, unknown>) {
  await api.put(`/design/cases/${id}`, data);
  await mutate(`/design/cases/${id}`);
  await mutate((k) => typeof k === "string" && k.startsWith("/design/cases?"));
}

// 接口模块树 + 导入
export interface ApiModuleItem {
  id: number;
  project_id: number;
  parent_id: number | null;
  name: string;
  source: string;
}

export function useApiModules(projectId: number | null) {
  return useApi<ApiModuleItem[]>(
    projectId ? `/design/modules?project_id=${projectId}` : null
  );
}

export async function importApis(projectId: number, content: string, source = "auto") {
  const res = (await api.post("/design/apis/import", {
    project_id: projectId,
    source,
    content,
  })) as { code: number; message: string; data: { imported: number; apis?: unknown[] } };
  await mutate((k) => typeof k === "string" && k.startsWith("/design/apis"));
  await mutate((k) => typeof k === "string" && k.startsWith("/design/modules"));
  return res;
}

export async function createApiModule(projectId: number, name: string, parentId?: number) {
  await api.post("/design/modules", { project_id: projectId, parent_id: parentId, name });
  await mutate((k) => typeof k === "string" && k.startsWith("/design/modules"));
}

export async function updateApiModule(id: number, name: string) {
  await api.put(`/design/modules/${id}`, { name });
  await mutate((k) => typeof k === "string" && k.startsWith("/design/modules"));
}

export async function deleteApiModule(id: number) {
  await api.delete(`/design/modules/${id}`);
  await mutate((k) => typeof k === "string" && k.startsWith("/design/modules"));
  // 模块删除后其下接口 module_id 置空，接口列表需同步刷新
  await mutate((k) => typeof k === "string" && k.startsWith("/design/apis"));
}

// 前置脚本模板 TestScript
export interface TestScriptItem {
  id: number;
  project_id: number;
  name: string;
  language: string;
  content: string;
  dependencies: string | null;
  created_at: string | null;
}

export function useTestScripts(projectId: number | null) {
  return useApi<TestScriptItem[]>(
    projectId ? `/design/scripts?project_id=${projectId}` : null
  );
}

export async function createTestScript(data: {
  project_id: number;
  name: string;
  language?: string;
  content?: string;
  dependencies?: string;
}) {
  await api.post("/design/scripts", data);
  await mutate((k) => typeof k === "string" && k.startsWith("/design/scripts"));
}

export async function updateTestScript(id: number, data: Record<string, unknown>) {
  await api.put(`/design/scripts/${id}`, data);
  await mutate((k) => typeof k === "string" && k.startsWith("/design/scripts"));
}

export async function deleteTestScript(id: number) {
  await api.delete(`/design/scripts/${id}`);
  await mutate((k) => typeof k === "string" && k.startsWith("/design/scripts"));
}

// ==================== 仪表盘 ====================
export function useDashboardStats() {
  return useApi<DashboardStats>("/dashboard/stats");
}

/** 执行趋势点：date / 执行量 / 通过率（与后端 /dashboard/trend 返回对齐）。 */
export interface DashboardTrendPoint {
  date: string;
  执行量: number;
  通过率: number;
}

export function useDashboardTrend(days = 7) {
  return useApi<DashboardTrendPoint[]>(`/dashboard/trend?days=${days}`);
}

export function useRecentExecutions() {
  return useApi<
    Array<{
      id: number;
      name: string;
      target_type: string;
      status: string;
      total: number;
      passed: number;
      failed: number;
      duration_ms: number;
      triggered_by: string;
    }>
  >("/dashboard/recent-executions");
}

// ==================== 变量 ====================
export interface Variable {
  id: number;
  project_id: number;
  name: string;
  value: string | null;
  scope: string;
  description: string | null;
}

export function useVariables(projectId: number | null) {
  return useApi<Variable[]>(projectId ? `/config/variables?project_id=${projectId}` : null);
}

export async function createVariable(data: {
  project_id: number;
  name: string;
  value?: string;
  scope?: string;
  description?: string;
}) {
  await api.post("/config/variables", data);
  await mutate(`/config/variables?project_id=${data.project_id}`);
}

export async function updateVariable(
  projectId: number,
  id: number,
  data: { name?: string; value?: string | null; scope?: string; description?: string | null }
) {
  await api.put(`/config/variables/${id}`, data);
  await mutate(`/config/variables?project_id=${projectId}`);
}

export async function deleteVariable(projectId: number, id: number) {
  await api.delete(`/config/variables/${id}`);
  await mutate(`/config/variables?project_id=${projectId}`);
}

// ==================== 数据库连接 ====================
export interface DBConnection {
  id: number;
  project_id: number;
  name: string;
  dialect: string;
  host: string;
  port: number;
  username: string | null;
  database: string | null;
}

export function useDBConnections(projectId: number | null) {
  return useApi<DBConnection[]>(
    projectId ? `/config/db-connections?project_id=${projectId}` : null
  );
}

export interface DBDialect {
  value: string;
  label: string;
  description: string;
}

export function useDBDialects() {
  // fetcher（lib/swr.ts）已对 { code, data } 包装体统一解包，
  // 这里 data 直接就是 DBDialect[]，不再二次取 .data（否则恒为空走本地回退）。
  const { data, ...rest } = useApi<DBDialect[]>("/config/db-dialects");
  return { dialects: data ?? [], ...rest };
}

export async function createDBConnection(data: {
  project_id: number;
  name: string;
  dialect: string;
  host: string;
  port: number;
  username?: string;
  password?: string;
  database?: string;
}) {
  await api.post("/config/db-connections", data);
  await mutate(`/config/db-connections?project_id=${data.project_id}`);
}

export async function updateDBConnection(
  projectId: number,
  id: number,
  data: {
    name?: string;
    dialect?: string;
    host?: string;
    port?: number;
    username?: string;
    password?: string;
    database?: string;
  }
) {
  await api.put(`/config/db-connections/${id}`, data);
  await mutate(`/config/db-connections?project_id=${projectId}`);
}

export async function deleteDBConnection(projectId: number, id: number) {
  await api.delete(`/config/db-connections/${id}`);
  await mutate(`/config/db-connections?project_id=${projectId}`);
}

export async function testDBConnection(id: number) {
  return (await api.post(`/config/db-connections/${id}/test`, {})) as {
    code: number;
    message: string;
    data: {
      reachable: boolean;
      driver_installed?: boolean;
      driver?: string | null;
      stage?: string | null;
    };
  };
}

export interface BrowserRecordingInfo {
  id: string;
  status: "recording" | "stopped";
  duration_seconds: number;
  script_ready: boolean;
  /** 进程已退出时的退出码；仍在录制时为 null */
  exit_code?: number | null;
  /** 进程自己死了又没留下脚本时的日志尾巴，用来告诉用户浏览器为什么关了 */
  error?: string;
}

/** 后端统一信封里 code != 200 不会被 axios 拦截器 reject，必须自己查，否则会拿到 undefined。 */
function unwrap<T>(res: { code: number; message: string; data: T }): T {
  if (res.code !== 200) throw new Error(res.message || "请求失败");
  return res.data;
}

export async function startBrowserRecording(data: {
  project_id: number;
  name: string;
  url: string;
}): Promise<BrowserRecordingInfo> {
  const res = (await api.post("/design/recordings/start", data)) as {
    code: number;
    message: string;
    data: BrowserRecordingInfo;
  };
  return unwrap(res);
}

/** 拉一次录制会话状态：录制进程可能在用户操作期间自己退出（浏览器自动关闭）。 */
export async function fetchBrowserRecording(id: string): Promise<BrowserRecordingInfo> {
  const res = (await api.get(`/design/recordings/${id}`)) as {
    code: number;
    message: string;
    data: BrowserRecordingInfo;
  };
  return unwrap(res);
}

export async function stopBrowserRecording(id: string): Promise<{
  case_id: number;
  script_id: number;
  script: string;
}> {
  const res = (await api.post(`/design/recordings/${id}/stop`, {})) as {
    code: number;
    message: string;
    data: { case_id: number; script_id: number; script: string };
  };
  const data = unwrap(res);
  await mutate((key) => typeof key === "string" && key.startsWith("/design/cases"));
  return data;
}

// ==================== 用户 ====================
export interface RoleBrief {
  id: number;
  name: string;
  code: string;
  permissions: string | null;
}

export interface SysUser {
  id: number;
  username: string;
  email: string;
  nickname: string | null;
  is_active: boolean;
  is_superuser: boolean;
  roles: RoleBrief[];
}

export function useUsers(keyword?: string) {
  return useApi<SysUser[]>(`/system/users${keyword ? `?keyword=${encodeURIComponent(keyword)}` : ""}`);
}

export async function createUser(data: {
  username: string;
  email: string;
  password: string;
  nickname?: string;
}): Promise<SysUser> {
  const res = (await api.post("/system/users", data)) as SysUser;
  await mutate((k) => typeof k === "string" && k.startsWith("/system/users"));
  return res;
}

export async function updateUser(id: number, data: Record<string, unknown>) {
  await api.put(`/system/users/${id}`, data);
  await mutate((k) => typeof k === "string" && k.startsWith("/system/users"));
}

export async function deleteUser(id: number) {
  await api.delete(`/system/users/${id}`);
  await mutate((k) => typeof k === "string" && k.startsWith("/system/users"));
}

/** 覆盖式设置用户角色（RBAC 闭环：后端 PUT /system/users/{id}/roles 已就绪）。 */
export async function setUserRoles(userId: number, roleIds: number[]) {
  await api.put(`/system/users/${userId}/roles`, { role_ids: roleIds });
  await mutate((k) => typeof k === "string" && k.startsWith("/system/users"));
}

// ==================== 角色 ====================
export interface SysRole {
  id: number;
  name: string;
  code: string;
  description: string | null;
  permissions: string | null;
}

export function useRoles() {
  return useApi<SysRole[]>("/system/roles");
}

export async function createRole(data: {
  name: string;
  code: string;
  description?: string;
  permissions?: string;
}) {
  await api.post("/system/roles", data);
  await mutate("/system/roles");
}

export async function updateRole(id: number, data: Record<string, unknown>) {
  await api.put(`/system/roles/${id}`, data);
  await mutate("/system/roles");
}

export async function deleteRole(id: number) {
  await api.delete(`/system/roles/${id}`);
  await mutate("/system/roles");
}

// ==================== 菜单（动态导航树） ====================
export interface MenuNode {
  id: number;
  parent_id: number | null;
  title: string;
  path: string | null;
  page_key: string | null;
  icon: string | null;
  sort_order: number;
  required_permission: string | null;
  is_visible: boolean;
  children?: MenuNode[];
}

/** 管理员菜单树（全量，含不可见/无权限项，带 children 嵌套）。 */
export function useMenus() {
  return useApi<MenuNode[]>("/system/menus");
}
/** 当前用户可见菜单树（后端已按 is_visible + RBAC 权限过滤，组内全空则剔除组）。Sidebar/Topbar 用。 */
export function useMyMenu() {
  return useApi<MenuNode[]>("/system/menus/my-menu");
}

export async function createMenu(data: {
  parent_id?: number | null;
  title: string;
  path?: string;
  page_key?: string;
  icon?: string;
  sort_order?: number;
  required_permission?: string;
  is_visible?: boolean;
}) {
  await api.post("/system/menus", data);
  await mutate("/system/menus");
  await mutate("/system/menus/my-menu");
}

export async function updateMenu(id: number, data: Record<string, unknown>) {
  await api.put(`/system/menus/${id}`, data);
  await mutate("/system/menus");
  await mutate("/system/menus/my-menu");
}

export async function deleteMenu(id: number) {
  await api.delete(`/system/menus/${id}`);
  await mutate("/system/menus");
  await mutate("/system/menus/my-menu");
}

export async function moveMenu(
  id: number,
  direction: "up" | "down" | "to_child" | "to_root"
) {
  await api.patch(`/system/menus/${id}/move`, { direction });
  await mutate("/system/menus");
  await mutate("/system/menus/my-menu");
}

// ==================== 执行 ====================
export interface ExecRecord {
  id: number;
  name: string;
  target_type: string;
  status: string;
  total: number;
  passed: number;
  failed: number;
  skipped: number;
  duration_ms: number;
  triggered_by: string;
  created_at: string | null;
}


export function useExecRecords() {
  return useApi<ExecRecord[]>("/execution/records");
}

export async function getExecRecord(id: number) {
  const response = (await api.get(`/execution/records/${id}`)) as {
    code: number;
    data: {
      status: string;
      total: number;
      passed: number;
      failed: number;
      results: unknown[];
    };
  };
  return response.data;
}

export async function runTests(data: {
  name?: string;
  case_ids?: number[];
  suite_id?: number;
  env_id?: number;
  workers?: number;
}) {
  const res = (await api.post("/execution/run", data)) as {
    code: number;
    data: {
      record_id: number;
      status: string;
      total: number;
      passed: number;
      failed: number;
      skipped: number;
      duration_ms: number;
      results: unknown[];
      // 参数化数据集展开/截断等计划期提示（§3.7），执行结果里回显
      notes?: string[];
    };
  };
  await mutate("/execution/records");
  return res.data;
}

export async function deleteExecRecord(id: number) {
  await api.delete(`/execution/records/${id}`);
  await mutate("/execution/records");
}

/**
 * 订阅执行记录实时日志流（SSE）—— 已按产品决断删除。
 *
 * 后端 `/execution/records/{id}/stream` 端点保留（§5「Redis 作执行 SSE 总线」已收编，
 * 可供外部/后续消费），但 2026-08-16 需求修订明确「执行记录移除无效的『实时日志』
 * 订阅入口与自动弹出逻辑，执行完成直接展示最终结果」，前端不再有任何订阅方。
 * 这里原留着一份 90 行的 `subscribeExecStream` 客户端零调用挂着——已于第十五轮删除，
 * 免得下一轮校验又把它当成"能力已就绪"的证据。要重接就照端点重写，别复活死代码。
 */

// ==================== AI ====================
export interface LLMConfigItem {
  id: number;
  name: string;
  provider: string;
  model: string;
  base_url: string | null;
  user_agent: string | null;
  usage_query_enabled: boolean;
  enabled: boolean;
  is_default: boolean;
  /** 故障转移优先级：数字小的先试。列表已按此升序返回。 */
  priority: number;
  has_key: boolean;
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
  api_key: string;
  base_url: string;
  user_agent?: string;
  usage_query_enabled?: boolean;
  enabled?: boolean;
  is_default?: boolean;
  priority?: number;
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
    usage_query_enabled?: boolean;
    enabled?: boolean;
    is_default?: boolean;
    priority?: number;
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

/** 一键切换默认模型（顶栏快速切换用，无需带全量字段）。 */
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
  usage_query_enabled?: boolean;
}

export async function discoverLLMModels(data: LLMRemoteProbeInput): Promise<{
  models: string[];
  endpoint: string;
}> {
  const res = (await api.post("/ai/llm-configs/discover-models", data)) as {
    code: number;
    data: { models: string[]; endpoint: string };
  };
  return res.data;
}

export interface LLMUsageResult {
  endpoint: string;
  summary: Record<string, unknown>;
  raw: unknown;
}

export async function queryLLMUsage(
  data: LLMRemoteProbeInput
): Promise<LLMUsageResult> {
  const res = (await api.post("/ai/llm-configs/query-usage", data)) as {
    code: number;
    data: LLMUsageResult;
  };
  return res.data;
}

export async function deleteLLMConfig(id: number) {
  await api.delete(`/ai/llm-configs/${id}`);
  await mutate("/ai/llm-configs");
}

export interface ChatSessionItem {
  id: number;
  title: string;
  llm_config_id?: number | null;
  message_count: number;
  created_at?: string | null;
  /** aborted = 客户端断连/手动停止（模型侧没报错），与 failed 区分开显示。 */
  generation_status?: "idle" | "processing" | "completed" | "failed" | "aborted";
  generation_error?: string | null;
  generation_started_at?: string | null;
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
  } | null;
  created_at: string | null;
}

/** AI 对话引用的文件附件（已上传）。 */
export interface ChatFileRef {
  name: string;
  url: string;
  content_type?: string | null;
  size: number;
}

/** 上传 AI 对话文件（限 100MB），返回可引用的 url。 */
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
}

/**
 * 流式对话（SSE）。返回 AbortController，可调用 .abort() 中断流式。
 *
 * 后端 SSE 帧格式：
 *   data: {"session_id":..,"model":..}      首帧元信息
 *   data: {"txt":"..."}                     增量 token
 *   data: {"error":"..."}                   错误
 *   data: {"diag":{...}}                    收尾诊断（供应商尝试记录）
 *   data: [DONE]                            结束
 */
export async function sendChatStream(
  data: {
    session_id?: number;
    content: string;
    llm_config_id?: number;
    ref_kbs?: number[];
    ref_skills?: string[];
    files?: ChatFileRef[];
  },
  handlers: {
    onMeta?: (m: { session_id: number; model: string | null }) => void;
    onToken: (t: string) => void;
    onError?: (e: string) => void;
    onDiag?: (d: ChatStreamDiag) => void;
    /** 本地主动 abort（点停止/切页面）时触发；后端会把会话记为 aborted 并保留已生成内容。 */
    onAbort?: () => void;
    onDone?: () => void;
  }
): Promise<AbortController> {
  const controller = new AbortController();
  const token =
    typeof window !== "undefined" ? localStorage.getItem("atp_token") : null;

  (async () => {
    try {
      const resp = await fetch("/api/v1/ai/chat", {
        method: "POST",
        signal: controller.signal,
        headers: {
          "Content-Type": "application/json",
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
        },
        body: JSON.stringify({ ...data, stream: true }),
      });
      if (!resp.ok || !resp.body) {
        handlers.onError?.(`HTTP ${resp.status}`);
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
          if (!line.startsWith("data:")) continue;
          const payload = line.slice(5).trim();
          if (payload === "[DONE]") {
            handlers.onDone?.();
            return;
          }
          try {
            const obj = JSON.parse(payload);
            if ("session_id" in obj) handlers.onMeta?.(obj);
            else if ("error" in obj) handlers.onError?.(obj.error);
            else if ("diag" in obj) handlers.onDiag?.(obj.diag);
            else if ("txt" in obj) handlers.onToken(obj.txt);
          } catch {
            /* 忽略无法解析的帧 */
          }
        }
      }
      handlers.onDone?.();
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

export async function deleteChatSession(id: number) {
  await api.delete(`/ai/sessions/${id}`);
  await mutate("/ai/sessions");
}

// ==================== 元素管理 ====================
export interface ElementPageItem {
  id: number;
  project_id: number;
  name: string;
  element_count: number;
}

export interface ElementItem {
  id: number;
  page_id: number;
  name: string;
  locator_type: string;
  locator_value: string;
  description: string | null;
}

export function useElementPages(projectId: number | null) {
  return useApi<ElementPageItem[]>(
    projectId ? `/elements/pages?project_id=${projectId}` : null
  );
}

export function useElements(pageId: number | null) {
  return useApi<ElementItem[]>(pageId ? `/elements?page_id=${pageId}` : null);
}

export async function createElementPage(data: { project_id: number; name: string }) {
  await api.post("/elements/pages", data);
  await mutate(`/elements/pages?project_id=${data.project_id}`);
}

export async function deleteElementPage(projectId: number, pageId: number) {
  await api.delete(`/elements/pages/${pageId}`);
  await mutate(`/elements/pages?project_id=${projectId}`);
}

export async function updateElementPage(
  projectId: number,
  pageId: number,
  name: string
) {
  await api.put(`/elements/pages/${pageId}`, { name });
  await mutate(`/elements/pages?project_id=${projectId}`);
}

export async function createElement(data: {
  page_id: number;
  name: string;
  locator_type: string;
  locator_value: string;
  description?: string;
}) {
  await api.post("/elements", data);
  await mutate(`/elements?page_id=${data.page_id}`);
}

export async function updateElement(
  pageId: number,
  id: number,
  data: Record<string, unknown>
) {
  await api.put(`/elements/${id}`, data);
  await mutate(`/elements?page_id=${pageId}`);
}

export async function deleteElement(pageId: number, id: number) {
  await api.delete(`/elements/${id}`);
  await mutate(`/elements?page_id=${pageId}`);
}

// ==================== CI 触发 ====================
export interface CiTriggerItem {
  id: number;
  project_id: number;
  name: string;
  token: string;
  target_type: string;
  target_id: number;
  enabled: boolean;
  webhook_url: string;
}

export function useCiTriggers(projectId: number | null) {
  return useApi<CiTriggerItem[]>(
    projectId ? `/ci/triggers?project_id=${projectId}` : null
  );
}

export async function createCiTrigger(data: {
  project_id: number;
  name: string;
  target_type: string;
  target_id: number;
  enabled?: boolean;
}) {
  await api.post("/ci/triggers", data);
  await mutate(`/ci/triggers?project_id=${data.project_id}`);
}

export async function updateCiTrigger(
  projectId: number,
  id: number,
  data: Record<string, unknown>
) {
  await api.put(`/ci/triggers/${id}`, data);
  await mutate(`/ci/triggers?project_id=${projectId}`);
}

export async function deleteCiTrigger(projectId: number, id: number) {
  await api.delete(`/ci/triggers/${id}`);
  await mutate(`/ci/triggers?project_id=${projectId}`);
}

/** 重新生成触发 token。 */
export async function regenerateCiToken(projectId: number, id: number) {
  await api.post(`/ci/triggers/${id}/regenerate`, {});
  await mutate(`/ci/triggers?project_id=${projectId}`);
}

// ==================== 报告管理 ====================
export interface ReportItem {
  id: number;
  record_id: number;
  report_type: string;
  report_path: string | null;
  name: string | null;
  status: string | null;
  total: number;
  passed: number;
  failed: number;
  pass_rate: number;
  duration_ms: number;
  created_at: string | null;
}

export function useReports() {
  return useApi<ReportItem[]>("/reports");
}

export async function generateReport(recordId: number, reportType = "json") {
  const res = (await api.post("/reports/generate", {
    record_id: recordId,
    report_type: reportType,
  })) as { code: number; data: { id: number; summary: Record<string, unknown> } };
  await mutate("/reports");
  return res.data;
}

/** Allure 报告信息（来自后端 /reports/allure）。 */
export interface AllureInfo {
  results_dir?: string;
  result_count?: number;
  html_generated?: boolean;
  html_reason?: string;
  html_url?: string | null;
}

export async function generateAllure(recordId: number) {
  const res = (await api.post("/reports/allure", {
    record_id: recordId,
  })) as {
    code: number;
    data: { id: number; summary: Record<string, unknown>; allure: AllureInfo };
  };
  await mutate("/reports");
  return res.data;
}

export async function getReportDetail(id: number) {
  return (await api.get(`/reports/${id}`)) as {
    code: number;
    data: {
      id: number;
      record_id: number;
      report_type: string;
      summary: Record<string, unknown>;
      created_at: string | null;
    };
  };
}

export async function deleteReport(id: number) {
  await api.delete(`/reports/${id}`);
  await mutate("/reports");
}

// ==================== 用例套件 ====================
export interface SuiteItem {
  id: number;
  project_id: number;
  name: string;
  description: string | null;
  on_failure: string;
  case_count: number;
}

export interface SuiteCase {
  item_id: number;
  case_id: number;
  name: string;
  method: string | null;
  url: string | null;
  order_no: number;
  enabled: number;
}

export function useSuites(projectId: number | null) {
  return useApi<SuiteItem[]>(projectId ? `/suites?project_id=${projectId}` : "/suites");
}

export function useSuiteCases(suiteId: number | null) {
  return useApi<SuiteCase[]>(suiteId ? `/suites/${suiteId}/cases` : null);
}

export async function createSuite(data: {
  project_id: number;
  name: string;
  description?: string;
  on_failure?: string;
}) {
  await api.post("/suites", data);
  await mutate((k) => typeof k === "string" && k.startsWith("/suites"));
}

export async function updateSuite(
  id: number,
  data: { name?: string; description?: string; on_failure?: string },
) {
  await api.put(`/suites/${id}`, data);
  await mutate((k) => typeof k === "string" && k.startsWith("/suites"));
}

export async function deleteSuite(id: number) {
  await api.delete(`/suites/${id}`);
  await mutate((k) => typeof k === "string" && k.startsWith("/suites"));
}

/** 整体覆盖套件内用例：按数组顺序设置 order_no，每项可启停。 */
export async function setSuiteCases(
  suiteId: number,
  items: { case_id: number; enabled: number }[],
) {
  await api.put(`/suites/${suiteId}/cases`, { items });
  await mutate(`/suites/${suiteId}/cases`);
  await mutate((k) => typeof k === "string" && k.startsWith("/suites"));
}

// ==================== 通知配置 ====================
export interface NotifyItem {
  id: number;
  project_id: number | null;
  name: string;
  channel: string;
  config: Record<string, unknown> & { has_secret?: boolean };
  enabled: boolean;
}

export function useNotifyConfigs() {
  return useApi<NotifyItem[]>("/notify");
}

export async function createNotify(data: {
  project_id?: number;
  name: string;
  channel: string;
  config: Record<string, unknown>;
  enabled?: boolean;
}) {
  await api.post("/notify", data);
  await mutate("/notify");
}

export async function updateNotify(
  id: number,
  data: {
    name?: string;
    channel?: string;
    config?: Record<string, unknown>;
    enabled?: boolean;
  },
) {
  await api.put(`/notify/${id}`, data);
  await mutate("/notify");
}

export async function deleteNotify(id: number) {
  await api.delete(`/notify/${id}`);
  await mutate("/notify");
}

export async function testNotify(id: number, content?: string) {
  return (await api.post(`/notify/${id}/test`, {
    content: content ?? "【ATP 自动化测试平台】这是一条测试通知。",
  })) as { code: number; message: string; data: { success: boolean } };
}

// ==================== 性能测试 ====================
export interface PerfPlanItem {
  id: number;
  project_id: number;
  name: string;
  description: string | null;
  metrics_url: string | null;
  group_count: number;
}

export interface PerfGroupItem {
  id: number;
  plan_id: number;
  name: string;
  users: number;
  spawn_rate: number;
  duration_sec: number;
  api_ids: number[];
}

export interface PerfMetrics {
  total: number;
  tps: number;
  avg_rt_ms: number;
  p95_ms: number;
  min_ms?: number;
  max_ms?: number;
  errors?: number;
  error_rate: number;
  elapsed_sec?: number;
  // 压测实时（后端常采，CPU 需被测端采集故可能为 null）
  concurrency?: number;
  trans_per_sec?: number;
  cpu_used?: number | null;
  cpu_source?: string;
}

export interface PerfResultItem {
  id: number;
  plan_id: number;
  tps: number;
  avg_rt_ms: number;
  error_rate: number;
  metrics: PerfMetrics;
  created_at: string | null;
}

export function usePerfPlans(projectId: number | null) {
  return useApi<PerfPlanItem[]>(
    projectId ? `/perf/plans?project_id=${projectId}` : "/perf/plans"
  );
}

export function usePerfGroups(planId: number | null) {
  return useApi<PerfGroupItem[]>(planId ? `/perf/plans/${planId}/groups` : null);
}

export function usePerfResults(planId: number | null) {
  return useApi<PerfResultItem[]>(planId ? `/perf/plans/${planId}/results` : null);
}

export async function createPerfPlan(data: {
  project_id: number;
  name: string;
  description?: string;
  metrics_url?: string | null;
}) {
  await api.post("/perf/plans", data);
  await mutate((k) => typeof k === "string" && k.startsWith("/perf/plans"));
}

export async function deletePerfPlan(id: number) {
  await api.delete(`/perf/plans/${id}`);
  await mutate((k) => typeof k === "string" && k.startsWith("/perf/plans"));
}

/** 设置性能计划的被测端 CPU 指标采集端点（留空则停用 CPU 采集）。 */
export async function updatePerfPlanMetricsUrl(id: number, metrics_url: string | null) {
  await api.patch(`/perf/plans/${id}/metrics`, { metrics_url });
  await mutate((k) => typeof k === "string" && k.startsWith("/perf/plans"));
}

export async function createPerfGroup(
  planId: number,
  data: {
    name: string;
    users: number;
    spawn_rate: number;
    duration_sec: number;
    api_ids: number[];
  }
) {
  await api.post(`/perf/plans/${planId}/groups`, data);
  await mutate(`/perf/plans/${planId}/groups`);
  await mutate((k) => typeof k === "string" && k.startsWith("/perf/plans"));
}

export async function deletePerfGroup(planId: number, groupId: number) {
  await api.delete(`/perf/groups/${groupId}`);
  await mutate(`/perf/plans/${planId}/groups`);
}

export async function runPerf(groupId: number, envId?: number) {
  const res = (await api.post("/perf/run", {
    group_id: groupId,
    env_id: envId,
  })) as {
    code: number;
    data: {
      result_id: number;
      plan_id: number;
      users: number;
      duration_sec: number;
      metrics: PerfMetrics;
    };
  };
  await mutate((k) => typeof k === "string" && k.includes("/results"));
  return res.data;
}

// ==================== 知识库 ====================
export interface KnowledgeBaseItem {
  id: number;
  name: string;
  description: string | null;
  embedding_model: string;
  doc_count: number;
  chunk_count: number;
}

export interface KBDocumentItem {
  id: number;
  filename: string;
  status: string;
  chunk_count: number;
  created_at: string | null;
}

export interface KBSearchHit {
  chunk_id: number;
  doc_id: number;
  seq: number;
  content: string;
  score: number;
}

export function useKnowledgeBases() {
  return useApi<KnowledgeBaseItem[]>("/knowledge/bases");
}

export async function createKnowledgeBase(data: {
  name: string;
  description?: string;
  embedding_model?: string;
}) {
  await api.post("/knowledge/bases", data);
  await mutate("/knowledge/bases");
}

export async function deleteKnowledgeBase(id: number) {
  await api.delete(`/knowledge/bases/${id}`);
  await mutate("/knowledge/bases");
}

export function useKBDocuments(kbId: number | null) {
  return useApi<KBDocumentItem[]>(
    kbId ? `/knowledge/bases/${kbId}/documents` : null
  );
}

export async function uploadKBDocument(kbId: number, file: File) {
  const form = new FormData();
  form.append("file", file);
  await api.post(`/knowledge/bases/${kbId}/documents`, form, {
    headers: { "Content-Type": "multipart/form-data" },
  });
  await mutate(`/knowledge/bases/${kbId}/documents`);
  await mutate("/knowledge/bases");
}

export async function deleteKBDocument(kbId: number, docId: number) {
  await api.delete(`/knowledge/documents/${docId}`);
  await mutate(`/knowledge/bases/${kbId}/documents`);
  await mutate("/knowledge/bases");
}

export async function searchKnowledgeBase(kbId: number, query: string, topK = 5) {
  const res = (await api.post(`/knowledge/bases/${kbId}/search`, {
    query,
    top_k: topK,
  })) as { code: number; data: KBSearchHit[] };
  return res.data;
}

// ==================== Skills 市场 + 产物库 ====================
export interface SkillItem {
  id: number;
  name: string;
  version: string | null;
  source: string;
  source_url: string | null;
  description: string | null;
  status: string;
  status_reason?: string | null;
  artifact_count: number;
  created_at: string | null;
}

export function useSkills() {
  return useApi<SkillItem[]>("/skills");
}

export async function importSkillFromGithub(
  url: string,
  description?: string,
  onProgress?: (percent: number) => void,
) {
  onProgress?.(8);
  // 回传后端 message：clone 失败时里面带着分类后的可操作原因，调用方要展示给用户
  const res = (await api.post("/skills/import/github", { url, description })) as {
    code: number;
    message: string;
    data: { id: number; name: string; status: string };
  };
  onProgress?.(100);
  await mutate("/skills");
  return res;
}

export async function importSkillLocal(file: File, onProgress?: (percent: number) => void) {
  const form = new FormData();
  form.append("file", file);
  await api.post("/skills/import/local", form, {
    headers: { "Content-Type": "multipart/form-data" },
    onUploadProgress: (event) => {
      if (event.total) onProgress?.(Math.round((event.loaded / event.total) * 80));
    },
  });
  onProgress?.(100);
  await mutate("/skills");
}

export async function deleteSkill(id: number) {
  await api.delete(`/skills/${id}`);
  await mutate("/skills");
}

export async function batchDeleteSkills(ids: number[]) {
  await api.post("/skills/batch-delete", { ids });
  await mutate("/skills");
}

export interface SkillArtifactItem {
  id: number;
  skill_id: number | null;
  skill_name: string | null;
  session_id: number | null;
  filename: string;
  size_bytes: number;
  content_type: string | null;
  generation_duration_ms: number | null;
  source: "auto" | "upload";
  created_at: string | null;
}

export function useSkillArtifacts() {
  return useApi<SkillArtifactItem[]>("/skills/artifacts");
}

export interface SkillArtifactDetail {
  id: number;
  skill_id: number | null;
  session_id: number | null;
  filename: string;
  size_bytes: number;
  content_type: string | null;
  generation_duration_ms: number | null;
  readable: boolean;
  content?: string; // 文本类产物的内联预览内容
  truncated?: boolean;
  preview_url?: string; // 图片类：可直接 <img src>
}

/** 产物详情（含可预览内容：文本内联 / 图片预览地址）。 */
export async function getSkillArtifact(id: number): Promise<SkillArtifactDetail> {
  const res = (await api.get(`/skills/artifacts/${id}`)) as {
    code: number;
    data: SkillArtifactDetail;
  };
  return res.data;
}

/** 获取产物完整二进制内容，供 HTML/图片等大文件预览使用。 */
export async function getSkillArtifactBlob(id: number): Promise<Blob> {
  return (await api.get(`/skills/artifacts/${id}/download`, {
    responseType: "blob",
  })) as unknown as Blob;
}

export async function uploadSkillArtifact(file: File, skillId?: number) {
  const form = new FormData();
  form.append("file", file);
  if (skillId) form.append("skill_id", String(skillId));
  await api.post("/skills/artifacts/upload", form, {
    headers: { "Content-Type": "multipart/form-data" },
  });
  await mutate("/skills/artifacts");
  await mutate("/skills");
}

export async function deleteSkillArtifact(id: number) {
  await api.delete(`/skills/artifacts/${id}`);
  await mutate("/skills/artifacts");
}

/** 下载产物：用 axios 取 blob，触发浏览器保存。 */
export async function downloadSkillArtifact(id: number, filename: string) {
  const blob = (await api.get(`/skills/artifacts/${id}/download`, {
    responseType: "blob",
  })) as unknown as Blob;
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}
