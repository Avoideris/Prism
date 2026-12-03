// 项目配置：项目 / 环境 / 变量 / 参数化 / 数据库连接。
import { mutate } from "swr";
import { useEffect, useState } from "react";
import api from "../api";
import { useApi } from "../swr";
import { Environment, Project } from "./types";
import { createElement } from "./design";

// ==================== 项目 ====================
export function useProjects() {
  return useApi<Project[]>("/projects");
}

/** 新建项目。
 *  `department_id` 只有**超管**能显式指定；普通用户带了会被后端 403，所以调用方
 *  （项目列表页）仅在 `user.is_superuser` 为真时才把这个字段放进 body。
 *  不传时后端自动继承创建者部门。 */
export async function createProject(data: {
  name: string;
  description?: string;
  department_id?: number | null;
}) {
  await api.post("/projects", data);
  await mutate("/projects");
}

export async function updateProject(
  id: number,
  data: { name?: string; description?: string; department_id?: number | null }
) {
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

export function createProjectDeleteImpactRequestGuard() {
  let latestRequest = 0;
  return {
    begin: () => ++latestRequest,
    isCurrent: (requestId: number) => requestId === latestRequest,
    invalidate: () => { latestRequest += 1; },
  };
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
  return useApi<Environment[]>(
    projectId ? `/projects/${projectId}/environments` : null,
    { keepPreviousData: false }
  );
}

/** 切换项目后重新选择默认环境，保留用户明确选择的“不指定”。 */
export interface DefaultEnvSelection {
  projectId: number | null;
  id: number | null;
  initialized: boolean;
  manuallySelected: boolean;
}

export function reconcileDefaultEnv(
  selection: DefaultEnvSelection,
  projectId: number | null,
  envs: Environment[] | undefined
): DefaultEnvSelection {
  let next = selection;
  if (selection.projectId !== projectId) {
    next = { projectId, id: null, initialized: false, manuallySelected: false };
  }
  if (projectId === null || envs === undefined) return next;
  if (!next.initialized || (!next.manuallySelected && next.id === null)) {
    return { ...next, id: envs[0]?.id ?? null, initialized: true };
  }
  if (next.id !== null && !envs.some((env) => env.id === next.id)) {
    return {
      ...next,
      id: next.manuallySelected ? null : envs[0]?.id ?? null,
    };
  }
  return next;
}

export function useDefaultEnv(
  projectId: number | null,
  envs: Environment[] | undefined
): [number | null, (id: number | null) => void] {
  const [selection, setSelection] = useState<DefaultEnvSelection>({
    projectId: null,
    id: null,
    initialized: false,
    manuallySelected: false,
  });
  useEffect(() => {
    setSelection((current) => reconcileDefaultEnv(current, projectId, envs));
  }, [projectId, envs]);
  const envId = selection.projectId === projectId ? selection.id : null;
  const setEnvId = (id: number | null) =>
    setSelection({ projectId, id, initialized: true, manuallySelected: true });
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
  /** 展示标题。与「停止」生成后的步骤标题同源（后端两步用同一函数算）。 */
  title: string;
  /** 输入类动作的内容；其余为空串。 */
  value: string;
  /** 定位器的展示名；空串表示这一步没有元素（如 goto）。 */
  locator_label: string;
}

/** 录制会话快照。`starting` / `ready` 才算「浏览器还活着」，其余是已经结束的成因。 */
export interface BrowserRecordingInfo {
  id: string;
  /** 录制归属的项目：录制面板「存为接口元素」时需要知道落到哪个项目的页面下。 */
  project_id?: number;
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
  /** 录制期间抓到的接口（去重）：url + method + 最近状态码。可一键存为接口元素。 */
  apis?: { url: string; method: string; status: number | null }[];
  /** 「这场录制为什么结束了」的原因；进行中为空。后端重启过时也在这里说明，
   *  否则用户会一直看着「正在录制」转圈。 */
  error: string;
  /** false=浏览器在后端机器上开了可见窗口（用户直接操作那个窗口，前端不渲染可交互画布）。 */
  headless?: boolean;
}

/** 起一场录制后的回执。**只有起录时这几个字段**，实时状态要 `fetchBrowserRecording` 拉。 */
export interface StartedRecording {
  id: string;
  status: string;
  /** 录制视口，与画面一起给出：坐标换算的基准，别用渲染尺寸猜。 */
  viewport: { width?: number; height?: number };
  /** 起录时刻（秒级 unix 时间戳）。 */
  started_at: number;
  /** false=浏览器在后端机器上开了可见窗口，前端不渲染可交互画布，改为提示用户去操作那个窗口。 */
  headless?: boolean;
}

/** 后端录制环境的能力位。 */
export interface RecorderCapabilities {
  /** true=后端那台机器能开出可见窗口（有桌面），「在本机弹出真实浏览器窗口」才可行。
   *  容器/无桌面服务器为 false —— 此时勾它必然失败，前端据此把默认值定成不勾。 */
  visible_window: boolean;
}

/** 取录制环境能力：只用来定默认值，判定权在后端（`browser_recorder.can_open_visible_window`）。 */
export async function fetchRecorderCapabilities(): Promise<RecorderCapabilities> {
  const res = (await api.get("/design/recordings/capabilities")) as {
    code: number;
    message: string;
    data: RecorderCapabilities;
  };
  return unwrap(res);
}

/** 起一场录制：浏览器由后端在它自己那台机器上开（headless chromium），
 *  画面经 `fetchRecordingFrame` 取回、输入经 `sendRecordingInput` 送回去。 */
export async function startBrowserRecording(data: {
  project_id: number;
  name: string;
  url: string;
  /** true=在后端所在机器上弹一个可见浏览器窗口，用户直接操作它（本地桌面部署 = 自己的屏幕）。
   *  省略时后端取全局 RECORDER_HEADLESS（默认 headless）。 */
  headless?: boolean;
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

/** 取一帧画面。走 fetch 而非 axios：
 *  1. 拦截器会吞掉 X-Frame-Seq 响应头（下一拍的 since，少了就一直从 0 取）；
 *  2. 204 走 axios 会进成功分支且 data 为空串，与"拿不到帧"混在一起（对轮询含义相反）。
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

/** 一场仍在进行的录制（起录弹窗列表用）。字段与后端 `GET /design/recordings` 的 `items[i]` 对应。 */
export interface ActiveRecording {
  id: string;
  project_id: number;
  name: string;
  url: string;
  current_url: string;
  status: string;
  /** 起录时刻（秒级 unix 时间戳）。 */
  started_at: number;
  /** 已录时长（秒）。 */
  duration_seconds: number;
  headless?: boolean;
}

/** 当前仍在进行的录制清单 + 并发上限。撞到上限时弹窗据此列出「谁在占着」并逐条停。 */
export async function listActiveRecordings(): Promise<{ items: ActiveRecording[]; limit: number }> {
  const res = (await api.get("/design/recordings")) as {
    code: number;
    message: string;
    data: { items: ActiveRecording[]; limit: number };
  };
  return unwrap(res);
}

/** 丢弃一场录制：杀进程、释放浏览器，**不生成用例**。用于起录弹窗清名额、或全屏页主动关闭。
 *  幂等——进程已不在也回成功。 */
export async function abortRecording(id: string): Promise<void> {
  await api.delete(`/design/recordings/${id}`);
}
