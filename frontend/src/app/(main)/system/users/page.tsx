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
  createUser,
  updateUser,
  deleteUser,
  type SysUser,
} from "@/lib/hooks";

export default function UsersPage() {
  const [keyword, setKeyword] = useState("");
  const { data: users, isLoading } = useUsers(keyword || undefined);

  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState<SysUser | null>(null);
  const [form, setForm] = useState({
    username: "",
    email: "",
    password: "",
    nickname: "",
  });

  function openCreate() {
    setEditing(null);
    setForm({ username: "", email: "", password: "", nickname: "" });
    setOpen(true);
  }

  function openEdit(u: SysUser) {
    setEditing(u);
    setForm({ username: u.username, email: u.email, password: "", nickname: u.nickname ?? "" });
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
    } else {
      if (!form.username.trim() || !form.email.trim() || !form.password) return;
      await createUser(form);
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
        ) : (
          <span className="inline-flex items-center gap-1 rounded bg-muted px-2 py-0.5 text-small font-medium text-muted-foreground">
            <UserCircle className="h-3.5 w-3.5" /> 普通用户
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
        </div>
      </Modal>
    </div>
  );
}
