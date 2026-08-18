"use client";

import { useState } from "react";
import { Plus, Trash2, Pencil, UserCircle, ShieldCheck } from "lucide-react";
import {
  PageHeader,
  Button,
  Card,
  Input,
  Modal,
  Table,
  EmptyState,
  SearchInput,
  type Column,
} from "@/components/ui";
import {
  useUsers,
  useRoles,
  createUser,
  updateUser,
  deleteUser,
  setUserRoles,
  type SysUser,
} from "@/lib/hooks";

export default function UsersPage() {
  const [keyword, setKeyword] = useState("");
  const { data: users, isLoading } = useUsers(keyword || undefined);
  const { data: roles } = useRoles();

  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState<SysUser | null>(null);
  const [form, setForm] = useState({
    username: "",
    email: "",
    password: "",
    nickname: "",
  });
  // 角色 ID 多选（编辑态从用户已绑角色回填；新建态空）
  const [roleIds, setRoleIds] = useState<number[]>([]);

  function openCreate() {
    setEditing(null);
    setForm({ username: "", email: "", password: "", nickname: "" });
    setRoleIds([]);
    setOpen(true);
  }

  function openEdit(u: SysUser) {
    setEditing(u);
    setForm({ username: u.username, email: u.email, password: "", nickname: u.nickname ?? "" });
    setRoleIds((u.roles ?? []).map((r) => r.id));
    setOpen(true);
  }

  async function handleSubmit() {
    if (editing) {
      const payload: Record<string, unknown> = {
        email: form.email,
        nickname: form.nickname,
      };
      if (form.password) payload.password = form.password;
      await updateUser(editing.id, payload);
      // 角色绑定：覆盖式设置（超管角色后端拒绝普通管理员改动，会抛错，此处独立 try 不阻断资料保存）
      try {
        await setUserRoles(editing.id, editing.is_superuser ? (editing.roles ?? []).map((r) => r.id) : roleIds);
      } catch {
        alert("角色保存失败（超管角色仅超管可改）");
      }
    } else {
      if (!form.username.trim() || !form.email.trim() || !form.password) return;
      const created = await createUser(form);
      try {
        await setUserRoles(created.id, roleIds);
      } catch {
        alert("用户已创建，但角色分配失败，请稍后编辑分配");
      }
    }
    setOpen(false);
  }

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
        <Table columns={columns} data={users} />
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
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">用户名</label>
            <Input
              className="w-full"
              value={form.username}
              disabled={!!editing}
              onChange={(e) => setForm({ ...form, username: e.target.value })}
              placeholder="登录用户名"
            />
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">邮箱</label>
            <Input
              className="w-full"
              type="email"
              value={form.email}
              onChange={(e) => setForm({ ...form, email: e.target.value })}
            />
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">昵称</label>
            <Input
              className="w-full"
              value={form.nickname}
              onChange={(e) => setForm({ ...form, nickname: e.target.value })}
            />
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">
              密码 {editing && <span className="text-faint-foreground">（留空则不修改）</span>}
            </label>
            <Input
              className="w-full"
              type="password"
              value={form.password}
              onChange={(e) => setForm({ ...form, password: e.target.value })}
            />
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">角色</label>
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
                    <label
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
                        onChange={(e) =>
                          setRoleIds((prev) =>
                            e.target.checked ? [...prev, r.id] : prev.filter((id) => id !== r.id)
                          )
                        }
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
            <p className="mt-1.5 text-caption text-faint-foreground">
              可多选，覆盖式保存。角色的「权限点」决定该用户能访问的菜单与操作。
            </p>
          </div>
        </div>
      </Modal>
    </div>
  );
}
