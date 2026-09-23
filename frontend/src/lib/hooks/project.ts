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

/** 后端统一信封里 code != 200 不会被 axios 拦截器 reject，必须自己查，否则会拿到 undefined。 */
function unwrap<T>(res: { code: number; message: string; data: T }): T {
  if (res.code !== 200) throw new Error(res.message || "请求失败");
  return res.data;
}

/** 一场录制里已经发生的操作，字段与后端 `GET /design/recordings/{id}` 的 `steps[i]` 一一对应。 */
export interface RecordedStep {
  /** 动作名（goto / click / fill / press / set_checked / select / hover / scroll / popup）。 */
  action: string;
  /** 展示标题。与「停止」生成后的步骤标题**同源**（后端两步用同一个函数算），
   *  所以面板上的字与落库的字一字不差，用户点完不会发现名字变了。 */
  title: string;
  /** 输入类动作的内容；其余为空串。 */
  value: string;
  /** 定位器的展示名；空串表示这一步没有元素（如 goto）。 */
  locator_label: string;
}

/** 录制会话快照。`starting` / `ready` 才算「浏览器还活着」，其余是已经结束的成因。 */
export interface BrowserRecordingInfo {
  id: string;
  status: "starting" | "ready" | "stopped" | "error";
  duration_seconds: number;
  /** 浏览器当前地址：用户点了链接会跟着变，用来确认「操作真的进去了」。 */
  current_url: string;
  /** 录制视口的像素尺寸。前端等比缩放画面后，坐标要按它换算回录制视口再发回去。 */
  viewport: { width?: number; height?: number };
  /** 最新一帧的序号；也就是下一拍取帧要带的 `since`。 */
  frame_seq: number;
  /** 已收到的动作总数（含没转成步骤的），「还在录」的心跳看它。 */
  actions_total: number;
  /** 已录到的步骤总数（**全量**，不是这一轮的增量）。 */
  step_count: number;
  /** 下一轮该传的 `since`，等于「这一轮之后前端手上的步骤数」。 */
  step_cursor: number;
  /** 自上次 `since` 之后的**新增**步骤。 */
  steps: RecordedStep[];
  /** 采集阶段的告警（如 iframe 里的点击没法定位），与停止后的 warnings 同源。 */
  warnings: string[];
  /** 「这场录制为什么结束了」的原因；进行中为空。后端重启过时也在这里说明，
   *  否则用户会一直看着「正在录制」转圈。 */
  error: string;
}

/** 起一场录制后的回执。**只有起录时这几个字段**，实时状态要 `fetchBrowserRecording` 拉。 */
export interface StartedRecording {
  id: string;
  status: string;
  /** 录制视口，与画面一起给出：坐标换算的基准，别用渲染尺寸猜。 */
  viewport: { width?: number; height?: number };
  /** 起录时刻（秒级 unix 时间戳）。 */
  started_at: number;
}

/** 起一场录制：浏览器由后端在它自己那台机器上开（headless chromium），
 *  画面经 `fetchRecordingFrame` 取回、输入经 `sendRecordingInput` 送回去。 */
export async function startBrowserRecording(data: {
  project_id: number;
  name: string;
  url: string;
}): Promise<StartedRecording> {
  const res = (await api.post("/design/recordings/start", data)) as {
    code: number;
    message: string;
    data: StartedRecording;
  };
  return unwrap(res);
}

/** 拉一次录制状态。`since` 传上一轮拿到的 `step_cursor`，只回增量步骤（游标只增不减）。 */
export async function fetchBrowserRecording(id: string, since = 0): Promise<BrowserRecordingInfo> {
  const res = (await api.get(`/design/recordings/${id}?since=${since}`)) as {
    code: number;
    message: string;
    data: BrowserRecordingInfo;
  };
  return unwrap(res);
}

/** 一帧画面和它对应的序号。`null` 表示这一拍画面没变（后端回 204），不要重画。 */
export interface RecordingFrame {
  seq: number;
  blob: Blob;
}

/** 取一帧画面。
 *
 *  **刻意走 `fetch` 而不是 axios**（与 `_shared.ts::downloadCsv` 同一理由）：
 *  1. 响应拦截器统一 `return response.data`，`X-Frame-Seq` 这个响应头就没了 —— 而它是
 *     下一拍要带的 `since`，少了它就只能一直从 0 取，等于每拍重拉第一帧；
 *  2. `204 No Content` 走 axios 会进成功分支但 data 是空字符串，与「拿不到帧」的失败混在
 *     一起，而这两件事对轮询的含义完全相反（继续轮 vs 收工重开）。
 */
export async function fetchRecordingFrame(
  id: string,
  since: number,
): Promise<RecordingFrame | null> {
  const token = typeof window === "undefined" ? null : localStorage.getItem("atp_token");
  const res = await fetch(`/api/v1/design/recordings/${id}/frame?since=${since}`, {
    headers: token ? { Authorization: `Bearer ${token}` } : undefined,
    cache: "no-store",
  });
  if (res.status === 204) return null;
  if (!res.ok) {
    let message = `取画面失败（HTTP ${res.status}）`;
    try {
      const body = (await res.json()) as { message?: unknown };
      if (typeof body?.message === "string" && body.message.trim()) message = body.message;
    } catch {
      // 不是 JSON（例如代理层的 HTML 错误页）就保留 HTTP 状态那句
    }
    throw new Error(message);
  }
  const seq = Number(res.headers.get("X-Frame-Seq"));
  return { seq: Number.isFinite(seq) ? seq : since, blob: await res.blob() };
}

/** 一个输入事件，字段与后端 `POST /design/recordings/{id}/input` 的白名单一一对应。
 *  这里多给的字段不会报错，但也不会被转发（后端按白名单重新拼装），所以别指望它。 */
export type RecordingInputEvent =
  | {
      type: "mouse";
      action: "move" | "down" | "up" | "wheel";
      x: number;
      y: number;
      button?: "left" | "middle" | "right";
      clickCount?: number;
      /** 滚动量，只在 action=wheel 时有意义。 */
      dx?: number;
      dy?: number;
      mods?: string[];
    }
  | {
      type: "key";
      action: "down" | "up" | "char";
      key?: string;
      code?: string;
      /** Windows 虚拟键码（老 API 只看这个）。 */
      vk?: number;
      text?: string;
      mods?: string[];
    }
  | { type: "text"; text: string };

/** 把一批输入事件发给录制进程，返回真正收下的条数。
 *
 *  `accepted` 可能小于送来的条数（会话刚结束、写队列被挤爆），**不要重试**：输入是实时
 *  信号，补发一批过期坐标只会把点击打到别的元素上。 */
export async function sendRecordingInput(
  id: string,
  events: RecordingInputEvent[],
): Promise<number> {
  const res = (await api.post(`/design/recordings/${id}/input`, { events })) as {
    code: number;
    message: string;
    data: { accepted: number };
  };
  return unwrap(res).accepted;
}

/** 停止录制：后端把已录到的动作生成 pytest 脚本，再把脚本解析成 UI 步骤并建用例。
 *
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
