// 测试设计：接口 / 内置函数 / 用例 / 元素 / 套件。
import { mutate } from "swr";
import api from "../api";
import { useApi } from "../swr";
import { ApiItem, TestCaseItem } from "./types";
import type { CaseFolderItem } from "../caseTree";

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

/** 调试请求回声：后端渲染后的真实请求（界面「请求地址/参数」显示的就是它）。
    前端不重算：${字段名} 与内置函数只有后端一份实现，重算必然与后端漂开。 */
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
  /** 未命中的占位符原文。非空表示后端拒发了这次请求（变量/函数名写错）。 */
  unresolved?: string[];
  /** 提取器逐条结果。调试只验不写，用执行器同一份实现。 */
  extractions?: ApiExtractionRow[];
  /** 前置脚本回执（仅当带了 pre_script）。set_vars 是脚本实际交出的名字；
      output 是 print 内容；前置失败时后端不发请求、error 前缀「前置条件执行失败」。 */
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
export function useCases(projectId: number | null, keyword?: string, folderId?: number | null) {
  const params = new URLSearchParams();
  if (projectId) params.set("project_id", String(projectId));
  if (keyword) params.set("keyword", keyword);
  if (folderId !== null && folderId !== undefined) params.set("folder_id", String(folderId));
  const qs = params.toString();
  return useApi<TestCaseItem[]>(projectId ? `/design/cases${qs ? `?${qs}` : ""}` : null);
}

export function useCaseFolders(projectId: number | null) {
  return useApi<CaseFolderItem[]>(projectId ? `/design/case-folders?project_id=${projectId}` : null);
}

export async function createCaseFolder(data: {
  project_id: number; parent_id: number | null; name: string; keywords: string[];
}): Promise<{ id: number; name: string }> {
  const response = await api.post("/design/case-folders", data) as { data: { id: number; name: string } };
  await mutate((key) => typeof key === "string" && key.startsWith("/design/case-folders?"));
  return response.data;
}

export async function updateCaseFolder(id: number, data: {
  name?: string; parent_id?: number | null; keywords?: string[];
}) {
  await api.put(`/design/case-folders/${id}`, data);
  await mutate((key) => typeof key === "string" && key.startsWith("/design/case-folders?"));
}

export async function deleteCaseFolder(id: number) {
  await api.delete(`/design/case-folders/${id}`);
  await mutate((key) => typeof key === "string" && key.startsWith("/design/case-folders?"));
}

export async function createCase(data: {
  project_id: number;
  name: string;
  case_type?: string;
  folder_id?: number | null;
}): Promise<TestCaseItem> {
  const created = await api.post("/design/cases", data) as TestCaseItem;
  await mutate((key) => typeof key === "string" && key.startsWith("/design/cases?"));
  await mutate((key) => typeof key === "string" && key.startsWith("/design/case-folders?"));
  return created;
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
  /** manual = 手写的前置脚本；recording = UI 录制落下的 codegen 存档 */
  source: string;
  created_at: string | null;
}

/**
 * 前置脚本模板列表。默认只取 manual（手写）；UI 录制存档传 recording，全部传 all。
 */
export function useTestScripts(
  projectId: number | null,
  source: "manual" | "recording" | "all" = "manual"
) {
  return useApi<TestScriptItem[]>(
    projectId ? `/design/scripts?project_id=${projectId}&source=${source}` : null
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
  // 沙箱超时 30s（与执行期同口径）。axios 默认也 30s，撞上会被前端先掐断，故放宽到 45s。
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

// ==================== 元素管理 ====================
export interface ElementPageItem {
  id: number;
  project_id: number;
  name: string;
  element_count: number;
}

export interface ApiExtractor {
  name: string;
  jsonpath: string;
}

export interface ApiMatch {
  url_pattern: string;
  method: string;
}

export interface ElementItem {
  id: number;
  page_id: number;
  name: string;
  /** 元素种类：element=普通 UI 定位器；api=抓取接口 */
  element_kind?: string;
  locator_type: string;
  locator_value: string;
  description: string | null;
  api_match?: ApiMatch | null;
  api_extractors?: ApiExtractor[] | null;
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
  element_kind?: string;
  locator_type?: string;
  locator_value?: string;
  description?: string;
  api_match?: ApiMatch | null;
  api_extractors?: ApiExtractor[] | null;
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

