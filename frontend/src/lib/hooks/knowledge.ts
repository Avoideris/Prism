// 从 lib/hooks.ts 拆分（2026-09-06）：知识库。
import { mutate } from "swr";
import api, { getAccessToken } from "../api";
import { useApi, usePagedApi, invalidatePaged } from "../swr";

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

export type KBDocType = "md" | "docx" | "xlsx" | "text" | "pdf";
export type KBIndexStatus = "fresh" | "stale" | "failed";

export interface KBDocumentItem {
  id: number;
  filename: string;
  status: string;
  ingest_error: string | null;
  chunk_count: number;
  /** 文档类型：决定前端用哪个编辑器 / 图标。老文档回填为 md/text。 */
  doc_type: KBDocType;
  /** 编辑器内核：tiptap（md/docx）/ univer（xlsx）/ null（老纯文本只读）。 */
  editor_kind: string | null;
  /** 索引新鲜度：stale/failed 必须在列表显式可见，不能假装「已就绪」。 */
  index_status: KBIndexStatus | null;
  /** 来源：upload（上传）/ created（在线新建）。 */
  source: string | null;
  created_at: string | null;
}

/** 在线编辑读到的结构化正文（content_json 真相源）。 */
export interface KBDocumentAuthoring {
  id: number;
  kb_id: number;
  filename: string;
  doc_type: KBDocType;
  editor_kind: string | null;
  content_json: unknown;
  content_version: number;
  index_status: KBIndexStatus | null;
  status: string;
  chunk_count: number;
}

export interface KBDocumentContent {
  id: number;
  kb_id: number;
  filename: string;
  status: string;
  chunk_count: number;
  content: string;
  source: "file" | "chunks" | "empty";
}

export interface KBSearchHit {
  chunk_id: number;
  doc_id: number;
  seq: number;
  content: string;
  /** 排序分：semantic=余弦 / fulltext=BM25 / hybrid=RRF 融合分（重排生效时=相关性分） */
  score: number;
  doc_name?: string;
  /** 双路原始分，未参与的路为 null（hybrid 才会两条都有） */
  semantic_score?: number | null;
  bm25_score?: number | null;
}

/** 检索附带的索引状态：跳过了多少条老维度切片。命中变少与索引半迁移必须区分开。 */
export interface KBSearchMeta {
  provider: string;
  query_dim: number;
  scanned: number;
  stale_count: number;
  warning: string;
  mode?: string;
  kb_name?: string;
  rerank_applied?: boolean;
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
  await invalidatePaged(`/knowledge/bases/${id}/documents`);
  return res.data;
}

export async function deleteKnowledgeBase(id: number) {
  await api.delete(`/knowledge/bases/${id}`);
  await mutate("/knowledge/bases");
}

export function useKBDocuments(kbId: number | null, page: number, pageSize: number) {
  return usePagedApi<KBDocumentItem>(
    kbId ? `/knowledge/bases/${kbId}/documents` : null,
    page,
    pageSize,
    undefined,
    { keepPreviousData: false, refreshInterval: 5000 }
  );
}

export async function uploadKBDocument(kbId: number, file: File) {
  const form = new FormData();
  form.append("file", file);
  const res = (await api.post(`/knowledge/bases/${kbId}/documents`, form, {
    headers: { "Content-Type": "multipart/form-data" },
    timeout: 0,
  })) as { code: number; data: { id: number; status: "pending" } };
  await invalidatePaged(`/knowledge/bases/${kbId}/documents`);
  await mutate("/knowledge/bases");
  return res.data;
}

/** 上传 .docx 并后端解析成可在线编辑的结构化文档。返回含 notes（丢失的高级排版）。 */
export async function importDocxDocument(kbId: number, file: File) {
  const form = new FormData();
  form.append("file", file);
  const res = (await api.post(
    `/knowledge/bases/${kbId}/documents/import-docx`,
    form,
    { headers: { "Content-Type": "multipart/form-data" } }
  )) as {
    code: number;
    data: {
      id: number;
      kb_id: number;
      filename: string;
      doc_type: KBDocType;
      editor_kind: string | null;
      content_version: number;
      index_status: KBIndexStatus | null;
      chunk_count?: number | null;
      notes?: string | null;
      index_note?: string | null;
    };
  };
  await invalidatePaged(`/knowledge/bases/${kbId}/documents`);
  await mutate("/knowledge/bases");
  return res.data;
}

/** 导出文档为 .docx（content_json → Word，可继续编辑）并触发浏览器下载。 */
export async function exportKBDocumentDocx(docId: number, filename?: string) {
  // 走原生 fetch 而非 api 实例：拦截器会把响应解包成 data，拿不到二进制 blob。
  const resp = await fetch(
    `/api/v1/knowledge/documents/${docId}/export?format=docx`,
    {
      credentials: "include",
      headers: { Authorization: `Bearer ${getAccessToken() ?? ""}` },
    }
  );
  if (!resp.ok) {
    let msg = `导出失败（${resp.status}）`;
    try {
      const body = await resp.json();
      if (body?.message) msg = body.message;
    } catch {
      /* 响应不是 JSON，保留默认文案 */
    }
    throw new Error(msg);
  }
  const blob = await resp.blob();
  // 文件名优先用响应头的 filename*（后端 RFC 5987 编码），回落传入名
  let name = filename || "document.docx";
  const disp = resp.headers.get("Content-Disposition") || "";
  const m = disp.match(/filename\*=UTF-8''([^;]+)/i);
  if (m) {
    try {
      name = decodeURIComponent(m[1]);
    } catch {
      /* 保留回落名 */
    }
  }
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

/** 导入 .xlsx：后端 openpyxl 解析成可编辑表格（content_json）并立即切片。 */
export async function importXlsxDocument(kbId: number, file: File) {
  const form = new FormData();
  form.append("file", file);
  const res = (await api.post(
    `/knowledge/bases/${kbId}/documents/import-xlsx`,
    form,
    { headers: { "Content-Type": "multipart/form-data" } }
  )) as {
    code: number;
    data: {
      id: number;
      kb_id: number;
      filename: string;
      doc_type: KBDocType;
      editor_kind: string | null;
      content_version: number;
      index_status: KBIndexStatus | null;
      chunk_count?: number | null;
      notes?: string | null;
      index_note?: string | null;
    };
  };
  await invalidatePaged(`/knowledge/bases/${kbId}/documents`);
  await mutate("/knowledge/bases");
  return res.data;
}

/** 导出文档为 .xlsx（content_json → Excel）并触发浏览器下载。 */
export async function exportKBDocumentXlsx(docId: number, filename?: string) {
  // 走原生 fetch：拦截器会把响应解包成 data，拿不到二进制 blob。
  const resp = await fetch(
    `/api/v1/knowledge/documents/${docId}/export?format=xlsx`,
    {
      credentials: "include",
      headers: { Authorization: `Bearer ${getAccessToken() ?? ""}` },
    }
  );
  if (!resp.ok) {
    let msg = `导出失败（${resp.status}）`;
    try {
      const body = await resp.json();
      if (body?.message) msg = body.message;
    } catch {
      /* 响应不是 JSON，保留默认文案 */
    }
    throw new Error(msg);
  }
  const blob = await resp.blob();
  let name = filename || "document.xlsx";
  const disp = resp.headers.get("Content-Disposition") || "";
  const m = disp.match(/filename\*=UTF-8''([^;]+)/i);
  if (m) {
    try {
      name = decodeURIComponent(m[1]);
    } catch {
      /* 保留回落名 */
    }
  }
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}



export async function deleteKBDocument(kbId: number, docId: number) {
  await api.delete(`/knowledge/documents/${docId}`);
  await invalidatePaged(`/knowledge/bases/${kbId}/documents`);
  await mutate("/knowledge/bases");
}


export async function getKBDocument(kbId: number, docId: number) {
  const res = (await api.get(`/knowledge/bases/${kbId}/documents/${docId}`)) as {
    code: number;
    data: KBDocumentContent;
  };
  return res.data;
}


export async function updateKBDocument(
  kbId: number,
  docId: number,
  data: { content: string; filename?: string }
) {
  const res = (await api.patch(`/knowledge/bases/${kbId}/documents/${docId}`, data)) as {
    code: number;
    data: {
      id: number;
      kb_id: number;
      filename: string;
      status: string;
      chunk_count: number;
      provider?: string;
      dim?: number | null;
      index?: KBIndexHealth | null;
    };
  };
  await invalidatePaged(`/knowledge/bases/${kbId}/documents`);
  await mutate("/knowledge/bases");
  return res.data;
}

export type KBSearchMode = "hybrid" | "semantic" | "fulltext";

export async function searchKnowledgeBase(
  kbId: number,
  query: string,
  topK = 5,
  mode: KBSearchMode = "hybrid"
) {
  const res = (await api.post(`/knowledge/bases/${kbId}/search`, {
    query,
    top_k: topK,
    mode,
  })) as { code: number; data: KBSearchHit[]; meta?: KBSearchMeta };
  // 连 meta 一起回：只看 hits 的话，"索引半迁移导致少命中"和"库里真没这内容"长得一样
  return { hits: res.data, meta: res.meta };
}


// ==================== 在线创作与编辑 ====================
/** 新建空文档（md/docx/xlsx），返回 id 后前端打开对应编辑器。 */
export async function createKBDocument(
  kbId: number,
  docType: "md" | "docx" | "xlsx",
  title?: string
) {
  const res = (await api.post(`/knowledge/bases/${kbId}/documents/new`, {
    doc_type: docType,
    title: title ?? "",
  })) as {
    code: number;
    data: {
      id: number;
      kb_id: number;
      filename: string;
      doc_type: KBDocType;
      editor_kind: string | null;
      content_version: number;
      index_status: KBIndexStatus | null;
    };
  };
  await invalidatePaged(`/knowledge/bases/${kbId}/documents`);
  await mutate("/knowledge/bases");
  return res.data;
}

/** 读结构化正文（编辑器用）。走 content_json 真相源，不走纯文本拼接。 */
export async function getKBDocumentContent(docId: number) {
  const res = (await api.get(`/knowledge/documents/${docId}/content`)) as {
    code: number;
    data: KBDocumentAuthoring;
  };
  return res.data;
}

/** 保存结构化正文（乐观锁）。base_version 不匹配 → 后端 409，调用方须提示刷新。 */
export async function saveKBDocumentContent(
  docId: number,
  contentJson: unknown,
  baseVersion: number
) {
  const res = (await api.patch(`/knowledge/documents/${docId}/content`, {
    content_json: contentJson,
    base_version: baseVersion,
  })) as {
    code: number;
    data: { id: number; content_version: number; index_status: KBIndexStatus };
  };
  return res.data;
}

/** 从 content_json 重新切片 + 向量化（幂等）。保存后让索引跟上。 */
export async function reindexKBDocument(kbId: number, docId: number) {
  const res = (await api.post(`/knowledge/documents/${docId}/reindex`, {})) as {
    code: number;
    data: {
      id: number;
      kb_id: number;
      chunk_count: number;
      index_status: KBIndexStatus;
      provider?: string;
      dim?: number | null;
      index?: KBIndexHealth | null;
    };
  };
  await invalidatePaged(`/knowledge/bases/${kbId}/documents`);
  await mutate("/knowledge/bases");
  return res.data;
}

