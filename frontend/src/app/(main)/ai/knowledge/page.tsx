"use client";

import { useBulkSelection, BulkToolbar, BulkCheckbox } from "@/components/ui/BulkActions";
import { useCallback, useEffect, useRef, useState } from "react";
import { Plus, Trash2, Pencil, RefreshCw } from "lucide-react";
import {
  PageHeader,
  Button,
  Card,
  Modal,
  Input,
  Field,
  Textarea,
  Select,
  EmptyState,
  SearchInput,
  Segmented,
} from "@/components/ui";
import { apiErrorMessage } from "@/lib/api";
import { success, apiError } from "@/lib/toast";
import {
  useKnowledgeBases,
  useLLMConfigs,
  type KBSearchMode,
  createKnowledgeBase,
  updateKnowledgeBase,
  revectorizeKnowledgeBase,
  deleteKnowledgeBase,
  searchKnowledgeBase,
  type KnowledgeBaseItem,
  type KBSearchHit,
  type KBSearchMeta,
} from "@/lib/hooks";
import { KBDocumentsPanel } from "@/components/kb/KBDocumentsPanel";

import { useDeepLinkParam } from "@/lib/deepLink";
const LOCAL_MODEL = "local-hash";
const DEFAULT_REMOTE_MODEL = "text-embedding-3-small";

type KBForm = {
  name: string;
  description: string;
  embedding_model: string;
  embedding_llm_config_id: number | null;
};

const EMPTY_FORM: KBForm = {
  name: "",
  description: "",
  embedding_model: LOCAL_MODEL,
  embedding_llm_config_id: null,
};

/** 知识库管理 —— hairline 分隔列表(无卡) + 检索测试面板。朱砂点表选中。
 *
 * 本页除了 CRUD，还要把「向量化来源」和「索引是否需要重算」显式摆出来：换了向量模型后
 * 老切片与新查询维度不同，余弦恒为 0 —— 检索会静默零命中，界面上不说就没人能发现。
 */
export default function KnowledgePage() {
  const { data: kbs, isLoading } = useKnowledgeBases();
  const { data: llmConfigs } = useLLMConfigs();
  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState<KnowledgeBaseItem | null>(null);
  const [saving, setSaving] = useState(false);
  const [form, setForm] = useState<KBForm>(EMPTY_FORM);
  const [nameErr, setNameErr] = useState("");
  const [busyKb, setBusyKb] = useState<number | null>(null);
  const busyKbRef = useRef<number | null>(null);

  const [activeKb, setActiveKb] = useState<number | null>(null);
  const activeKbRef = useRef(activeKb); activeKbRef.current = activeKb;
  const searchRequest = useRef(0);
  const [query, setQuery] = useState("");
  const [searching, setSearching] = useState(false);
  const [searchMode, setSearchMode] = useState<KBSearchMode>("hybrid");
  const [hits, setHits] = useState<KBSearchHit[]>([]);
  const [searchMeta, setSearchMeta] = useState<KBSearchMeta | null>(null);
  const [searchError, setSearchError] = useState("");
  const selectKnowledgeBase = useCallback((id: number | null) => {
    if (activeKbRef.current === id) return;
    activeKbRef.current = id;
    searchRequest.current += 1;
    setActiveKb(id);
    setHits([]);
    setSearchMeta(null);
    setSearchError("");
    setSearching(false);
  }, []);
  const deepKb = useDeepLinkParam("kb");
  useEffect(() => {
    if (deepKb == null) return;
    const id = Number(deepKb);
    if (!Number.isFinite(id) || id <= 0) return;
    selectKnowledgeBase(id);
  }, [deepKb, selectKnowledgeBase]);


  // 只有启用中的配置能做向量化（停用的配置后端会直接拒绝，别让它出现在下拉里）
  const embedConfigs = (llmConfigs ?? []).filter((c) => c.enabled);

  function openCreate() {
    setEditing(null);
    setNameErr("");
    setForm(EMPTY_FORM);
    setOpen(true);
  }

  function openEdit(kb: KnowledgeBaseItem) {
    setEditing(kb);
    setNameErr("");
    setForm({
      name: kb.name,
      description: kb.description ?? "",
      embedding_model: kb.embedding_model,
      embedding_llm_config_id: kb.embedding_llm_config_id,
    });
    setOpen(true);
  }

  /** 切换向量化通道时同步模型名：绑远端配置却留着 local-hash 后端会直接 400。 */
  function pickConfig(raw: string) {
    const id = raw === "" ? null : Number(raw);
    setForm((f) => ({
      ...f,
      embedding_llm_config_id: id,
      embedding_model:
        id === null
          ? LOCAL_MODEL
          : f.embedding_model === LOCAL_MODEL || !f.embedding_model
            ? DEFAULT_REMOTE_MODEL
            : f.embedding_model,
    }));
  }

  async function handleSave() {
    if (!form.name.trim()) {
      setNameErr("请输入知识库名称");
      return;
    }
    setSaving(true);
    try {
      if (editing) {
        const res = await updateKnowledgeBase(editing.id, {
          name: form.name,
          description: form.description.trim() || null,
          embedding_model: form.embedding_model || LOCAL_MODEL,
          embedding_llm_config_id: form.embedding_llm_config_id,
        });
        setOpen(false);
        // 改了通道就当场问要不要重算：拖着不重算的这段时间里，检索是静默失效的
        if (res.needs_revectorize && res.index.chunk_count > 0) {
          if (
            confirm(
              `${res.index.warning}\n\n现在就用「${res.provider}」重新向量化这 ${res.index.chunk_count} 条切片吗？`
            )
          ) {
            await handleRevectorize(editing);
          }
        }
      } else {
        await createKnowledgeBase({
          name: form.name,
          description: form.description.trim() || undefined,
          embedding_model: form.embedding_model || LOCAL_MODEL,
          embedding_llm_config_id: form.embedding_llm_config_id,
        });
        setOpen(false);
      }
      setForm(EMPTY_FORM);
      setEditing(null);
    } catch (e) {
      apiError(e, editing ? "保存失败" : "创建失败");
    } finally {
      setSaving(false);
    }
  }

  async function handleRevectorize(kb: KnowledgeBaseItem) {
    if (busyKbRef.current !== null || bulk.busy) return;
    busyKbRef.current = kb.id;
    setBusyKb(kb.id);
    try {
      const res = await revectorizeKnowledgeBase(kb.id);
      const recovered = res.recovered_docs ? `，并补回 ${res.recovered_docs} 份此前失败的文档` : "";
      success(
        `已用「${res.provider}」重算 ${res.chunk_count} 条切片（${res.dim ?? "?"} 维）${recovered}。`
      );
      // 索引换了向量空间，上一次的检索结果不再可比，清掉免得看着像还生效
      if (activeKbRef.current === kb.id) {
        setHits([]);
        setSearchMeta(null);
      }
    } catch (e) {
      apiError(e, "重新向量化失败");
    } finally {
      busyKbRef.current = null;
      setBusyKb(null);
    }
  }

  async function handleDelete(kb: KnowledgeBaseItem) {
    if (!confirm(`删除知识库「${kb.name}」及其全部文档与切片?`)) return;
    try {
      await deleteKnowledgeBase(kb.id);
      if (activeKbRef.current === kb.id) selectKnowledgeBase(null);
    } catch (e) {
      apiError(e, "删除失败");
    }
  }

  async function handleSearch() {
    if (!activeKb || !query.trim()) return;
    const requestId = ++searchRequest.current;
    const requestedKb = activeKb;
    const requestedQuery = query;
    const requestedMode = searchMode;
    setSearching(true);
    setSearchError("");
    try {
      const result = await searchKnowledgeBase(requestedKb, requestedQuery, 5, requestedMode);
      if (searchRequest.current !== requestId) return;
      setHits(result.hits);
      setSearchMeta(result.meta ?? null);
    } catch (e) {
      // 维度不一致会走到这里：后端那句"请先重新向量化"必须落在页面上，不能只弹一下就没
      if (searchRequest.current === requestId) {
        setHits([]);
        setSearchMeta(null);
        setSearchError(apiErrorMessage(e, "检索失败"));
      }
    } finally {
      if (searchRequest.current === requestId) setSearching(false);
    }
  }

  const bulk = useBulkSelection(kbs ?? [], "knowledge-bases");
  async function bulkRevectorize(kb: KnowledgeBaseItem) {
    if (busyKbRef.current !== null) throw new Error("知识库正在重新向量化");
    busyKbRef.current = kb.id; setBusyKb(kb.id);
    try { await revectorizeKnowledgeBase(kb.id); if (activeKbRef.current === kb.id) { setHits([]); setSearchMeta(null); } }
    finally { busyKbRef.current = null; setBusyKb(null); }
  }
  async function bulkDeleteKnowledge(kb: KnowledgeBaseItem) {
    if (busyKbRef.current !== null) throw new Error("知识库正在重新向量化，请稍后删除");
    await deleteKnowledgeBase(kb.id);
    if (activeKbRef.current === kb.id) selectKnowledgeBase(null);
  }
  const active = kbs?.find((k) => k.id === activeKb);

  return (
    <div className="space-y-10">
      <PageHeader
        eyebrow="04 / AI"
        title="知识库管理"
        description="支持文档向量化与语义检索,可在 AI 对话中引用"
        actions={
          <Button onClick={openCreate}>
            <Plus className="h-4 w-4" /> 新建知识库
          </Button>
        }
      />

      <BulkToolbar selection={bulk} actions={[
        { label: "批量重新向量化", confirm: "重新向量化所选知识库？将重算文档切片索引。", eligible: (kb) => busyKb !== kb.id && (kb.embedding_llm_config_id === null || embedConfigs.some((c) => c.id === kb.embedding_llm_config_id)), run: bulkRevectorize },
        { label: "批量删除", danger: true, confirm: "删除所选知识库及其全部文档与切片？此操作不可恢复。", eligible: () => busyKb === null, run: bulkDeleteKnowledge },
      ]} />
      {isLoading ? (
        <div className="py-12 text-center text-body text-muted-foreground">加载中…</div>
      ) : !kbs || kbs.length === 0 ? (
        <EmptyState
          title="暂无知识库,点击右上角新建"
          action={
            <Button onClick={openCreate}>
              <Plus className="h-4 w-4" /> 新建知识库
            </Button>
          }
        />
      ) : (
        <div className="border-y divide-y divide-border">
          {kbs.map((kb) => (
            <div
              key={kb.id}
              role="button"
              tabIndex={0}
              onKeyDown={(event) => { if (event.target === event.currentTarget && (event.key === "Enter" || event.key === " ")) { event.preventDefault(); selectKnowledgeBase(kb.id); } }}
              onClick={() => selectKnowledgeBase(kb.id)}
              className="group flex w-full items-center gap-5 py-5 text-left transition-colors hover:bg-muted/40 sm:gap-6"
            >
              <BulkCheckbox checked={bulk.selected.has(kb.id)} onChange={() => bulk.toggle(kb.id)} label={"选择" + kb.name} disabled={bulk.busy} />
              <span className="eyebrow w-7 shrink-0 sm:w-8">
                {String(kb.id).padStart(2, "0")}
              </span>
              <div className="min-w-0 flex-1">
                <h3 className="text-h3 text-foreground">{kb.name}</h3>
                <p className="mt-0.5 truncate text-small text-muted-foreground">
                  {kb.description || "—"}
                </p>
                <p className="mt-1 text-caption text-faint-foreground">
                  向量来源：{kb.index.provider_label || kb.embedding_model}
                  {kb.embedding_dim ? ` · ${kb.embedding_dim} 维` : ""}
                </p>
                {kb.index.warning ? (
                  <p className="mt-1 text-caption text-warning" data-kb-warning={kb.id}>
                    {kb.index.warning}
                  </p>
                ) : null}
              </div>
              <span className="hidden shrink-0 tnum text-small text-muted-foreground sm:block">
                {kb.doc_count} 文档 · {kb.chunk_count} 切片
              </span>
              {activeKb === kb.id && (
                <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-foreground" />
              )}
              {/* 行本身是 button，内层交互只能用 role=button 的 span（button 不能嵌 button） */}
              {kb.index.needs_revectorize && kb.chunk_count > 0 ? (
                <span
                  role="button"
                  tabIndex={0}
                  onClick={(e) => {
                    e.stopPropagation();
                    handleRevectorize(kb);
                  }}
                  className="shrink-0 text-warning transition-colors hover:text-foreground"
                  aria-label="重新向量化"
                  title="重新向量化"
                >
                  <RefreshCw
                    className={"h-4 w-4" + (busyKb === kb.id ? " animate-spin" : "")}
                  />
                </span>
              ) : null}
              <span
                role="button"
                tabIndex={0}
                onClick={(e) => {
                  e.stopPropagation();
                  openEdit(kb);
                }}
                className="shrink-0 text-faint-foreground transition-colors hover:text-foreground"
                aria-label="编辑"
                title="编辑"
              >
                <Pencil className="h-4 w-4" />
              </span>
              <span
                role="button"
                tabIndex={0}
                onClick={(e) => {
                  e.stopPropagation();
                  handleDelete(kb);
                }}
                className="shrink-0 text-faint-foreground transition-colors hover:text-destructive"
                aria-label="删除"
              >
                <Trash2 className="h-4 w-4" />
              </span>
            </div>
          ))}
        </div>
      )}

      {/* 文档管理 —— 选中知识库后展示：上传/列表/删除，闭合知识库录入环 */}
      {activeKb && <KBDocumentsPanel kbId={activeKb} />}

      {/* 检索测试面板 —— 工具型,保留 Card,非编号 */}
      <Card className="p-5">
        <h2 className="text-h3 text-foreground">
          检索测试
          {active ? (
            <span className="ml-3 text-small font-normal text-muted-foreground">
              当前知识库:{active.name} · {active.index.provider_label || active.embedding_model}
            </span>
          ) : (
            <span className="ml-3 text-small font-normal text-warning">
              (请先在上方选择一个知识库)
            </span>
          )}
        </h2>
        <div className="mt-4">
          <Segmented<KBSearchMode>
            className="w-full max-w-xs"
            value={searchMode}
            onChange={(mode) => { searchRequest.current += 1; setSearchMode(mode); setSearching(false); }}
            options={[
              { value: "hybrid", label: "混合检索" },
              { value: "semantic", label: "语义检索" },
              { value: "fulltext", label: "全文检索" },
            ]}
          />
        </div>
        <div className="mt-3 flex flex-col gap-2 sm:flex-row">
          <SearchInput
            grow
            placeholder="输入查询语句,测试知识库检索命中片段"
            value={query}
            onChange={(e) => { searchRequest.current += 1; setQuery(e.target.value); setSearching(false); }}
            onKeyDown={(e) => e.key === "Enter" && handleSearch()}
            className="h-11 sm:flex-1"
          />
          <Button
            onClick={handleSearch}
            disabled={!activeKb || searching || !query.trim()}
          >
            {searching ? "检索中…" : "检索"}
          </Button>
        </div>
        {searchError ? (
          <p className="mt-4 text-small text-destructive" data-search-error>
            {searchError}
          </p>
        ) : null}
        {searchMeta?.warning ? (
          <p className="mt-4 text-small text-warning" data-search-warning>
            {searchMeta.warning}
          </p>
        ) : null}
        {hits.length > 0 ? (
          <div className="mt-4 space-y-2">
            {searchMeta ? (
              <p className="text-caption text-faint-foreground">
                模式 {searchMeta.mode || "hybrid"}
                {searchMeta.rerank_applied ? " · 已重排" : ""} · 向量来源{" "}
                {searchMeta.provider || "（全文模式不使用向量）"} · 查询 {searchMeta.query_dim} 维 ·
                扫描 {searchMeta.scanned} 条切片
              </p>
            ) : null}
            {hits.map((h) => (
              <div key={h.chunk_id} className="rounded-lg border border-border bg-muted/40 p-3">
                <div className="mb-1 flex items-center justify-between gap-2">
                  <span className="eyebrow">
                    {h.doc_name || `doc#${h.doc_id}`} · 片段#{h.seq}
                  </span>
                  <span className="tnum flex items-center gap-2 text-caption text-muted-foreground">
                    {h.semantic_score != null ? (
                      <span>语义 {h.semantic_score}</span>
                    ) : null}
                    {h.bm25_score != null ? <span>BM25 {h.bm25_score}</span> : null}
                    <span className="font-medium text-foreground">
                      {searchMeta?.mode === "semantic" ? "相似度" : "排序分"} {h.score}
                    </span>
                  </span>
                </div>
                <p className="whitespace-pre-wrap text-small text-muted-foreground">{h.content}</p>
              </div>
            ))}
          </div>
        ) : query && activeKb && !searchError ? (
          <p className="mt-4 text-small text-muted-foreground">无命中片段</p>
        ) : !searchError ? (
          <p className="mt-4 text-small text-faint-foreground">
            输入查询后展示命中片段与相似度得分
          </p>
        ) : null}
      </Card>

      <Modal
        open={open}
        onClose={() => setOpen(false)}
        title={editing ? `编辑知识库：${editing.name}` : "新建知识库"}
        footer={
          <>
            <Button variant="default" onClick={() => setOpen(false)}>
              取消
            </Button>
            <Button onClick={handleSave} disabled={saving || !form.name.trim()}>
              {saving ? "保存中…" : editing ? "保存" : "创建"}
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          <Field label="知识库名称" required error={nameErr}>
            <Input
              className="w-full"
              value={form.name}
              error={!!nameErr}
              onChange={(e) => {
                setForm({ ...form, name: e.target.value });
                if (nameErr) setNameErr("");
              }}
              placeholder="如:接口测试规范"
            />
          </Field>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">描述</label>
            <Textarea
              className="w-full"
              rows={3}
              value={form.description}
              onChange={(e) => setForm({ ...form, description: e.target.value })}
              placeholder="知识库用途说明"
            />
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">向量化通道</label>
            <Select
              className="h-9 w-full"
              value={form.embedding_llm_config_id === null ? "" : String(form.embedding_llm_config_id)}
              onChange={(e) => pickConfig(e.target.value)}
            >
              <option value="">内置 local-hash（离线,256 维,无需 Key）</option>
              {embedConfigs.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.name}（{c.provider}）
                </option>
              ))}
            </Select>
            <p className="mt-1.5 text-caption text-faint-foreground">
              选一条大模型配置即用它的 base_url + API Key 调真实 embeddings 接口；
              Anthropic 协议没有该接口,后端会拒绝。
            </p>
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">向量模型</label>
            <Input
              className="w-full"
              value={form.embedding_model}
              onChange={(e) => setForm({ ...form, embedding_model: e.target.value })}
              placeholder="local-hash(内置)或 text-embedding-3-small"
              disabled={form.embedding_llm_config_id === null}
            />
            <p className="mt-1.5 text-caption text-faint-foreground">
              {form.embedding_llm_config_id === null
                ? "内置通道固定 local-hash,无需填写。"
                : "填该配置支持的 embeddings 模型名。"}
            </p>
          </div>
          {editing && editing.chunk_count > 0 ? (
            <p className="text-caption text-warning">
              这个库已有 {editing.chunk_count} 条切片。换向量化通道或模型名会让它们全部失效
              （维度/向量空间不同,余弦恒为 0）,保存后需要重新向量化 —— 保存时会提示。
            </p>
          ) : null}
        </div>
      </Modal>
    </div>
  );
}
