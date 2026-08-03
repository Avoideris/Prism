"use client";

import { useState } from "react";
import { Plus, Trash2 } from "lucide-react";
import {
  PageHeader,
  Button,
  Select,
  Input,
  Textarea,
  Table,
  Modal,
  EmptyState,
  type Column,
} from "@/components/ui";
import {
  useProjects,
  useVariables,
  createVariable,
  deleteVariable,
  type Variable,
} from "@/lib/hooks";

export default function DataManagementPage() {
  const { data: projects } = useProjects();
  const [projectId, setProjectId] = useState<number | null>(null);
  const activeProject = projectId ?? projects?.[0]?.id ?? null;
  const { data: variables, isLoading } = useVariables(activeProject);

  const [modalOpen, setModalOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [form, setForm] = useState({
    name: "",
    value: "",
    scope: "global",
    description: "",
  });

  async function handleCreate() {
    if (!activeProject || !form.name.trim()) return;
    setSaving(true);
    try {
      await createVariable({ project_id: activeProject, ...form });
      setModalOpen(false);
      setForm({ name: "", value: "", scope: "global", description: "" });
    } finally {
      setSaving(false);
    }
  }

  async function handleDelete(id: number) {
    if (!activeProject) return;
    if (!confirm("确认删除该变量？")) return;
    await deleteVariable(activeProject, id);
  }

  const columns: Column<Variable>[] = [
    {
      key: "name",
      title: "变量名",
      render: (r) => <span className="font-medium text-foreground">{r.name}</span>,
    },
    {
      key: "scope",
      title: "类型",
      width: "120px",
      render: (r) => (
        <span
          className={
            r.scope === "param"
              ? "inline-flex rounded bg-accent/10 px-2 py-0.5 text-small font-medium text-accent"
              : "inline-flex rounded bg-muted px-2 py-0.5 text-small font-medium text-muted-foreground"
          }
        >
          {r.scope === "param" ? "参数化" : "全局变量"}
        </span>
      ),
    },
    {
      key: "value",
      title: "值",
      render: (r) => (
        <span className="font-mono text-small text-muted-foreground">
          {r.value ? (r.value.length > 60 ? r.value.slice(0, 60) + "…" : r.value) : "—"}
        </span>
      ),
    },
    { key: "description", title: "描述", render: (r) => <span className="text-muted-foreground">{r.description || "—"}</span> },
    {
      key: "actions",
      title: "操作",
      width: "80px",
      render: (r) => (
        <button
          onClick={() => handleDelete(r.id)}
          className="text-muted-foreground transition-colors hover:text-destructive"
          aria-label="删除"
        >
          <Trash2 className="h-4 w-4" />
        </button>
      ),
    },
  ];

  return (
    <div className="space-y-8">
      <PageHeader
        eyebrow="03 / 项目"
        title="数据管理"
        description="按项目维护全局变量与参数化数据集"
        actions={
          <Button onClick={() => setModalOpen(true)} disabled={!activeProject}>
            <Plus className="h-4 w-4" />
            新建变量
          </Button>
        }
      />

      <div className="flex items-center gap-3">
        <span className="text-small text-muted-foreground">项目</span>
        <div className="w-64">
          <Select
            className="w-full"
            value={String(activeProject ?? "")}
            onChange={(e) => setProjectId(Number(e.target.value))}
          >
            {(projects ?? []).map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </Select>
        </div>
      </div>

      {isLoading ? (
        <div className="py-12 text-center text-small text-muted-foreground">加载中…</div>
      ) : !variables || variables.length === 0 ? (
        <EmptyState title="暂无变量，点击右上角新建全局变量或参数化数据集" />
      ) : (
        <Table columns={columns} data={variables} />
      )}

      <Modal
        open={modalOpen}
        onClose={() => setModalOpen(false)}
        title="新建变量"
        footer={
          <>
            <Button variant="ghost" onClick={() => setModalOpen(false)}>
              取消
            </Button>
            <Button onClick={handleCreate} disabled={saving || !form.name.trim()}>
              {saving ? "保存中…" : "保存"}
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">变量名</label>
            <Input
              className="w-full"
              value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })}
              placeholder="如 base_token"
            />
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">类型</label>
            <Select
              className="w-full"
              value={form.scope}
              onChange={(e) => setForm({ ...form, scope: e.target.value })}
            >
              <option value="global">全局变量</option>
              <option value="param">参数化数据集</option>
            </Select>
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">值</label>
            <Textarea
              className="w-full"
              value={form.value}
              onChange={(e) => setForm({ ...form, value: e.target.value })}
              placeholder={
                form.scope === "param"
                  ? "参数化数据（如 JSON 数组）"
                  : "变量值"
              }
              rows={3}
            />
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">描述</label>
            <Input
              className="w-full"
              value={form.description}
              onChange={(e) => setForm({ ...form, description: e.target.value })}
              placeholder="可选"
            />
          </div>
        </div>
      </Modal>
    </div>
  );
}
