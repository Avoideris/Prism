"use client";

import { useState } from "react";
import {
  Plus,
  Search,
  FolderOpen,
  Pencil,
  Trash2,
  Loader2,
  AlertTriangle,
  X,
} from "lucide-react";
import { PageHeader, Button, EmptyState, Modal, Input, Textarea, Field } from "@/components/ui";
import { apiErrorMessage } from "@/lib/api";
import {
  useProjects,
  createProject,
  updateProject,
  deleteProject,
  fetchProjectDeleteImpact,
  type Project,
  type ProjectDeleteImpact,
} from "@/lib/hooks";

/** 项目管理列表页 —— 对接后端真实 CRUD。 */
export default function ProjectListPage() {
  const { data: projects, isLoading, error } = useProjects();
  const [keyword, setKeyword] = useState("");
  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState<Project | null>(null);
  const [form, setForm] = useState({ name: "", description: "" });
  // 必填项提示：提交时填、输入时清、打开弹框时重置
  const [formErrors, setFormErrors] = useState<{ name?: string }>({});
  const [saving, setSaving] = useState(false);
  // 删除确认：impact 是后端查出来的"会被一起删掉什么"，null 表示还在统计
  const [pendingDelete, setPendingDelete] = useState<Project | null>(null);
  const [impact, setImpact] = useState<ProjectDeleteImpact | null>(null);
  const [impactError, setImpactError] = useState<string | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [deletedTip, setDeletedTip] = useState<string | null>(null);

  const filtered = (projects ?? []).filter((p) =>
    p.name.toLowerCase().includes(keyword.toLowerCase())
  );

  function openCreate() {
    setEditing(null);
    setForm({ name: "", description: "" });
    setFormErrors({});
    setOpen(true);
  }

  function openEdit(p: Project) {
    setEditing(p);
    setForm({ name: p.name, description: p.description ?? "" });
    setFormErrors({});
    setOpen(true);
  }

  async function handleSave() {
    // 必填校验前置：缺名称就在字段下方出红字（不再静默 return 让用户以为按钮坏了）
    if (!form.name.trim()) {
      setFormErrors({ name: "请输入项目名称" });
      return;
    }
    setFormErrors({});
    setSaving(true);
    try {
      if (editing) {
        await updateProject(editing.id, form);
      } else {
        await createProject(form);
      }
      setOpen(false);
    } catch (e) {
      alert("保存失败：" + apiErrorMessage(e));
    } finally {
      setSaving(false);
    }
  }

  /** 点删除先查影响面：清单是查出来的事实，不是"将删除相关数据"这种没信息量的话。 */
  async function askDelete(p: Project) {
    setPendingDelete(p);
    setImpact(null);
    setImpactError(null);
    setDeletedTip(null);
    try {
      setImpact(await fetchProjectDeleteImpact(p.id));
    } catch (e) {
      setImpactError(apiErrorMessage(e, "无法统计关联数据"));
    }
  }

  function closeDelete() {
    if (deleting) return;
    setPendingDelete(null);
    setImpact(null);
    setImpactError(null);
  }

  async function confirmDelete() {
    if (!pendingDelete) return;
    setDeleting(true);
    try {
      const result = await deleteProject(pendingDelete.id);
      setDeletedTip(
        result.total > 0
          ? `已删除项目「${result.project_name}」及其 ${result.total} 项关联数据（${result.items
              .map((i) => `${i.label} ${i.count}`)
              .join("、")}）`
          : `已删除项目「${result.project_name}」（名下没有关联数据）`
      );
      setPendingDelete(null);
      setImpact(null);
    } catch (e) {
      alert("删除失败：" + apiErrorMessage(e));
    } finally {
      setDeleting(false);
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

      {/* 删除结果提示：删了什么、删了多少，删完仍留在页面上（不是一闪而过的 toast） */}
      {deletedTip && (
        <div className="flex items-start gap-3 rounded-lg border border-border bg-muted/40 px-4 py-3 text-small text-foreground">
          <span className="flex-1">{deletedTip}</span>
          <button
            onClick={() => setDeletedTip(null)}
            className="text-muted-foreground transition-colors hover:text-foreground"
            aria-label="关闭提示"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
      )}

      {/* Loading 态 */}
      {isLoading ? (
        <div className="flex items-center justify-center py-20 text-muted-foreground">
          <Loader2 className="mr-2 h-5 w-5 animate-spin" />
          加载中…
        </div>
      ) : error ? (
        <div className="rounded-lg border border-destructive/30 bg-destructive/5 p-6 text-center text-body text-destructive">
          {/* 别在这里写死后端地址：容器部署时后端在 compose 内网（backend:3088），
              浏览器根本不直连它，写 127.0.0.1:3088 会把人指错方向。
              拦截器已把"后端没起 / 超时 / 5xx"翻成指得到层的人话，直接显示那句。 */}
          {apiErrorMessage(error, "加载失败：请确认后端服务已启动")}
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
                    onClick={() => askDelete(p)}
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

      {/* 删除确认弹窗：先把"会一起删掉什么"摊开给用户看 */}
      <Modal
        open={!!pendingDelete}
        onClose={closeDelete}
        title="删除项目"
        footer={
          <>
            <Button variant="default" onClick={closeDelete} disabled={deleting}>
              取消
            </Button>
            <Button variant="danger" onClick={confirmDelete} disabled={deleting || !impact}>
              {deleting ? "删除中…" : "确认删除"}
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          <div className="flex gap-3 rounded-md border border-destructive/30 bg-destructive/5 p-3">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-destructive" />
            <p className="text-small text-foreground">
              即将永久删除项目
              <span className="font-semibold">「{pendingDelete?.name}」</span>
              及其名下的全部数据，<span className="font-semibold text-destructive">删除后无法恢复</span>
              （包含磁盘上的报告文件与截图）。
            </p>
          </div>

          {impactError ? (
            <p className="text-small text-destructive">统计关联数据失败：{impactError}</p>
          ) : !impact ? (
            <div className="flex items-center gap-2 text-small text-muted-foreground">
              <Loader2 className="h-4 w-4 animate-spin" />
              正在统计关联数据…
            </div>
          ) : impact.total === 0 ? (
            <p className="text-small text-muted-foreground">该项目名下暂无关联数据。</p>
          ) : (
            <div>
              <div className="mb-2 flex items-baseline justify-between">
                <span className="text-small text-muted-foreground">将一并删除</span>
                <span className="tnum text-small font-semibold text-foreground">
                  合计 {impact.total} 项
                </span>
              </div>
              <ul className="divide-y divide-border/60 rounded-md border border-border">
                {impact.items.map((it) => (
                  <li
                    key={it.key}
                    className="flex items-center justify-between px-3 py-2 text-small"
                  >
                    <span className="text-muted-foreground">{it.label}</span>
                    <span className="tnum font-medium text-foreground">{it.count}</span>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      </Modal>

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
          <Field label="项目名称" required error={formErrors.name}>
            <Input
              className="w-full"
              value={form.name}
              error={!!formErrors.name}
              onChange={(e) => {
                setForm({ ...form, name: e.target.value });
                if (formErrors.name) setFormErrors({});
              }}
              placeholder="如：电商平台"
            />
          </Field>
          <Field label="项目描述">
            <Textarea
              className="w-full"
              rows={3}
              value={form.description}
              onChange={(e) => setForm({ ...form, description: e.target.value })}
              placeholder="项目用途说明"
            />
          </Field>
        </div>
      </Modal>
    </div>
  );
}
