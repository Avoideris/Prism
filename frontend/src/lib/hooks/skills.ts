// 从 lib/hooks.ts 拆分（2026-09-06）：Skills 市场 + 产物库。
import { mutate } from "swr";
import api from "../api";
import { useApi } from "../swr";
import { saveBlob } from "./_shared";

// ==================== Skills 市场 + 产物库 ====================

/** 回复导出格式选项——与后端 skill_export.EXPORTERS 一一对应。聊天页与技能市场共用。 */
export const EXPORT_FORMAT_OPTIONS = [
  { value: "xlsx", label: "Excel (xlsx)" },
  { value: "docx", label: "Word (docx)" },
  { value: "pdf", label: "PDF (pdf)" },
  { value: "xmind", label: "XMind (xmind)" },
] as const;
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
  /** 该技能实际生效的导出格式（override > manifest 声明 > 全局默认）。 */
  export_formats?: string[];
  /** 技能级覆盖原文：null = 没覆盖（跟随全局默认）；[] = 明确禁用导出。 */
  export_override?: string[] | null;
  input_parameters?: SkillInputParameter[];
}

export function useSkills() {
  return useApi<SkillItem[]>("/skills");
}

export async function importSkillFromGithub(
  url: string,
  description?: string,
  onProgress?: (percent: number) => void,
  name?: string,
) {
  onProgress?.(8);
  // 回传后端 message：clone 失败时里面带着分类后的可操作原因，调用方要展示给用户
  const res = (await api.post("/skills/import/github", { url, description, name: name?.trim() || null })) as {
    code: number;
    message: string;
    data: { id: number; name: string; status: string };
  };
  onProgress?.(100);
  await mutate("/skills");
  return res;
}

/** 重命名技能 / 修改描述 / 配置导出格式覆盖。只改库里的元数据，返回后端 message（改名会提示旧引用失效）。 */
export async function renameSkill(
  id: number,
  payload: {
    name?: string;
    description?: string;
    /** null = 清除覆盖跟随全局默认；数组 = 覆盖（[] = 明确禁用导出） */
    export_override?: string[] | null;
    clear_export_override?: boolean;
  },
) {
  const res = (await api.patch(`/skills/${id}`, payload)) as {
    code: number;
    message: string;
    data: { id: number; name: string; description: string | null; export_override: string[] | null };
  };
  await mutate("/skills");
  return res;
}

/** 全局默认导出格式：app_settings 里的 skills.export_default_formats。 */
export function useExportDefaultFormats() {
  return useApi<{ formats: string[] }>("/skills/export-default");
}

export async function saveExportDefaultFormats(formats: string[]) {
  const res = (await api.put("/skills/export-default", { formats })) as {
    code: number;
    message: string;
    data: { formats: string[] };
  };
  await mutate("/skills/export-default");
  await mutate("/skills");
  return res;
}

/** 来源备注（按 GitHub 仓库一条，app_settings 存储）。读：没写过返回空串。 */
export async function getSkillSourceNote(sourceKey: string): Promise<string> {
  const res = (await api.get(
    `/skills/source-note?source_key=${encodeURIComponent(sourceKey)}`
  )) as {
    code: number;
    data: { note: string };
  };
  return res.data.note;
}

/** 来源备注写：空串 = 清空。 */
export async function saveSkillSourceNote(sourceKey: string, note: string) {
  const res = (await api.put("/skills/source-note", {
    source_key: sourceKey,
    note,
  })) as {
    code: number;
    message: string;
  };
  await mutate(`/skills/source-note?source_key=${encodeURIComponent(sourceKey)}`);
  return res;
}

export interface SkillInputParameter {
  name: string;
  type: "string" | "integer" | "number" | "boolean" | "select";
  label: string;
  required: boolean;
  hint?: string;
  pattern?: string;
  options?: string[];
  sensitive?: boolean;
}

export interface SkillRunItem {
  id: number;
  skill_id: number | null;
  session_id: number | null;
  status: "running" | "success" | "failed" | string;
  inputs: string | null;
  output: string | null;
  error: string | null;
  exit_code: number | null;
  duration_ms: number | null;
  created_at: string | null;
  finished_at: string | null;
}

export async function getSkillRuns(limit = 50): Promise<SkillRunItem[]> {
  const res = (await api.get(`/skills/runs?limit=${Math.min(Math.max(limit, 1), 100)}`)) as {
    code: number; data: SkillRunItem[];
  };
  return res.data;
}

export interface SkillArtifactVersion {
  id: number;
  filename: string;
  version_no: number;
  size_bytes: number;
  created_at: string | null;
  file_exists: boolean;
}

export async function getSkillArtifactVersions(id: number): Promise<SkillArtifactVersion[]> {
  const res = (await api.get(`/skills/artifacts/${id}/versions`)) as {
    code: number; data: SkillArtifactVersion[];
  };
  return res.data;
}

export interface SkillArtifactRef {
  id: number;
  filename: string;
  content_type: string | null;
  size_bytes: number;
}

/**
 * 把指定会话的一条助手回复按勾选的格式导出成产物。
 * 可传 message_id 钉死那条回复；省略则后端取最新一条助手消息。
 * 产物落库后同时刷新全局列表与当前会话列表；后者是聊天页卡片的真实数据源。
 */
export async function exportSkillReply(
  skillId: number,
  sessionId: number,
  formats: string[],
  messageId?: number | null,
  template: "standard" | "compact" = "standard",
) {
  const res = (await api.post(`/skills/${skillId}/export-reply`, {
    session_id: sessionId,
    formats,
    template,
    ...(messageId != null ? { message_id: messageId } : {}),
  })) as {
    code: number;
    message: string;
    data: { files: string[]; artifacts: SkillArtifactRef[]; errors: string[] };
  };
  await Promise.all([
    mutate("/skills/artifacts"),
    mutate(`/skills/artifacts?session_id=${sessionId}`),
  ]);
  return res;
}

/** 单个格式的试转换预览数据：bytes 类给 base64，docx 给 HTML 片段。 */
export interface ExportPreviewItem {
  kind: "bytes" | "html";
  /** bytes 类：base64 编码的文件内容 */
  data?: string;
  mime?: string;
  filename: string;
  /** docx 类：后端抽好的段落+表格 HTML，沙箱 iframe srcDoc 渲染 */
  html?: string;
}

/**
 * 导出格式页 / 弹框的富预览：对指定助手回复按格式**试转换但不落库**，
 * 返回各格式的预览数据（xlsx/xmind/pdf 为 base64 字节，docx 为 HTML）。
 * 可传 message_id 钉死那条回复；省略则后端取最新一条。与确认导出走同一套转换器。
 */
export async function fetchExportPreview(
  skillId: number,
  sessionId: number,
  formats: string[],
  messageId?: number | null,
  template: "standard" | "compact" = "standard",
): Promise<{ previews: Record<string, ExportPreviewItem>; errors: string[] }> {
  const res = (await api.post(`/skills/${skillId}/export-preview`, {
    session_id: sessionId,
    formats,
    template,
    ...(messageId != null ? { message_id: messageId } : {}),
  })) as {
    code: number;
    message: string;
    data: { previews: Record<string, ExportPreviewItem>; errors: string[] };
  };
  return { previews: res.data?.previews ?? {}, errors: res.data?.errors ?? [] };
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
  message_id: number | null;
  filename: string;
  size_bytes: number;
  content_type: string | null;
  generation_duration_ms: number | null;
  version_no?: number;
  version_of_id?: number | null;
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
  message_id: number | null;
  filename: string;
  size_bytes: number;
  content_type: string | null;
  generation_duration_ms: number | null;
  version_no?: number;
  version_of_id?: number | null;
  readable: boolean;
  /** 后端按内容判定的预览种类，前端据此选渲染器（比逐处嗅探文件名可靠） */
  kind?: "text" | "image" | "pdf" | "docx" | "xmind" | "binary";
  content?: string; // 文本类产物的内联预览内容
  truncated?: boolean;
  preview_url?: string; // 图片/PDF 类：可直接 <img src> / <embed src>
  content_html?: string; // DOCX：后端抽好的段落+表格 HTML，前端 srcDoc 渲染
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

