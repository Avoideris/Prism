"use client";

import { useState } from "react";
import { useBulkSelection, BulkToolbar } from "@/components/ui/BulkActions";
import { Plus, Trash2, Pencil, UserCircle, ShieldCheck } from "lucide-react";
import {
  PageHeader,
  Button,
  Card,
  Input,
  Field,
  Modal,
  Table,
  EmptyState,
  SearchInput,
  ErrorBanner,
  Select,
  type Column,
} from "@/components/ui";
import {
  useUsers,
  useRoles,
  useDepartments,
  createUser,
  updateUser,
  deleteUser,
  setUserRoles,
  type SysUser,
} from "@/lib/hooks";
import { apiErrorMessage } from "@/lib/api";
import { error as toastError, success } from "@/lib/toast";
import { useAuth } from "@/lib/auth";

export default function UsersPage() {
  const { user: currentUser, logout } = useAuth();
  const [keyword, setKeyword] = useState("");
  const { data: users, isLoading } = useUsers(keyword || undefined);
  const bulk = useBulkSelection<SysUser>(isLoading ? [] : users ?? [], `system-users:${keyword}`);
  const { data: roles } = useRoles();
  // 部门下拉：登录即可读，供「部门」字段使用
  const { data: departments } = useDepartments();

  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState<SysUser | null>(null);
  const [form, setForm] = useState({
    username: "",
    email: "",
    password: "",
    confirmPassword: "",
    nickname: "",
    // 部门下拉的值用字符串（原生 select）；空串代表未分配，提交时转 null
    department_id: "",
  });
  // 角色 ID 多选（编辑态从用户已绑角色回填；新建态空）
  const [roleIds, setRoleIds] = useState<number[]>([]);
  // 保存失败的提示。后端已把人话放在 message 里（如"邮箱格式有误"），这里只负责显示。
  const [submitError, setSubmitError] = useState<string | null>(null);
  // 字段级校验错误（提交时才整体校验一次，然后随输入清掉对应项）。
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});

  function openCreate() {
    setSubmitError(null);
    setFieldErrors({});
    setEditing(null);
    setForm({
      username: "",
      email: "",
      password: "",
      confirmPassword: "",
      nickname: "",
      department_id: "",
    });
    setRoleIds([]);
    setOpen(true);
  }

  function openEdit(u: SysUser) {
    setSubmitError(null);
    setFieldErrors({});
    setEditing(u);
    setForm({
      username: u.username,
      email: u.email,
      password: "",
      confirmPassword: "",
      nickname: u.nickname ?? "",
      department_id: u.department_id != null ? String(u.department_id) : "",
    });
    setRoleIds((u.roles ?? []).map((r) => r.id));
    setOpen(true);
  }

  /** 提交前整体校验。编辑态密码留空表示不改，所以密码/确认密码只在填了时才校验。 */
  function validate(): boolean {
    const errs: Record<string, string> = {};
    if (!editing && !form.username.trim()) errs.username = "请输入登录账号";
    if (!form.email.trim()) errs.email = "请输入邮箱";
    // 新建必须填密码；编辑态填了才校验（留空=不改）。
    const needPassword = !editing;
    if (needPassword && !form.password) errs.password = "请输入密码";
    if ((needPassword || form.password || form.confirmPassword)) {
      if (!form.confirmPassword) {
        errs.confirmPassword = "请再次输入密码";
      } else if (form.password !== form.confirmPassword) {
        errs.confirmPassword = "两次输入的密码不一致";
      }
    }
    // 角色：超管编辑态不可改（后端拒），不校验；其余要求至少一个。
    if (!(editing && editing.is_superuser) && roleIds.length === 0) {
      errs.roles = "请至少选择一个角色";
    }
    setFieldErrors(errs);
    return Object.keys(errs).length === 0;
  }

  async function handleSubmit() {
    setSubmitError(null);
    if (!validate()) return;
    // 改的是不是当前登录的这个账号：是的话保存完必须重新登录（资料/口令都变了）。
    const editingSelf = !!editing && !!currentUser && editing.id === currentUser.id;
    try {
      if (editing) {
        const payload: Record<string, unknown> = {
          email: form.email,
          nickname: form.nickname,
          // 显式 null = 移出部门（后端单独处理该字段，不跟「没改」混淆）
          department_id: form.department_id === "" ? null : Number(form.department_id),
        };
        if (form.password) payload.password = form.password;
        // 邮箱格式一概交给后端判定：前端不预校验，只把后端那句人话（如"邮箱格式有误"）显示出来。
        await updateUser(editing.id, payload);
        // 角色绑定：覆盖式设置（超管角色后端拒绝普通管理员改动，会抛错，此处独立 try 不阻断资料保存）
        try {
          await setUserRoles(editing.id, editing.is_superuser ? (editing.roles ?? []).map((r) => r.id) : roleIds);
        } catch {
          toastError("角色保存失败（超管角色仅超管可改）");
        }
      } else {
        const created = await createUser({
          username: form.username,
          email: form.email,
          password: form.password,
          nickname: form.nickname,
          department_id: form.department_id === "" ? null : Number(form.department_id),
        });
        try {
          await setUserRoles(created.id, roleIds);
        } catch {
          toastError("用户已创建，但角色分配失败，请稍后编辑分配");
        }
      }
    } catch (e) {
      // 这里以前没有 catch：后端 422 只会变成一条 unhandled rejection，用户什么都看不到。
      setSubmitError(apiErrorMessage(e, "保存失败"));
      return;
    }
    setOpen(false);
    if (editingSelf) {
      success("已修改当前登录账号，需要重新登录。");
      logout();
    }
  }

  /** 部门 id → 名称。部门列表可能还没加载完（或已被删），缺项一律显示「未分配」。 */
  const deptName = (id: number | null | undefined) =>
    (departments ?? []).find((d) => d.id === id)?.name ?? "未分配";

  const columns: Column<SysUser>[] = [
    {
      key: "username",
      title: "用户名",
      render: (u) => (
        <div className="flex items-center gap-2.5">
          <div className="flex h-8 w-8 items-center justify-center rounded-full bg-foreground text-small font-semibold text-background">
            {(u.nickname || u.username).slice(0, 1).toUpperCase()}
          </div>
          <div>
            <div className="font-medium text-foreground">{u.username}</div>
            {u.nickname && <div className="text-caption text-muted-foreground">{u.nickname}</div>}
          </div>
        </div>
      ),
    },
    { key: "email", title: "邮箱" },
    {
      key: "department_id",
      title: "部门",
      render: (u) => (
        <span className="text-muted-foreground">{deptName(u.department_id)}</span>
      ),
    },
    {
      key: "is_superuser",
      title: "角色",
      render: (u) =>
        u.is_superuser ? (
          <span className="inline-flex items-center gap-1 rounded bg-warning/10 px-2 py-0.5 text-small font-medium text-warning">
            <ShieldCheck className="h-3.5 w-3.5" /> 超级管理员
          </span>
        ) : (u.roles ?? []).length > 0 ? (
          <div className="flex flex-wrap gap-1">
            {(u.roles ?? []).map((r) => (
              <span
                key={r.id}
                className="inline-flex items-center gap-1 rounded bg-muted px-2 py-0.5 text-small text-muted-foreground"
              >
                {r.name}
              </span>
            ))}
          </div>
        ) : (
          <span className="inline-flex items-center gap-1 rounded bg-destructive/10 px-2 py-0.5 text-small font-medium text-destructive">
            <UserCircle className="h-3.5 w-3.5" /> 未分配
          </span>
        ),
    },
    {
      key: "is_active",
      title: "状态",
      render: (u) =>
        u.is_active ? (
          <span className="inline-flex rounded bg-success/10 px-2 py-0.5 text-small font-medium text-success">
            启用
          </span>
        ) : (
          <span className="inline-flex rounded bg-destructive/10 px-2 py-0.5 text-small font-medium text-destructive">
            禁用
          </span>
        ),
    },
    {
      key: "actions",
      title: "操作",
      width: "120px",
      render: (u) => (
        <div className="flex gap-1">
          <Button size="sm" variant="ghost" onClick={() => openEdit(u)}>
            <Pencil className="h-3.5 w-3.5" />
          </Button>
          {!u.is_superuser && (
            <Button size="sm" variant="ghost" onClick={() => deleteUser(u.id)}>
              <Trash2 className="h-3.5 w-3.5 text-destructive" />
            </Button>
          )}
        </div>
      ),
    },
  ];

  return (
    <div className="space-y-8">
      <PageHeader
        eyebrow="01 / 系统"
        title="用户管理"
        description="管理平台用户账号、状态与权限"
        actions={
          <div className="flex items-center gap-2.5">
            <SearchInput
              placeholder="搜索用户名/邮箱"
              value={keyword}
              onChange={(e) => setKeyword(e.target.value)}
            />
            <Button onClick={openCreate}>
              <Plus className="h-4 w-4" /> 新建用户
            </Button>
          </div>
        }
      />

      <BulkToolbar selection={bulk} actions={[
        { label: "批量启用", eligible: (row) => !row.is_active,
          confirm: (rows) => `确定启用所选 ${rows.length} 个用户？`,
          run: (row) => updateUser(row.id, { is_active: true }) },
        { label: "批量禁用", danger: true,
          eligible: (row) => !row.is_superuser && row.id !== currentUser?.id && row.is_active,
          confirm: (rows) => `确定禁用所选 ${rows.length} 个用户？超级管理员和当前账号不参与此操作。`,
          run: (row) => updateUser(row.id, { is_active: false }) },
        { label: "批量删除", danger: true,
          eligible: (row) => !row.is_superuser && row.id !== currentUser?.id,
          confirm: (rows) => `确定永久删除所选 ${rows.length} 个用户？超级管理员和当前账号不参与此操作，删除无法撤销。`,
          run: (row) => deleteUser(row.id) },
      ]} />

      {isLoading ? (
        <Card className="p-10 text-center text-small text-muted-foreground">加载中…</Card>
      ) : !users || users.length === 0 ? (
        <EmptyState
          title="还没有用户"
          action={
            <Button onClick={openCreate}>
              <Plus className="h-4 w-4" /> 新建用户
            </Button>
          }
        />
      ) : (
        <Table columns={columns} data={users} selection={bulk} />
      )}

      <Modal
        open={open}
        onClose={() => setOpen(false)}
        title={editing ? "编辑用户" : "新建用户"}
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
          {submitError && <ErrorBanner>{submitError}</ErrorBanner>}
          <Field
            label="用户名"
            required
            error={fieldErrors.username}
          >
            <Input
              className="w-full"
              value={form.username}
              disabled={!!editing}
              error={!!fieldErrors.username}
              onChange={(e) => {
                setForm({ ...form, username: e.target.value });
                if (fieldErrors.username) setFieldErrors((p) => ({ ...p, username: "" }));
              }}
              placeholder="登录用户名"
            />
          </Field>
          <Field label="邮箱" required error={fieldErrors.email}>
            <Input
              className="w-full"
              type="text"
              value={form.email}
              error={!!fieldErrors.email}
              onChange={(e) => {
                setForm({ ...form, email: e.target.value });
                if (fieldErrors.email) setFieldErrors((p) => ({ ...p, email: "" }));
              }}
            />
          </Field>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">昵称</label>
            <Input
              className="w-full"
              value={form.nickname}
              onChange={(e) => setForm({ ...form, nickname: e.target.value })}
            />
          </div>
          <Field label="部门">
            {/* 值为空串 = 未分配（null）。部门列表登录即可读，不必再卡权限。 */}
            <Select
              className="w-full"
              value={form.department_id}
              onChange={(e) => setForm({ ...form, department_id: e.target.value })}
            >
              <option value="">未分配（不归属任何部门）</option>
              {(departments ?? []).map((d) => (
                <option key={d.id} value={String(d.id)}>
                  {d.name}
                </option>
              ))}
            </Select>
          </Field>
          <Field
            label={editing ? "密码（留空则不修改）" : "密码"}
            required={!editing}
            error={fieldErrors.password}
          >
            <Input
              className="w-full"
              type="password"
              value={form.password}
              error={!!fieldErrors.password}
              onChange={(e) => {
                setForm({ ...form, password: e.target.value });
                if (fieldErrors.password) setFieldErrors((p) => ({ ...p, password: "" }));
              }}
            />
          </Field>
          <Field
            label="确认密码"
            required={!editing}
            error={fieldErrors.confirmPassword}
          >
            <Input
              className="w-full"
              type="password"
              value={form.confirmPassword}
              error={!!fieldErrors.confirmPassword}
              onChange={(e) => {
                setForm({ ...form, confirmPassword: e.target.value });
                if (fieldErrors.confirmPassword)
                  setFieldErrors((p) => ({ ...p, confirmPassword: "" }));
              }}
              placeholder={editing ? "如需改密码请再次输入" : "再次输入密码"}
            />
          </Field>
          <div>
            <label className="mb-1.5 flex items-center gap-1 text-small text-muted-foreground">
              角色
              {!(editing && editing.is_superuser) && <span className="text-destructive">*</span>}
            </label>
            {editing?.is_superuser ? (
              <p className="rounded-md border border-warning/30 bg-warning/10 px-3 py-2 text-small text-warning">
                超级管理员角色仅超管可改，此处不可调整。
              </p>
            ) : !roles || roles.length === 0 ? (
              <p className="rounded-md border border-border bg-muted px-3 py-2 text-small text-muted-foreground">
                暂无可用角色，请先到「角色管理」创建。
              </p>
            ) : (
              <div className="flex flex-wrap gap-2">
                {roles.map((r) => {
                  const checked = roleIds.includes(r.id);
                  return (
                    <label data-ui-control="segmented"
                      key={r.id}
                      className={
                        "inline-flex cursor-pointer items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-small transition-colors " +
                        (checked
                          ? "border-accent bg-accent/10 text-foreground"
                          : "border-border text-muted-foreground hover:border-ring")
                      }
                    >
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={(e) => {
                          setRoleIds((prev) =>
                            e.target.checked ? [...prev, r.id] : prev.filter((id) => id !== r.id)
                          );
                          if (fieldErrors.roles) setFieldErrors((p) => ({ ...p, roles: "" }));
                        }}
                        className="accent-foreground"
                      />
                      {r.name}
                      {r.description && (
                        <span className="text-caption text-faint-foreground">· {r.description}</span>
                      )}
                    </label>
                  );
                })}
              </div>
            )}
            {fieldErrors.roles && (
              <p role="alert" className="mt-1 text-caption text-destructive">
                {fieldErrors.roles}
              </p>
            )}
            <p className="mt-1.5 text-caption text-faint-foreground">
              可多选，覆盖式保存。角色的「权限点」决定该用户能访问的菜单与操作。
            </p>
          </div>
        </div>
      </Modal>
    </div>
  );
}
