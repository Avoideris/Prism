// 从 lib/hooks.ts 拆分（2026-09-06）：知识库。
import { mutate } from "swr";
import api from "../api";
import { useApi } from "../swr";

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
  await mutate(`/knowledge/bases/${kbId}/documents`);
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

