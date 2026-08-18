"use client";

import { useState } from "react";
import { Plus, Trash2 } from "lucide-react";
import { PageHeader, Button, Card, Modal, Input, Textarea, EmptyState, SearchInput } from "@/components/ui";
import {
  useKnowledgeBases,
  createKnowledgeBase,
  deleteKnowledgeBase,
  searchKnowledgeBase,
  type KnowledgeBaseItem,
  type KBSearchHit,
} from "@/lib/hooks";
import { KBDocumentsPanel } from "@/components/kb/KBDocumentsPanel";

/** 知识库管理 —— hairline 分隔列表(无卡) + 检索测试面板。朱砂点表选中。 */
export default function KnowledgePage() {
  const { data: kbs, isLoading } = useKnowledgeBases();
  const [open, setOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [form, setForm] = useState({ name: "", description: "", embedding_model: "local-hash" });

  const [activeKb, setActiveKb] = useState<number | null>(null);
  const [query, setQuery] = useState("");
  const [searching, setSearching] = useState(false);
  const [hits, setHits] = useState<KBSearchHit[]>([]);

  async function handleCreate() {
    if (!form.name.trim()) return;
    setSaving(true);
    try {
      await createKnowledgeBase({
        name: form.name,
        description: form.description.trim() || undefined,
        embedding_model: form.embedding_model || "local-hash",
      });
      setOpen(false);
      setForm({ name: "", description: "", embedding_model: "local-hash" });
    } catch (e) {
      alert("创建失败:" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setSaving(false);
    }
  }

  async function handleDelete(kb: KnowledgeBaseItem) {
    if (!confirm(`删除知识库「${kb.name}」及其全部文档与切片?`)) return;
    try {
      await deleteKnowledgeBase(kb.id);
      if (activeKb === kb.id) setActiveKb(null);
    } catch {
      alert("删除失败");
    }
  }

  async function handleSearch() {
    if (!activeKb || !query.trim()) return;
    setSearching(true);
    try {
      const result = await searchKnowledgeBase(activeKb, query);
      setHits(result);
    } catch (e) {
      alert("检索失败:" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setSearching(false);
    }
  }

  const activeName = kbs?.find((k) => k.id === activeKb)?.name;

  return (
    <div className="space-y-10">
      <PageHeader
        eyebrow="04 / AI"
        title="知识库管理"
        description="支持文档向量化与语义检索,可在 AI 对话中引用"
        actions={
          <Button onClick={() => setOpen(true)}>
            <Plus className="h-4 w-4" /> 新建知识库
          </Button>
        }
      />

      {isLoading ? (
        <div className="py-12 text-center text-body text-muted-foreground">加载中…</div>
      ) : !kbs || kbs.length === 0 ? (
        <EmptyState
          title="暂无知识库,点击右上角新建"
          action={
            <Button onClick={() => setOpen(true)}>
              <Plus className="h-4 w-4" /> 新建知识库
            </Button>
          }
        />
      ) : (
        <div className="border-y divide-y divide-border">
          {kbs.map((kb) => (
            <button
              key={kb.id}
              onClick={() => setActiveKb(kb.id)}
              className="group flex w-full items-center gap-5 py-5 text-left transition-colors hover:bg-muted/40 sm:gap-6"
            >
              <span className="eyebrow w-7 shrink-0 sm:w-8">
                {String(kb.id).padStart(2, "0")}
              </span>
              <div className="min-w-0 flex-1">
                <h3 className="text-h3 text-foreground">{kb.name}</h3>
                <p className="mt-0.5 truncate text-small text-muted-foreground">
                  {kb.description || "—"}
                </p>
              </div>
              <span className="hidden shrink-0 tnum text-small text-muted-foreground sm:block">
                {kb.doc_count} 文档 · {kb.chunk_count} 切片
              </span>
              {activeKb === kb.id && (
                <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-foreground" />
              )}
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
            </button>
          ))}
        </div>
      )}

      {/* 文档管理 —— 选中知识库后展示：上传/列表/删除，闭合知识库录入环 */}
      {activeKb && <KBDocumentsPanel kbId={activeKb} />}

      {/* 检索测试面板 —— 工具型,保留 Card,非编号 */}
      <Card className="p-5">
        <h2 className="text-h3 text-foreground">
          检索测试
          {activeKb ? (
            <span className="ml-3 text-small font-normal text-muted-foreground">
              当前知识库:{activeName}
            </span>
          ) : (
            <span className="ml-3 text-small font-normal text-warning">
              (请先在上方选择一个知识库)
            </span>
          )}
        </h2>
        <div className="mt-4 flex flex-col gap-2 sm:flex-row">
          <SearchInput
            grow
            placeholder="输入查询语句,测试向量检索命中片段"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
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
        {hits.length > 0 ? (
          <div className="mt-4 space-y-2">
            {hits.map((h) => (
              <div key={h.chunk_id} className="rounded-lg border border-border bg-muted/40 p-3">
                <div className="mb-1 flex items-center justify-between gap-2">
                  <span className="eyebrow">doc#{h.doc_id} · 片段#{h.seq}</span>
                  <span className="tnum text-caption text-muted-foreground">相似度 {h.score}</span>
                </div>
                <p className="whitespace-pre-wrap text-small text-muted-foreground">{h.content}</p>
              </div>
            ))}
          </div>
        ) : query && activeKb ? (
          <p className="mt-4 text-small text-muted-foreground">无命中片段</p>
        ) : (
          <p className="mt-4 text-small text-faint-foreground">
            输入查询后展示命中片段与相似度得分
          </p>
        )}
      </Card>

      <Modal
        open={open}
        onClose={() => setOpen(false)}
        title="新建知识库"
        footer={
          <>
            <Button variant="default" onClick={() => setOpen(false)}>
              取消
            </Button>
            <Button onClick={handleCreate} disabled={saving || !form.name.trim()}>
              {saving ? "创建中…" : "创建"}
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">知识库名称</label>
            <Input
              className="w-full"
              value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })}
              placeholder="如:接口测试规范"
            />
          </div>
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
            <label className="mb-1.5 block text-small text-muted-foreground">向量模型</label>
            <Input
              className="w-full"
              value={form.embedding_model}
              onChange={(e) => setForm({ ...form, embedding_model: e.target.value })}
              placeholder="local-hash(内置)或 text-embedding-3-small"
            />
            <p className="mt-1.5 text-caption text-faint-foreground">
              local-hash 为内置无依赖方案;填 OpenAI 模型名需后端配置对应 API Key。
            </p>
          </div>
        </div>
      </Modal>
    </div>
  );
}
