"use client";

import { useState } from "react";
import { useBulkSelection, BulkToolbar } from "@/components/ui/BulkActions";
import { Plus, Trash2, Pencil, Shield } from "lucide-react";
import {
  PageHeader,
  Button,
  Input,
  Field,
  Textarea,
  Modal,
  Table,
  EmptyState,
  Select,
  type Column,
} from "@/components/ui";
import {
  useRoles,
  useDepartments,
  createRole,
  updateRole,
  deleteRole,
  DATA_SCOPE_OPTIONS,
  type DataScope,
  type SysRole,
} from "@/lib/hooks";
import { PERMISSION_GROUPS } from "@/config/permissions";

/** 数据域展示文案：null（存量未设置）要显式说清后端按 self 兜底，
 *  否则管理员会误以为"没设置 = 全量"。 */
function scopeLabel(scope: string | null): string {
  if (!scope) return "未设置（按仅本人）";
  return DATA_SCOPE_OPTIONS.find((o) => o.value === scope)?.label ?? scope;
}

/** 把后端存的 JSON 数组文本（"[1,3]"）解析成 number[]；坏数据当空。 */
function parseDeptIds(raw: string | null): number[] {
  if (!raw) return [];
  try {
    const v = JSON.parse(raw);
    if (!Array.isArray(v)) return [];
    return v.map((x) => Number(x)).filter((n) => Number.isFinite(n));
  } catch {
    return [];
  }
}

export default function RolesPage() {
  const { data: roles, isLoading } = useRoles();
  const bulk = useBulkSelection<SysRole>(isLoading ? [] : roles ?? [], "system-roles");
  // 部门列表「登录即可读」，数据域选 custom 时要用；不必再卡权限。
  const { data: departments } = useDepartments();
  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState<SysRole | null>(null);
  const [form, setForm] = useState({
    name: "",
    code: "",
    description: "",
    permissions: [] as string[],
    /** 数据域（0044）。空串 = 未设置（提交时不带该字段 → 后端存 NULL → 读端按 self）。 */
    data_scope: "" as DataScope | "",
    dept_ids: [] as number[],
  });
  const [errs, setErrs] = useState<{ name?: string; code?: string }>({});

  function openCreate() {
    setEditing(null);
    setErrs({});
    setForm({
      name: "",
      code: "",
      description: "",
      permissions: [],
      data_scope: "",
      dept_ids: [],
    });
    setOpen(true);
  }

  function openEdit(r: SysRole) {
    setEditing(r);
    setErrs({});
    setForm({
      name: r.name,
      code: r.code,
      description: r.description ?? "",
      permissions: r.permissions ? r.permissions.split(",").filter(Boolean) : [],
      data_scope: (r.data_scope as DataScope | null) ?? "",
      dept_ids: parseDeptIds(r.dept_ids),
    });
    setOpen(true);
  }

  function toggleDept(id: number) {
    setForm((f) => ({
      ...f,
      dept_ids: f.dept_ids.includes(id)
        ? f.dept_ids.filter((d) => d !== id)
        : [...f.dept_ids, id],
    }));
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
    // 数据域只在选了具体值时才提交：空串 = 保持"未设置"（编辑时不动，新建时存 NULL）。
    // custom 以外的取值不提交 dept_ids —— 后端也会置空，前端不制造"看起来生效"的假象。
    const scopePatch =
      form.data_scope === ""
        ? {}
        : form.data_scope === "custom"
          ? { data_scope: form.data_scope, dept_ids: form.dept_ids }
          : { data_scope: form.data_scope };
    if (editing) {
      await updateRole(editing.id, {
        name: form.name,
        description: form.description,
        permissions: permStr,
        ...scopePatch,
      });
    } else {
      const e: { name?: string; code?: string } = {};
      if (!form.name.trim()) e.name = "请输入角色名称";
      if (!form.code.trim()) e.code = "请输入角色编码";
      setErrs(e);
      if (Object.keys(e).length) return;
      await createRole({
        name: form.name,
        code: form.code,
        description: form.description,
        permissions: permStr,
        ...scopePatch,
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
      key: "data_scope",
      title: "数据域",
      render: (r) => (
        <span className="text-body text-muted-foreground">{scopeLabel(r.data_scope)}</span>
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

      <BulkToolbar selection={bulk} actions={[{
        label: "批量删除", danger: true,
        confirm: (rows) => `确定删除所选 ${rows.length} 个角色？用户的角色绑定及权限可能受到影响；受保护角色由服务端校验，删除无法撤销。`,
        run: (row) => deleteRole(row.id),
      }]} />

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
        <Table columns={columns} data={roles} selection={bulk} />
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
            <Field label="角色名称" required error={errs.name}>
              <Input
                className="w-full"
                value={form.name}
                error={!!errs.name}
                onChange={(e) => {
                  setForm({ ...form, name: e.target.value });
                  if (errs.name) setErrs((p) => ({ ...p, name: undefined }));
                }}
                placeholder="如：测试工程师"
              />
            </Field>
            <Field label="角色编码" required error={errs.code}>
              <Input
                className="w-full"
                value={form.code}
                disabled={!!editing}
                error={!!errs.code}
                onChange={(e) => {
                  setForm({ ...form, code: e.target.value });
                  if (errs.code) setErrs((p) => ({ ...p, code: undefined }));
                }}
                placeholder="如：tester"
              />
            </Field>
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
            <label className="mb-1.5 block text-small text-muted-foreground">数据域</label>
            {/* 决定这个角色在**列表**上能看到哪些项目（后端 GET /projects 的第二层收窄）。
                「未设置」= 不指定，存量角色/新建不选时后端按「仅本人」兜底（最保守）。 */}
            <Select
              className="w-full"
              value={form.data_scope}
              onChange={(e) =>
                setForm((f) => ({ ...f, data_scope: e.target.value as DataScope | "" }))
              }
            >
              <option value="">未设置（服务端按「仅本人」处理）</option>
              {DATA_SCOPE_OPTIONS.map((o) => (
                <option key={o.value} value={o.value}>
                  {o.label} —— {o.hint}
                </option>
              ))}
            </Select>
            {/* dept_ids 仅在 custom 时出现：其余取值下白名单无意义（后端也会置空），
                让它常驻会诱导管理员以为"选了 dept 再勾几个部门就生效"。 */}
            {form.data_scope === "custom" && (
              <div data-surface="panel" className="mt-3 rounded-lg border border-border p-3">
                <div className="mb-2 text-caption font-medium uppercase tracking-wide text-muted-foreground">
                  可见部门（{form.dept_ids.length} 个，不选 = 谁都看不到）
                </div>
                {!departments || departments.length === 0 ? (
                  <div className="text-small text-muted-foreground">
                    还没有部门，请先到「部门管理」创建。
                  </div>
                ) : (
                  <div className="flex flex-wrap gap-2">
                    {departments.map((d) => {
                      const checked = form.dept_ids.includes(d.id);
                      return (
                        <button
                          key={d.id}
                          type="button"
                          data-ui-control="segmented" onClick={() => toggleDept(d.id)}
                          className={
                            checked
                              ? "rounded-md border border-primary bg-primary px-2.5 py-1 text-small font-medium text-primary-foreground"
                              : "rounded-md border border-border bg-transparent px-2.5 py-1 text-small text-muted-foreground transition-colors hover:border-foreground/30 hover:text-foreground"
                          }
                        >
                          {d.name}
                        </button>
                      );
                    })}
                  </div>
                )}
              </div>
            )}
          </div>
          <div>
            <label className="mb-3 block text-small text-muted-foreground">权限矩阵</label>
            <div data-surface="panel" className="space-y-4 rounded-lg border border-border p-4">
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
                          data-ui-control="segmented" onClick={() => togglePerm(p.key)}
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
