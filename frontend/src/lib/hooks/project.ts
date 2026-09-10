// 从 lib/hooks.ts 拆分（2026-09-06）：项目配置：项目 / 环境 / 变量 / 参数化 / 数据库连接。
import { mutate } from "swr";
import { useEffect, useRef, useState } from "react";
import api from "../api";
import { useApi } from "../swr";
import { Environment, Project } from "./types";
import { createElement } from "./design";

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

