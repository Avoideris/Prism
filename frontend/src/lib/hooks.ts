"use client";

import { mutate } from "swr";
export { mutate };
import { useEffect, useRef, useState } from "react";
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
  /** 响应提取器（§5.35），JSON 数组文本，每元素 {name, source, expr, scope}。
      **提取只在接口资产上维护**：用例步骤不再各配一份，否则两处都有时判不清用哪个。 */
  extractors: string | null;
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
  // extractors 不在这里：提取器只在接口资产上（ApiItem.extractors，§5.35 单源）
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
  /** 显式绑定的参数化数据集（§3.7）；null = 不绑定，走 `${}` 隐式兜底 */
  param_dataset_id: number | null;
  /** 要跑的数据行 id（JSON 数组文本）；null/空 = 该数据集全部行 */
  param_row_ids: string | null;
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

/** 删除项目的影响预览：一类数据一条（后端只回 count > 0 的条目）。 */
export interface DeleteImpactItem {
  key: string;
  label: string;
  count: number;
}

export interface ProjectDeleteImpact {
  project_id: number;
  project_name: string;
  /** 所有条目之和，直接当"合计 N 项"用 */
  total: number;
  items: DeleteImpactItem[];
}

/** 拉取删除影响预览。删除弹窗要显示真实数量，而不是一句"将删除相关数据"。 */
export async function fetchProjectDeleteImpact(id: number): Promise<ProjectDeleteImpact> {
  const res = (await api.get(`/projects/${id}/delete-impact`)) as {
    data: ProjectDeleteImpact;
  };
  return res.data;
}

/** 删除项目：后端级联清掉用例/接口/报告等全部关联数据，回执带实际删除量。 */
export async function deleteProject(id: number): Promise<ProjectDeleteImpact> {
  const res = (await api.delete(`/projects/${id}`)) as { data: ProjectDeleteImpact };
  await mutate("/projects");
  return res.data;
}

// ==================== 环境 ====================
export function useEnvironments(projectId: number | null) {
  return useApi<Environment[]>(projectId ? `/projects/${projectId}/environments` : null);
}

/**
 * 「选执行环境」的下拉状态，**默认选中第一个环境**。三处执行入口（执行记录 / 用例套件 /
 * 性能计划）共用这一份，否则默认值会各写一遍、以后有一处漏改。
 *
 * 为什么不默认「不指定」：base_url 只有选了环境才有值（后端 `build_plan` 里是
 * `base_url = ""`，仅 env_id 非空时才填），而接口资产存的是相对路径。两者一撞，
 * 执行侧压根拼不出完整 URL——报障时报告首屏只有一句 missing protocol。
 *
 * envs 是 SWR 数组、每次重新校验都是新引用，所以用 ref 记住"已经为哪个项目定过默认值"：
 * 只按 envs 做依赖会在人手动改成「不指定」之后又把选择覆盖回去。切项目要重新定。
 */
export function useDefaultEnv(
  projectId: number | null,
  envs: Environment[] | undefined
): [number | null, (id: number | null) => void] {
  const [envId, setEnvId] = useState<number | null>(null);
  const defaultedFor = useRef<number | null>(null);
  useEffect(() => {
    if (!envs || projectId === null) return;
    if (defaultedFor.current === projectId) return;
    defaultedFor.current = projectId;
    setEnvId(envs.length ? envs[0].id : null);
  }, [projectId, envs]);
  return [envId, setEnvId];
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
  extractors?: string | null;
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
  extractors?: string | null;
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

/** 调试请求回声：后端**渲染后**的真实请求。界面上「请求地址 / 请求参数」显示的就是它。

    前端刻意不重算：`${字段名}` 与内置函数只有后端一份实现（runner/varsub），
    前端照抄一遍必然与后端漂开，而漂开的表现是"页面显示替换了、实际发的是字面量"。 */
export interface ApiDebugRequestEcho {
  method: string;
  url: string;
  headers: Record<string, string>;
  params: Record<string, string>;
  /** none | json | data(表单) | content(raw 文本) —— 决定 body 怎么展示 */
  body_kind: string;
  body: unknown;
}

/** 一条提取结果（后端 api_runner._extract 的明细行）。未命中的也在里面，带 error。 */
export interface ApiExtractionRow {
  name: string;
  /** body / raw / regex / header / cookie / status / elapsed */
  source: string;
  expr: string;
  ok: boolean;
  value?: unknown;
  error?: string;
}

/** 单接口调试响应（后端 /design/apis/debug）。 */
export interface ApiDebugResult {
  ok: boolean;
  status: number | null;
  headers: Record<string, string>;
  body: unknown;
  elapsed_ms: number;
  error?: string;
  /** 成功与失败分支都会带（地址拼错/变量没替换上正是最常见的失败原因） */
  request?: ApiDebugRequestEcho;
  /** 未命中的占位符原文（如 `${没这个变量}`）。非空即表示后端**拒发了这次请求**：
      变量名/内置函数名写错时把字面量发出去，只会换回一个语义无关的 4xx，真因就此消失。 */
  unresolved?: string[];
  /** 提取器的逐条结果（§5.35）。调试**只验不写**：不落库、不进变量表，
      用的是执行器同一份实现，所以"调试取到了"能代表"执行也取得到"。 */
  extractions?: ApiExtractionRow[];
  /** 前置脚本回执：只有请求里带了 pre_script 才有。`set_vars` 是这段脚本**实际交出去的名字**
      ——body 里该引的就是它们（脚本内部的局部变量名不出沙箱）。`output` 是脚本 print 的内容。
      前置真失败时后端不发请求：`ok=false` + error 前缀「前置条件执行失败」。 */
  pre?: {
    ok: boolean;
    skipped: boolean;
    error?: string | null;
    output: string;
    set_vars: string[];
    elapsed_ms: number;
  } | null;
}

/** 单接口调试：发一次真实请求，不落库、不做断言。选 env_id 时用其 base_url 拼前缀。
    带 project_id 才能替换 `${字段名}`（后端据此加载项目变量）。 */
export async function debugApi(data: {
  method: string;
  path: string;
  headers?: string | null;
  params?: string | null;
  body?: string | null;
  env_id?: number | null;
  project_id?: number | null;
  /** 提取器 JSON 数组文本；带上就当场验一遍表达式（只验不写） */
  extractors?: string | null;
  /** 前置脚本原文（编辑器里当下的，不是库里的）。带上就**先跑它再发请求**，
      它 set_var 的变量参与渲染；不带则与以前一样只走项目变量。仍不往变量表写值。 */
  pre_script?: string | null;
  /** `python` / `js`，缺省 python。 */
  pre_language?: string | null;
}): Promise<ApiDebugResult> {
  return api.post("/design/apis/debug", data);
}

// ==================== 内置函数清单 ====================
/** 一个内置函数。清单全部来自后端注册表（runner/builtins），前端不维护副本。 */
export interface BuiltinFn {
  name: string;
  group: string;
  /** 带参数名的签名，如 `$randomInt(最小值?, 最大值?)` */
  signature: string;
  /** 可直接复制粘贴的完整写法，如 `${$randomInt(1,100)}` */
  usage: string;
  description: string;
  /** 后端现场求值的示例输出（不是写死的字符串） */
  example: string;
}

export interface BuiltinGroup {
  group: string;
  items: BuiltinFn[];
}

/** 内置函数清单。后端 catalog() 是唯一事实源：加了函数这里自动多一条。 */
export function useBuiltins() {
  return useApi<BuiltinGroup[]>("/design/builtins");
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

/** 「按脚本重新生成步骤」的结果。 */
export interface ReparseStepsResult {
  step_count: number;
  /** 没能转成步骤的行（iframe / 文件上传 / 鼠标坐标等），必须显示给用户。 */
  warnings: string[];
  /** 后端已落库的 ui_steps JSON 串；前端据此直接刷新草稿，省一次 GET。 */
  ui_steps: string;
}

/** 解析失败时照样要把 warnings 带出来：「一条都没解析出来」的原因全在里头，
 *  走通用 unwrap 会把 data 连同 warnings 一起丢掉。 */
export class ReparseStepsError extends Error {
  warnings: string[];
  constructor(message: string, warnings: string[]) {
    super(message);
    this.name = "ReparseStepsError";
    this.warnings = warnings;
  }
}

/** 把用例已存的录制脚本重新解析成 UI 步骤。后端直接落库，无需再点保存。
 *  会新建元素/元素页面，所以连元素缓存一起失效。 */
export async function reparseRecordedSteps(caseId: number): Promise<ReparseStepsResult> {
  const res = (await api.post(`/design/cases/${caseId}/reparse-steps`, {})) as {
    code: number;
    message: string;
    data: ReparseStepsResult | null;
  };
  if (res.code !== 200) {
    throw new ReparseStepsError(res.message || "生成步骤失败", res.data?.warnings ?? []);
  }
  await mutate(`/design/cases/${caseId}`);
  await mutate((k) => typeof k === "string" && k.startsWith("/elements"));
  return res.data as ReparseStepsResult;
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

/** 脚本调试里被赋值的一个变量。`kind=same` 表示赋了个与原值相同的值（做差看不出来）。 */
export interface ScriptSetVarRow {
  name: string;
  value: unknown;
  kind: "new" | "changed" | "same";
}

/** 脚本模板调试响应（后端 `/design/scripts/debug`）。 */
export interface ScriptDebugResult {
  ok: boolean;
  /** 沙箱没跑（JS 未装 quickjs / 语言不认）——既不是成功也不是失败，必须单独显示 */
  skipped: boolean;
  error?: string | null;
  /** 脚本 print 出来的内容 */
  output: string;
  elapsed_ms: number;
  /** 喂进沙箱的变量**名**（后端刻意不回值：项目变量里有令牌密码） */
  available: string[];
  set_vars: ScriptSetVarRow[];
}

/** 脚本模板调试：把编辑器里的当前内容在执行期同一个沙箱里跑一遍。
 *  不落库、不写变量表、不产生执行记录，所以"存之前先试一把"是安全的。 */
export async function debugTestScript(data: {
  language: string;
  content: string;
  project_id?: number | null;
}): Promise<ScriptDebugResult> {
  // 沙箱超时是 30s（与执行期同口径）。axios 实例默认也是 30s，撞上就会先被前端掐断，
  // 把后端那句「前置脚本执行超时」换成一句 axios 的 timeout of 30000ms exceeded。
  return api.post("/design/scripts/debug", data, { timeout: 45000 });
}

// 接口夹具 ApiFixture（§5.39）：conftest 式共享前后置，装载后隐式生效
export interface ApiFixtureItem {
  id: number;
  project_id: number;
  name: string;
  description: string | null;
  scope: "session" | "case";
  setup_kind: "api" | "script";
  setup_api_id: number | null;
  setup_language: string;
  setup_script: string | null;
  teardown_kind: "none" | "api" | "script" | "sql";
  teardown_api_id: number | null;
  teardown_language: string;
  teardown_script: string | null;
  teardown_db_conn_id: number | null;
  apply_to: "project" | "suite";
  /** 后端出参已是 int 数组（库里存 JSON 文本，schema 层转过）。 */
  suite_ids: number[] | null;
  order_no: number;
  enabled: number;
  created_at: string | null;
}

export function useApiFixtures(projectId: number | null) {
  return useApi<ApiFixtureItem[]>(
    projectId ? `/design/api-fixtures?project_id=${projectId}` : null
  );
}

export async function createApiFixture(data: Record<string, unknown>) {
  await api.post("/design/api-fixtures", data);
  await mutate((k) => typeof k === "string" && k.startsWith("/design/api-fixtures"));
}

export async function updateApiFixture(id: number, data: Record<string, unknown>) {
  await api.put(`/design/api-fixtures/${id}`, data);
  await mutate((k) => typeof k === "string" && k.startsWith("/design/api-fixtures"));
}

export async function deleteApiFixture(id: number) {
  await api.delete(`/design/api-fixtures/${id}`);
  await mutate((k) => typeof k === "string" && k.startsWith("/design/api-fixtures"));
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

// ==================== 参数化数据集（§3.7） ====================
/** 一列 = pytest parametrize 的一个 argname，用例里以 `${name}` 引用。 */
export interface ParamColumn {
  name: string;
  description: string;
}

/** 一行 = 一个 pytest 测试项。id 由后端归一化补齐，用例侧靠它勾选行。 */
export interface ParamRow {
  /** 新增的行在前端为 null，保存后由后端补 id */
  id: number | null;
  values: Record<string, string>;
  /** false → pytest.mark.skip */
  enabled: boolean;
  /** true → pytest.mark.xfail(strict=False) */
  expect_fail: boolean;
  note: string;
}

/** 列表项：后端刻意不回 rows 全量（几百行 × N 集会把列表接口撑爆）。 */
export interface ParamDatasetListItem {
  id: number;
  project_id: number;
  name: string;
  description: string | null;
  source: string;
  column_names: string[];
  row_count: number;
  enabled_row_count: number;
  db_conn_id: number | null;
  max_rows: number | null;
  created_at?: string;
}

export interface ParamDataset {
  id: number;
  project_id: number;
  name: string;
  description: string | null;
  /** manual = 手工表格 / sql = 从被测库取数 */
  source: string;
  columns: ParamColumn[];
  rows: ParamRow[];
  db_conn_id: number | null;
  sql: string | null;
  max_rows: number | null;
  created_at?: string;
}

/** 单个数据集的行数硬上限，与后端 services.param_data.PARAM_MAX_ROWS 一致。 */
export const PARAM_MAX_ROWS = 200;

export function useParamDatasets(projectId: number | null) {
  return useApi<ParamDatasetListItem[]>(
    projectId ? `/config/param-datasets?project_id=${projectId}` : null,
    // 项目切换时旧列表不可复用：旧数据集 id 会被编辑器误选并继续编辑。
    { keepPreviousData: false }
  );
}

export function useParamDataset(id: number | null) {
  return useApi<ParamDataset>(id ? `/config/param-datasets/${id}` : null);
}

/** 列表与详情两个 key 都失效：编辑器读详情、左侧列表读列表，只刷一个会看到旧行数。 */
async function mutateParamDatasets(projectId?: number, id?: number) {
  await mutate((k) => typeof k === "string" && k.startsWith("/config/param-datasets"));
  if (projectId) await mutate(`/config/param-datasets?project_id=${projectId}`);
  if (id) await mutate(`/config/param-datasets/${id}`);
}

export async function createParamDataset(data: {
  project_id: number;
  name: string;
  description?: string | null;
  source?: string;
  columns?: ParamColumn[];
  rows?: ParamRow[];
  db_conn_id?: number | null;
  sql?: string | null;
  max_rows?: number | null;
}) {
  const res = (await api.post("/config/param-datasets", data)) as ParamDataset;
  await mutateParamDatasets(data.project_id);
  return res;
}

export async function updateParamDataset(
  id: number,
  data: Partial<Omit<ParamDataset, "id" | "project_id" | "created_at">>,
  projectId?: number
) {
  const res = (await api.put(`/config/param-datasets/${id}`, data)) as ParamDataset;
  await mutateParamDatasets(projectId, id);
  return res;
}

export async function deleteParamDataset(id: number, projectId?: number) {
  await api.delete(`/config/param-datasets/${id}`);
  await mutateParamDatasets(projectId);
}

/** CSV / JSON 文本 → 列 + 行预览。只解析不落库，用户确认后再走 update 保存。 */
export async function parseParamData(format: "csv" | "json", text: string) {
  const res = (await api.post("/config/param-datasets/parse", { format, text })) as {
    code: number;
    message: string;
    data: { columns: ParamColumn[]; rows: ParamRow[]; notes: string[] };
  };
  return res.data;
}

/** SQL 取数预览。后端只放行 SELECT / WITH，被守卫拒掉时以 data.error 回（不是抛错）。 */
export async function previewParamSql(data: {
  db_conn_id: number;
  sql: string;
  limit?: number;
}) {
  const res = (await api.post("/config/param-datasets/preview-sql", data)) as {
    code: number;
    message: string;
    data: { columns: ParamColumn[]; rows: ParamRow[]; error: string };
  };
  return res.data;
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
      /** 实际连上的库名；库名留空时是探测用的默认库 */
      database?: string | null;
      /** 验证范围或本机环境提示，不是失败原因，需与 message 分开展示 */
      note?: string | null;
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
  /** 本机录制会话才有：local=浏览器在用户自己电脑上；server=浏览器在后端机器上。 */
  origin?: "local" | "server";
}

/** 本机录制作业单：会话 + 一次性回传 token 已经内嵌在两个客户端脚本里。 */
export interface LocalRecordingSession extends BrowserRecordingInfo {
  /** 客户端脚本回传的目标地址（由页面 Origin 推导，用户机器一定能访问到）。 */
  upload_url: string;
  /** 客户端要装的 playwright 版本 —— 与服务端一致，避免 codegen 产物形态漂移。 */
  playwright_version: string;
  expires_at: string | null;
  /** Windows 客户端脚本（落盘必须带 UTF-8 BOM，见下方 downloadClientScript）。 */
  powershell: string;
  /** macOS / Linux 客户端脚本。 */
  shell: string;
}

/** 后端统一信封里 code != 200 不会被 axios 拦截器 reject，必须自己查，否则会拿到 undefined。 */
function unwrap<T>(res: { code: number; message: string; data: T }): T {
  if (res.code !== 200) throw new Error(res.message || "请求失败");
  return res.data;
}

/** 服务端环境能不能开出一个「人看得见的」浏览器 —— 录制弹窗默认模式的唯一依据。
 *  纯环境判断（看 DISPLAY/桌面 + playwright 内核目录），不起进程，弹窗打开时调一次就够。 */
export interface RecorderCapabilities {
  server_recording: boolean;
  /** 判定理由，真假两种情况都有值；为 false 时必须展示给用户，否则会以为功能坏了。 */
  reason: string;
}

export async function fetchRecorderCapabilities(): Promise<RecorderCapabilities> {
  const res = (await api.get("/design/recordings/capabilities")) as {
    code: number;
    message: string;
    data: RecorderCapabilities;
  };
  return unwrap(res);
}

export async function startBrowserRecording(data: {
  project_id: number;
  name: string;
  url: string;
  /** ""=Playwright 自带 Chromium；"chrome"/"msedge"=驱动本机已装发行版。 */
  browser_channel?: string;
}): Promise<BrowserRecordingInfo> {
  const res = (await api.post("/design/recordings/start", data)) as {
    code: number;
    message: string;
    data: BrowserRecordingInfo;
  };
  return unwrap(res);
}

/** 开一个本机录制会话：浏览器开在用户自己电脑上，服务器只等脚本回传。
 *  服务器一侧不需要任何浏览器依赖（Xvfb / noVNC 都不用），这也是它优先于服务器录制的原因。 */
export async function startLocalRecording(data: {
  project_id: number;
  name: string;
  url: string;
}): Promise<LocalRecordingSession> {
  const res = (await api.post("/design/recordings/local", data)) as {
    code: number;
    message: string;
    data: LocalRecordingSession;
  };
  return unwrap(res);
}

/** 把客户端脚本存成文件。
 *
 *  `.ps1` **必须带 UTF-8 BOM**：Windows PowerShell 5.1 对没有 BOM 的文件按系统 ANSI
 *  代码页解码，脚本里的中文注释被按 GBK 拆开后会漏出 ASCII 引号，直接报「字符串缺少
 *  终止符」——脚本还没跑就死了。`.sh` 反过来不能带 BOM：BOM 会被当成 shebang 前的
 *  垃圾字节，`#!/usr/bin/env bash` 就不生效了。 */
export function downloadClientScript(kind: "powershell" | "shell", content: string, id: string) {
  const isPs = kind === "powershell";
  const blob = new Blob([isPs ? `\ufeff${content}` : content], {
    type: "text/plain;charset=utf-8",
  });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `prism-record-${id.slice(0, 8)}.${isPs ? "ps1" : "sh"}`;
  a.click();
  URL.revokeObjectURL(a.href);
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

/** 停止录制：后端把 codegen 脚本解析成 UI 步骤并建用例。
 *  warnings 是「这几行没转成步骤」的逐条说明（如文件上传、iframe），必须给用户看见，
 *  否则录制结果看起来是完整的、实际少了几步。 */
export interface StopRecordingResult {
  case_id: number;
  script_id: number;
  script: string;
  /** 解析出的步骤数；为 0 表示执行时会直接跑整段脚本。 */
  step_count: number;
  warnings: string[];
}

export async function stopBrowserRecording(id: string): Promise<StopRecordingResult> {
  const res = (await api.post(`/design/recordings/${id}/stop`, {})) as {
    code: number;
    message: string;
    data: StopRecordingResult;
  };
  const data = unwrap(res);
  await mutate((key) => typeof key === "string" && key.startsWith("/design/cases"));
  return data;
}

/** 导入浏览器自带录制器（Chrome/Edge DevTools → 录制器）导出的 JSON，直接生成 UI 用例。
 *
 *  与另外两条录制路的产物、返回结构完全一致（同一段 pytest 脚本、同一套解析结果），
 *  区别只在「录制器是谁」：这条路用户机器上什么都不用装，也不需要服务端有图形环境。
 *  warnings 会把转换阶段（哪几步没导进来）和解析阶段（哪几行没成步骤）一起带回来。 */
export async function importRecorderJson(data: {
  project_id: number;
  /** 留空则用录制文件里的 title 当用例名。 */
  name?: string;
  recorder_json: string;
}): Promise<StopRecordingResult> {
  const res = (await api.post("/design/recordings/import", data)) as {
    code: number;
    message: string;
    data: StopRecordingResult;
  };
  const result = unwrap(res);
  await mutate((key) => typeof key === "string" && key.startsWith("/design/cases"));
  return result;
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
  // HTML 报告（§3.14）。后端给的是可直接打开的 URL，前端不拼路径。
  // kind: "xhtml" = 执行期由 pytest-xhtml 产出的真报告；"builtin" = 平台自绘兜底页
  // （本次执行没走 pytest：workers 大于 1 / 未装 pytest / 未装插件）。
  report_html?: string | null;
  report_html_kind?: string | null;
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
      report_html?: string | null;
      report_html_kind?: string | null;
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

/** 执行进度事件。四种 event 的字段是后端三个 publish 点的并集，所以除 event 外全可选。 */
export interface ExecStreamEvent {
  /** accepted=已建记录待开跑（本端点自己发的）｜started=计划就绪｜step=一条用例出结果｜done=收尾 */
  event: "accepted" | "started" | "step" | "done" | string;
  record_id?: number;
  total?: number;
  /** step：已完成的执行项序号（从 1 起，参数化后一条用例摊成 N 项就是 N） */
  index?: number;
  passed?: number;
  failed?: number;
  skipped?: number;
  status?: string;
  duration_ms?: number;
  /** 计划期提示（参数化展开 / 数据集截断 / 夹具装载） */
  notes?: string[];
  /** step 携带的单条用例结果，形状同执行结果里的 results[] 元素 */
  case?: { name?: string; status?: string; error?: string; duration_ms?: number };
  /** done 且执行整体崩了才有 */
  error?: string;
  report_html?: string | null;
  report_html_kind?: string | null;
}

/**
 * 订阅执行记录的实时日志流。
 *
 * **为什么不用 `EventSource`**：它不能带自定义请求头，而本平台的 JWT 在
 * `localStorage.atp_token` 里、后端 `/execution/records/{id}/stream` 走的是标准
 * `Authorization: Bearer`。用 EventSource 就只能把令牌塞进 query string，那会把它写进
 * 每一层访问日志。`fetch` + `ReadableStream` 能正常带头，代价只是自己按 `\n\n` 切帧。
 *
 * **一帧可能被拆到两个 chunk**：TCP 不保证边界对齐，所以必须留缓冲区，不能对每个 chunk
 * 单独 `JSON.parse`。这类 bug 只在网络慢或响应大时才现形。
 *
 * 历史：这个订阅在 2026-08-16 曾被判定"无效"并整段删掉，因为当时唯一的执行入口
 * `POST /execution/run` 是同步的——等它返回时活已经干完，连上来只能看到一帧 done。
 * 现在配套的 `POST /execution/run-async` 会先回 record_id 再开跑，这条流才真的有内容。
 */
export async function streamExecRecord(
  recordId: number,
  onEvent: (evt: ExecStreamEvent) => void,
  signal?: AbortSignal
): Promise<void> {
  const token = typeof window !== "undefined" ? localStorage.getItem("atp_token") : null;
  const res = await fetch(`/api/v1/execution/records/${recordId}/stream`, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
    signal,
    cache: "no-store",
  });
  if (!res.ok || !res.body) {
    throw new Error(`实时日志连接失败（HTTP ${res.status}）`);
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });

      // SSE 以空行分帧。最后一段可能是半帧，留在缓冲区里等下一个 chunk。
      const frames = buffer.split("\n\n");
      buffer = frames.pop() ?? "";
      for (const frame of frames) {
        const line = frame.split("\n").find((l) => l.startsWith("data:"));
        if (!line) continue;
        try {
          onEvent(JSON.parse(line.slice(5).trim()) as ExecStreamEvent);
        } catch {
          // 单帧坏了不该掀翻整条流：后面的帧仍然有价值
        }
      }
    }
  } finally {
    // 组件卸载/用户关窗时通知后端可以收订阅，否则总线上会挂着没人读的队列
    reader.cancel().catch(() => {});
  }
}

/**
 * 开始执行但**不等结果**：立刻拿到 record_id，用它去连实时日志。
 *
 * 与 `runTests` 的分工：那个是同步的（等整场跑完才返回，CI 与"直接看结果"的路径在用），
 * 这个只负责把活派下去。两个端点在后端共用同一套执行实现，结果不会分叉。
 */
export async function runTestsAsync(data: {
  name?: string;
  case_ids?: number[];
  suite_id?: number;
  env_id?: number;
  workers?: number;
}) {
  const res = (await api.post("/execution/run-async", data)) as {
    code: number;
    data: { record_id: number; total: number; status: string };
  };
  return res.data;
}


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
  /** 这一轮真正跑起来的技能名（没跑技能则为 null；跑了但崩了也有名字）。 */
  skill: string | null;
  /** 技能原始输出的字数。有它才能区分"回答里有多少是技能实打实产出的"。 */
  skill_chars: number;
  /** 技能中途失败的原因（跑完没报错则为 null）。非空时上面那些字是**残缺**的。 */
  skill_error: string | null;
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

// ==================== 定时任务 ====================
export interface ScheduleTaskItem {
  id: number;
  project_id: number;
  name: string;
  /** interval（每隔随机分钟）/ daily（每天定点 + 随机浮动） */
  mode: string;
  min_minutes: number;
  max_minutes: number;
  /** "HH:mm"，服务器本地墙上时间 */
  daily_time: string;
  jitter_max_minutes: number;
  /** cases（勾选用例）/ suite（整个套件） */
  target_type: string;
  case_ids: number[];
  suite_id: number | null;
  env_id: number | null;
  /** 勾选顺序即执行顺序：edge / chrome / none（不启动本地浏览器） */
  browsers: string[];
  workers: number;
  enabled: boolean;
  /** ISO 串（UTC，带偏移量），页面上用 toLocaleString 转本地显示 */
  next_run_at: string | null;
  last_run_at: string | null;
  last_record_id: number | null;
  last_status: string | null;
  last_error: string | null;
  created_at: string | null;
}

export function useSchedules(projectId: number | null) {
  return useApi<ScheduleTaskItem[]>(
    projectId ? `/schedules?project_id=${projectId}` : null
  );
}

export async function createSchedule(data: Record<string, unknown> & { project_id: number }) {
  await api.post("/schedules", data);
  await mutate(`/schedules?project_id=${data.project_id}`);
}

export async function updateSchedule(
  projectId: number,
  id: number,
  data: Record<string, unknown>
) {
  await api.put(`/schedules/${id}`, data);
  await mutate(`/schedules?project_id=${projectId}`);
}

export async function deleteSchedule(projectId: number, id: number) {
  await api.delete(`/schedules/${id}`);
  await mutate(`/schedules?project_id=${projectId}`);
}

/** 立刻按当前配置跑一遍（多浏览器则串行跑多遍）。不会改动排好的下次执行时间。 */
export async function runScheduleNow(projectId: number, id: number) {
  const res = await api.post(`/schedules/${id}/run-now`, {});
  await mutate(`/schedules?project_id=${projectId}`);
  return res as unknown as { message: string };
}

// ==================== 报告管理 ====================
export interface ReportItem {
  id: number;
  record_id: number;
  /** 对应的执行记录是否还在。false = 孤儿报告，磁盘产物已随记录一起被删，点开必然 404。 */
  record_exists?: boolean;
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
  /** 源：执行期真结果 vs 按日志重建 */
  source?: "pytest-results" | "reconstructed-from-logs";
  result_count?: number;
  /** 本机是否有可用 JRE（allure CLI 依赖） */
  java?: boolean;
  /** 是否产出了可打开的 index.html（含非官方降级预览页） */
  html_generated?: boolean;
  /** 是否为真·官方 Allure（false=降级预览页，不冒充） */
  html_official?: boolean;
  html_reason?: string;
  html_url?: string | null;
}

export async function generateAllure(recordId: number) {
  const res = (await api.post("/reports/allure", {
    record_id: recordId,
  })) as {
    code: number;
    message: string;
    data: { id: number; summary: Record<string, unknown>; allure: AllureInfo };
  };
  await mutate("/reports");
  // 把后端那句据实分档的 message 一并带出（官方/预览/真结果/重建都在里头）
  return { ...res.data, message: res.message };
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

/** 报告下载回执：文件名 + 截图三态计数（打包时才有意义）。 */
export interface ReportDownloadResult {
  filename: string;
  /** 随包本地化的截图张数 */
  shotsCopied: number;
  /** 未能随包带走的截图处数（文件已不在磁盘，或引用越界被拒） */
  shotsMissing: number;
  /** 包内入口文件（allure 为 index.html；没有则空串） */
  entry: string;
}

/** blob → 触发浏览器保存。revoke 必须在 click 之后（撤早了下载会是空文件）。 */
function saveBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

/** 下载报告：mode="file" 取报告本体，mode="package" 取离线 zip（§3.14）。
 *
 * **刻意走 fetch 而不是 api（axios）**，两个原因：
 * 1. 响应拦截器统一 `return response.data`，自定义响应头（截图三态计数）就没了；
 * 2. `responseType: "blob"` 下失败响应体也是 Blob，`apiErrorMessage` 只能拿到「未知错误」，
 *    而报告下不下来的原因（该重跑还是该重画）恰恰全写在后端那句 message 里。
 * 同源（Next 把 /api 代理到后端）所以自定义头直接读得到，不需要 CORS 暴露头。
 */
export async function downloadReport(
  id: number,
  mode: "file" | "package" = "file",
): Promise<ReportDownloadResult> {
  const token =
    typeof window === "undefined" ? null : localStorage.getItem("atp_token");
  const res = await fetch(
    `/api/v1/reports/${id}/${mode === "package" ? "package" : "download"}`,
    { headers: token ? { Authorization: `Bearer ${token}` } : undefined },
  );

  if (!res.ok) {
    let message = `下载失败（HTTP ${res.status}）`;
    try {
      const body = (await res.json()) as { message?: unknown; detail?: unknown };
      for (const candidate of [body?.message, body?.detail]) {
        if (typeof candidate === "string" && candidate.trim()) {
          message = candidate;
          break;
        }
      }
    } catch {
      // 不是 JSON（例如代理层的 HTML 错误页）就保留 HTTP 状态那句
    }
    throw new Error(message);
  }

  const fallback = `prism-report-${id}.${mode === "package" ? "zip" : "html"}`;
  const disposition = res.headers.get("content-disposition");
  const matched = disposition ? /filename="?([^";]+)"?/i.exec(disposition) : null;
  const filename = matched ? matched[1].trim() : fallback;
  saveBlob(await res.blob(), filename);
  return {
    filename,
    shotsCopied: Number(res.headers.get("x-prism-shots-copied") ?? 0),
    shotsMissing: Number(res.headers.get("x-prism-shots-missing") ?? 0),
    entry: res.headers.get("x-prism-package-entry") ?? "",
  };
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
  // 引擎与加压真相：concurrency 报的是**真起来的**并发，configured_users 才是配置值；
  // ramp_incomplete=true 说明 users/spawn_rate 比持续时间还长，这次压根没到满并发。
  engine?: string;
  engine_note?: string;
  configured_users?: number;
  spawn_rate?: number;
  ramp_sec?: number;
  ramp_incomplete?: boolean;
  // 逐秒时序（RPS/响应时间/错误/并发），性能报告画时序图用；历史记录可能没有（早于采集）
  timeline?: { sec: number; rps: number; avg_rt_ms: number; errors: number; users: number }[];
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

export async function runPerf(groupId: number, envId?: number, durationSec?: number) {
  // 压测是一个阻塞请求，全局 30s 的 axios 超时正好卡在界面允许的最大时长上：
  // 5s 的压测实测墙钟 8.2s（locust 子进程要起、指标要汇总），配到 30s 必然超过 30s
  // ——后端其实跑完并存了结果，界面却弹"请求超时"，压测历史也不刷新。
  // 这里按本次时长算超时：happy path 是 duration+几秒；locust 子进程挂掉时后端会
  // 等它超时（duration+60）再降级 httpx 重跑一遍（再 duration），所以留 2×+60 的余量。
  const clamped = Math.min(Math.max(durationSec ?? 30, 1), 30); // 与后端 clamp 同口径
  const res = (await api.post(
    "/perf/run",
    { group_id: groupId, env_id: envId },
    { timeout: (clamped * 2 + 60) * 1000 }
  )) as {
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

/** 生成一次压测结果的 HTML 报告（汇总卡片 + 逐秒时序图），返回可打开的 URL。
 * 随时可重画：读的是后端存的 metrics JSON（含 timeline），不依赖执行期。 */
export async function generatePerfReport(resultId: number) {
  const res = (await api.post(`/perf/results/${resultId}/report`, {})) as {
    data: { result_id: number; report_url: string };
  };
  return res.data;
}

// ==================== 知识库 ====================
/** 索引健康度：切片的向量来源分布 + 是否需要重新向量化（后端 summarize_index 的投影）。 */
export interface KBIndexHealth {
  chunk_count: number;
  current_count: number;
  stale_count: number;
  dims: number[];
  sources: string[];
  mixed: boolean;
  needs_revectorize: boolean;
  /** 人话告警：半迁移 / 全部失效 / 通道解析失败，空串表示索引干净。 */
  warning: string;
  provider_tag: string | null;
  provider_dim: number | null;
  provider_label: string;
  provider_error: string | null;
}

export interface KnowledgeBaseItem {
  id: number;
  name: string;
  description: string | null;
  embedding_model: string;
  /** 向量化走哪条大模型配置；null = 内置 local-hash（256 维离线）。 */
  embedding_llm_config_id: number | null;
  embedding_dim: number | null;
  doc_count: number;
  chunk_count: number;
  index: KBIndexHealth;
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

/** 检索附带的索引状态：跳过了多少条老维度切片。命中变少与索引半迁移必须区分开。 */
export interface KBSearchMeta {
  provider: string;
  query_dim: number;
  scanned: number;
  stale_count: number;
  warning: string;
}

export function useKnowledgeBases() {
  return useApi<KnowledgeBaseItem[]>("/knowledge/bases");
}

export async function createKnowledgeBase(data: {
  name: string;
  description?: string;
  embedding_model?: string;
  embedding_llm_config_id?: number | null;
}) {
  await api.post("/knowledge/bases", data);
  await mutate("/knowledge/bases");
}

/** 编辑知识库。改了向量通道时返回 needs_revectorize=true（老切片全部失效）。 */
export async function updateKnowledgeBase(
  id: number,
  data: {
    name?: string;
    description?: string | null;
    embedding_model?: string;
    embedding_llm_config_id?: number | null;
  }
) {
  const res = (await api.patch(`/knowledge/bases/${id}`, data)) as {
    code: number;
    data: { id: number; provider: string; needs_revectorize: boolean; index: KBIndexHealth };
  };
  await mutate("/knowledge/bases");
  return res.data;
}

/** 用当前向量通道重算整库向量（换模型后的唯一补救手段，后端 all-or-nothing）。 */
export async function revectorizeKnowledgeBase(id: number) {
  const res = (await api.post(`/knowledge/bases/${id}/revectorize`, {})) as {
    code: number;
    message: string;
    data: {
      chunk_count: number;
      recovered_docs: number;
      dim: number | null;
      provider: string;
      index: KBIndexHealth;
    };
  };
  await mutate("/knowledge/bases");
  await mutate(`/knowledge/bases/${id}/documents`);
  return res.data;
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
  // 返回值不能丢：后端 `extract_text` 在 pypdf/python-docx 没装时**降级为 UTF-8 直读**，
  // 并把这件事写进 `notes`（`parser` 同时为 null）。以前这里 `await api.post(...)` 不接
  // 返回值，那句唯一的「这份文档可能是乱码」就停在 HTTP 响应里没人看——文档行照样显示
  // 绿色「已向量化」，检索出来的却是二进制噪声。
  //
  // 只解一层：`api` 的响应拦截器已经 `return response.data`，所以这里拿到的就是信封
  // `{code, message, data}`，再写 `res.data.data` 会永远是 undefined——类型断言会把这个
  // 多余的一跳藏起来（tsc 照样过），只有真跑一遍界面才看得见提示条不出来。
  const res = (await api.post(`/knowledge/bases/${kbId}/documents`, form, {
    headers: { "Content-Type": "multipart/form-data" },
  })) as {
    code: number;
    data?: {
      id?: number;
      chunk_count?: number;
      parser?: string | null;
      notes?: string | null;
      provider?: string;
    };
  };
  await mutate(`/knowledge/bases/${kbId}/documents`);
  await mutate("/knowledge/bases");
  return res.data ?? {};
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
  })) as { code: number; data: KBSearchHit[]; meta?: KBSearchMeta };
  // 连 meta 一起回：只看 hits 的话，"索引半迁移导致少命中"和"库里真没这内容"长得一样
  return { hits: res.data, meta: res.meta };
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
  /** 本地已安装的 commit。版本基线用 sha 而不是 version —— version 字段后端从来没写过。 */
  commit_sha?: string | null;
  /** 最近一次检查到的远端 commit。 */
  remote_sha?: string | null;
  /** null = 从未检查过。 */
  last_checked_at?: string | null;
  /** 后端现算：两个 sha 都有值且不相等。任一为空都是 false（判不出来 ≠ 有新版本）。 */
  update_available?: boolean;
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

export interface SkillUpdateCheckItem {
  id: number;
  name: string;
  source_url: string;
  local_sha: string | null;
  remote_sha: string | null;
  update_available: boolean;
  checked_at: string | null;
  /** 探测失败原因（已是中文，与导入失败共用同一套分类）。 */
  error: string | null;
}

export interface SkillUpdateCheckResult {
  checked: number;
  /** 探测的仓库数，可能远小于 checked：一个仓库能装多个技能。 */
  repos: number;
  outdated: number;
  failed: number;
  items: SkillUpdateCheckItem[];
}

/** 检查远端是否有新版本。后端按仓库去重探测，本地导入的技能自动跳过。 */
export async function checkSkillUpdates(ids?: number[]) {
  const res = (await api.post("/skills/check-updates", {
    skill_ids: ids ?? null,
  })) as { code: number; message: string; data: SkillUpdateCheckResult };
  await mutate("/skills");
  return res.data;
}

/** 更新到远端最新版本。会重装整个仓库，故连带同仓库其它技能——响应里的 also_reinstalled 要展示。 */
export async function updateSkill(id: number) {
  const res = (await api.post(`/skills/${id}/update`, {})) as {
    code: number;
    message: string;
    data: {
      id: number;
      name: string;
      from: string | null;
      to: string | null;
      updated: boolean;
      also_reinstalled: string[];
      status: string;
      status_reason: string | null;
    };
  };
  await mutate("/skills");
  return res;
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
  /** 磁盘上还找得到源文件吗——删除确认框据此决定要不要问「源文件一起删」 */
  file_exists: boolean;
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

/**
 * 删除产物。`deleteFile` 决定磁盘上的源文件是删还是留——**必填**，不给默认值：
 * 这是个不可撤销的选择，让调用方漏掉参数就静默按"删"处理，等于把确认框问的那句话
 * 又悄悄替人答了一遍。
 *
 * 返回后端给的三个事实位，调用方据此说清"到底发生了什么"（源文件被留下了，
 * 还是本来就已经不在磁盘上）。
 */
export async function deleteSkillArtifact(id: number, deleteFile: boolean) {
  const res = (await api.delete(
    `/skills/artifacts/${id}?delete_file=${deleteFile}`
  )) as {
    code: number;
    message: string;
    data: { id: number; file_deleted: boolean; file_kept: boolean; file_missing: boolean };
  };
  await mutate("/skills/artifacts");
  return res;
}

/** 下载产物：用 axios 取 blob，触发浏览器保存。 */
export async function downloadSkillArtifact(id: number, filename: string) {
  const blob = (await api.get(`/skills/artifacts/${id}/download`, {
    responseType: "blob",
  })) as unknown as Blob;
  saveBlob(blob, filename);
}

// ==================== 站内通知（右上角铃铛） ====================

export interface NotificationItem {
  id: number;
  /** execution（执行完成）| ai_chat（AI 生成终态） */
  category: "execution" | "ai_chat";
  level: "success" | "failure";
  title: string;
  body: string | null;
  /** execution_records.id 或 chat_sessions.id，用于点击跳转；可能为空 */
  source_id: number | null;
  /**
   * true = **当初有源、现在没了**（记录被删，或 SQLite 把它的 id 让给了新记录）。
   * 与 `source_id === null`（从来就没有源）是两件事：只有前者该在行尾写明「已删除」。
   * 后端在读的时候算，见 `services/inbox.resolve_dead_sources`。
   */
  source_deleted: boolean;
  /** null = 未读 */
  read_at: string | null;
  created_at: string | null;
}

export interface NotificationFeed {
  items: NotificationItem[];
  /** 未读总数（统计全部未读，不只是 items 这一页内的） */
  unread: number;
}

/**
 * 铃铛的 SWR key。抽成常量是因为 `useApi` 与下面的 `mutate` 必须用**同一个字面量**
 * ——两处各写一遍时，改了 limit 只改一处就会 mutate 不到实际在用的那份缓存。
 *
 * limit=10 与后端 `inbox.RETENTION_PER_USER` 是同一个数（业务定的"铃铛最多保存显示十条"）。
 * 后端那边 limit 的默认值也取自同一常量，所以真正定这个数的地方只有一处；
 * 这里写死是因为 SWR key 必须是字面量，改的时候两边一起改。
 */
export const NOTIFY_KEY = "/notifications?limit=10";

/**
 * 铃铛列表 + 未读数。20 秒一轮。
 *
 * 刻意不上 SSE：执行跑完与 AI 生成结束都是分钟量级的事，铃铛晚 20 秒亮起完全可接受，
 * 而多一条长连接要连带处理鉴权、重连、多标签页去重。轮询间隔比 `useChatSessions`
 * 的 3 秒宽得多，因为这是全站每页都挂着的请求。
 */
export function useNotifications() {
  return useApi<NotificationFeed>(NOTIFY_KEY, { refreshInterval: 20000 });
}

/** 标记一条已读，并立刻刷新铃铛（不等下一轮轮询，否则红点会赖着不走）。 */
export async function markNotificationRead(id: number) {
  await api.post(`/notifications/${id}/read`);
  await mutate(NOTIFY_KEY);
}

/**
 * 全部已读，返回这次真正标掉的条数。
 *
 * 返回 0 是正常的，不是失败：20 秒的轮询窗口里，另一个标签页或另一次点击可能已经
 * 把未读清空了。调用方据此别弹"标记失败"。
 */
export async function markAllNotificationsRead(): Promise<number> {
  const res = (await api.post("/notifications/read-all")) as {
    code: number;
    message: string;
    data: { updated: number };
  };
  await mutate(NOTIFY_KEY);
  return res.data?.updated ?? 0;
}
