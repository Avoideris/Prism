"use client";

import { useState } from "react";
import { Plus, Search, FolderOpen, Pencil, Trash2, Loader2 } from "lucide-react";
import { PageHeader, Button, EmptyState, Modal, Input, Textarea } from "@/components/ui";
import {
  useProjects,
  createProject,
  updateProject,
  deleteProject,
  type Project,
} from "@/lib/hooks";

/** 项目管理列表页 —— 对接后端真实 CRUD。 */
export default function ProjectListPage() {
  const { data: projects, isLoading, error } = useProjects();
  const [keyword, setKeyword] = useState("");
  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState<Project | null>(null);
  const [form, setForm] = useState({ name: "", description: "" });
  const [saving, setSaving] = useState(false);

  const filtered = (projects ?? []).filter((p) =>
    p.name.toLowerCase().includes(keyword.toLowerCase())
  );

  function openCreate() {
    setEditing(null);
    setForm({ name: "", description: "" });
    setOpen(true);
  }

  function openEdit(p: Project) {
    setEditing(p);
    setForm({ name: p.name, description: p.description ?? "" });
    setOpen(true);
  }

  async function handleSave() {
    if (!form.name.trim()) return;
    setSaving(true);
    try {
      if (editing) {
        await updateProject(editing.id, form);
      } else {
        await createProject(form);
      }
      setOpen(false);
    } catch (e) {
      alert("保存失败：" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setSaving(false);
    }
  }

  async function handleDelete(p: Project) {
    if (!confirm(`确定删除项目「${p.name}」？此操作不可恢复。`)) return;
    try {
      await deleteProject(p.id);
    } catch (e) {
      alert("删除失败：" + (e instanceof Error ? e.message : "未知错误"));
    }
  }

  return (
    <div className="space-y-8">
      <PageHeader
        eyebrow="01 / 项目"
        title="项目管理"
        description="管理测试项目与配置（数据来自后端 API）"
        actions={
          <>
            <div className="relative">
              <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-faint-foreground" />
              <input
                type="text"
                placeholder="搜索项目"
                value={keyword}
                onChange={(e) => setKeyword(e.target.value)}
                className="h-9 w-64 rounded-md border border-input bg-card pl-9 pr-3 text-body text-foreground outline-none transition-colors placeholder:text-faint-foreground focus:border-ring focus:ring-2 focus:ring-ring/20"
              />
            </div>
            <Button onClick={openCreate}>
              <Plus className="h-4 w-4" />
              新建项目
            </Button>
          </>
        }
      />

      {/* Loading 态 */}
      {isLoading ? (
        <div className="flex items-center justify-center py-20 text-muted-foreground">
          <Loader2 className="mr-2 h-5 w-5 animate-spin" />
          加载中…
        </div>
      ) : error ? (
        <div className="rounded-lg border border-destructive/30 bg-destructive/5 p-6 text-center text-body text-destructive">
          加载失败，请确认后端服务已启动（http://127.0.0.1:3088）
        </div>
      ) : filtered.length === 0 ? (
        <EmptyState
          title={keyword ? "没有匹配的项目" : "还没有项目"}
          action={
            <Button onClick={openCreate}>
              <Plus className="h-4 w-4" />
              创建第一个项目
            </Button>
          }
        />
      ) : (
        <div className="grid grid-cols-1 gap-5 sm:grid-cols-2 lg:grid-cols-3 xl:gap-6">
          {filtered.map((p) => (
            <div
              key={p.id}
              className="group rounded-lg border border-border bg-card p-5 transition-all hover:border-foreground/20"
            >
              <div className="mb-4 flex items-start justify-between">
                <div className="flex h-10 w-10 items-center justify-center rounded-md bg-muted text-foreground">
                  <FolderOpen className="h-5 w-5" />
                </div>
                <div className="flex gap-1 opacity-0 transition-opacity group-hover:opacity-100">
                  <button
                    onClick={() => openEdit(p)}
                    className="rounded p-1.5 text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
                  >
                    <Pencil className="h-4 w-4" />
                  </button>
                  <button
                    onClick={() => handleDelete(p)}
                    className="rounded p-1.5 text-muted-foreground transition-colors hover:bg-muted hover:text-destructive"
                  >
                    <Trash2 className="h-4 w-4" />
                  </button>
                </div>
              </div>
              <h3 className="mb-1 text-body font-semibold text-foreground">{p.name}</h3>
              <p className="mb-5 line-clamp-2 text-small text-muted-foreground">
                {p.description || "暂无描述"}
              </p>
              <div className="flex items-center gap-4 border-t border-border/60 pt-3 text-caption text-muted-foreground">
                <span className="tnum">{p.env_count} 环境</span>
                <span className="tnum">{p.case_count} 用例</span>
              </div>
            </div>
          ))}
        </div>
      )}

      {/* 新建/编辑弹窗 */}
      <Modal
        open={open}
        onClose={() => setOpen(false)}
        title={editing ? "编辑项目" : "新建项目"}
        footer={
          <>
            <Button variant="default" onClick={() => setOpen(false)}>
              取消
            </Button>
            <Button onClick={handleSave} disabled={saving}>
              {saving ? "保存中…" : "保存"}
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">项目名称</label>
            <Input
              className="w-full"
              value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })}
              placeholder="如：电商平台"
            />
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">项目描述</label>
            <Textarea
              className="w-full"
              rows={3}
              value={form.description}
              onChange={(e) => setForm({ ...form, description: e.target.value })}
              placeholder="项目用途说明"
            />
          </div>
        </div>
      </Modal>
    </div>
  );
}
