"use client";

import { useState } from "react";
import { Plus, Trash2, Pencil, Shield } from "lucide-react";
import {
  PageHeader,
  Button,
  Input,
  Textarea,
  Modal,
  Table,
  EmptyState,
  type Column,
} from "@/components/ui";
import {
  useRoles,
  createRole,
  updateRole,
  deleteRole,
  type SysRole,
} from "@/lib/hooks";
import { PERMISSION_GROUPS } from "@/config/permissions";

export default function RolesPage() {
  const { data: roles, isLoading } = useRoles();
  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState<SysRole | null>(null);
  const [form, setForm] = useState({
    name: "",
    code: "",
    description: "",
    permissions: [] as string[],
  });

  function openCreate() {
    setEditing(null);
    setForm({ name: "", code: "", description: "", permissions: [] });
    setOpen(true);
  }

  function openEdit(r: SysRole) {
    setEditing(r);
    setForm({
      name: r.name,
      code: r.code,
      description: r.description ?? "",
      permissions: r.permissions ? r.permissions.split(",").filter(Boolean) : [],
    });
    setOpen(true);
  }

  function togglePerm(key: string) {
    setForm((f) => ({
      ...f,
      permissions: f.permissions.includes(key)
        ? f.permissions.filter((p) => p !== key)
        : [...f.permissions, key],
    }));
  }

  async function handleSubmit() {
    const permStr = form.permissions.join(",");
    if (editing) {
      await updateRole(editing.id, {
        name: form.name,
        description: form.description,
        permissions: permStr,
      });
    } else {
      if (!form.name.trim() || !form.code.trim()) return;
      await createRole({
        name: form.name,
        code: form.code,
        description: form.description,
        permissions: permStr,
      });
    }
    setOpen(false);
  }

  const columns: Column<SysRole>[] = [
    {
      key: "name",
      title: "角色名称",
      render: (r) => (
        <div className="flex items-center gap-2.5">
          <div className="flex h-8 w-8 items-center justify-center rounded-md bg-muted text-foreground">
            <Shield className="h-4 w-4" />
          </div>
          <span className="font-medium text-foreground">{r.name}</span>
        </div>
      ),
    },
    {
      key: "code",
      title: "编码",
      render: (r) => (
        <code className="rounded bg-muted px-1.5 py-0.5 text-small text-muted-foreground">{r.code}</code>
      ),
    },
    { key: "description", title: "描述", render: (r) => r.description || "—" },
    {
      key: "permissions",
      title: "权限数",
      width: "90px",
      render: (r) => (
        <span className="tnum text-body text-muted-foreground">
          {r.permissions ? r.permissions.split(",").filter(Boolean).length : 0} 项
        </span>
      ),
    },
    {
      key: "actions",
      title: "操作",
      width: "120px",
      render: (r) => (
        <div className="flex gap-1">
          <Button size="sm" variant="ghost" onClick={() => openEdit(r)}>
            <Pencil className="h-3.5 w-3.5" />
          </Button>
          <Button size="sm" variant="ghost" onClick={() => deleteRole(r.id)}>
            <Trash2 className="h-3.5 w-3.5 text-destructive" />
          </Button>
        </div>
      ),
    },
  ];

  return (
    <div className="space-y-8">
      <PageHeader
        eyebrow="02 / 系统"
        title="角色管理"
        description="定义角色与权限（RBAC），控制平台各模块访问"
        actions={
          <Button onClick={openCreate}>
            <Plus className="h-4 w-4" /> 新建角色
          </Button>
        }
      />

      {isLoading ? (
        <div className="py-16 text-center text-small text-muted-foreground">加载中…</div>
      ) : !roles || roles.length === 0 ? (
        <EmptyState
          title="还没有角色"
          action={
            <Button onClick={openCreate}>
              <Plus className="h-4 w-4" /> 新建角色
            </Button>
          }
        />
      ) : (
        <Table columns={columns} data={roles} />
      )}

      <Modal
        open={open}
        onClose={() => setOpen(false)}
        title={editing ? "编辑角色" : "新建角色"}
        width="max-w-2xl"
        footer={
          <>
            <Button variant="default" onClick={() => setOpen(false)}>
              取消
            </Button>
            <Button onClick={handleSubmit}>保存</Button>
          </>
        }
      >
        <div className="space-y-4">
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <div>
              <label className="mb-1.5 block text-small text-muted-foreground">角色名称</label>
              <Input
                className="w-full"
                value={form.name}
                onChange={(e) => setForm({ ...form, name: e.target.value })}
                placeholder="如：测试工程师"
              />
            </div>
            <div>
              <label className="mb-1.5 block text-small text-muted-foreground">角色编码</label>
              <Input
                className="w-full"
                value={form.code}
                disabled={!!editing}
                onChange={(e) => setForm({ ...form, code: e.target.value })}
                placeholder="如：tester"
              />
            </div>
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">描述</label>
            <Textarea
              className="w-full"
              rows={2}
              value={form.description}
              onChange={(e) => setForm({ ...form, description: e.target.value })}
            />
          </div>
          <div>
            <label className="mb-3 block text-small text-muted-foreground">权限矩阵</label>
            <div className="space-y-4 rounded-lg border border-border p-4">
              {PERMISSION_GROUPS.map((g) => (
                <div key={g.module}>
                  <div className="mb-2 text-caption font-medium uppercase tracking-wide text-muted-foreground">
                    {g.module}
                  </div>
                  <div className="flex flex-wrap gap-2">
                    {g.perms.map((p) => {
                      const checked = form.permissions.includes(p.key);
                      return (
                        <button
                          key={p.key}
                          type="button"
                          onClick={() => togglePerm(p.key)}
                          className={
                            checked
                              ? "rounded-md border border-primary bg-primary px-2.5 py-1 text-small font-medium text-primary-foreground"
                              : "rounded-md border border-border bg-transparent px-2.5 py-1 text-small text-muted-foreground transition-colors hover:border-foreground/30 hover:text-foreground"
                          }
                        >
                          {p.label}
                        </button>
                      );
                    })}
                  </div>
                </div>
              ))}
            </div>
          </div>
        </div>
      </Modal>
    </div>
  );
}
