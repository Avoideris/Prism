"use client";

import { useState } from "react";
import { Plus, Trash2, Send, Mail, MessageSquare, Loader2, CheckCircle2, XCircle } from "lucide-react";
import {
  PageHeader,
  Button,
  Card,
  Input,
  Select,
  Modal,
  EmptyState,
  Table,
  type Column,
} from "@/components/ui";
import {
  useNotifyConfigs,
  createNotify,
  deleteNotify,
  testNotify,
  type NotifyItem,
} from "@/lib/hooks";

const CHANNELS = [
  { value: "email", label: "邮箱 (SMTP)", icon: Mail },
  { value: "dingtalk", label: "钉钉机器人", icon: MessageSquare },
  { value: "feishu", label: "飞书机器人", icon: MessageSquare },
];

export default function NotificationsPage() {
  const { data: configs, isLoading } = useNotifyConfigs();
  const [open, setOpen] = useState(false);
  const [channel, setChannel] = useState("email");
  const [testing, setTesting] = useState<number | null>(null);
  const [testMsg, setTestMsg] = useState<Record<number, { ok: boolean; msg: string }>>({});

  const [form, setForm] = useState({
    name: "",
    host: "",
    port: 465,
    username: "",
    password: "",
    to: "",
    webhook: "",
    secret: "",
  });

  async function handleCreate() {
    if (!form.name.trim()) return;
    const config =
      channel === "email"
        ? { host: form.host, port: form.port, username: form.username, password: form.password, to: form.to }
        : { webhook: form.webhook, secret: form.secret };

    await createNotify({ name: form.name, channel, config });
    setOpen(false);
    setForm({ name: "", host: "", port: 465, username: "", password: "", to: "", webhook: "", secret: "" });
  }

  async function handleTest(id: number) {
    setTesting(id);
    try {
      const res = await testNotify(id);
      setTestMsg((prev) => ({ ...prev, [id]: { ok: res.data.success, msg: res.message } }));
    } catch (e) {
      setTestMsg((prev) => ({
        ...prev,
        [id]: { ok: false, msg: e instanceof Error ? e.message : "发送失败" },
      }));
    } finally {
      setTesting(null);
    }
  }

  const columns: Column<NotifyItem>[] = [
    {
      key: "name",
      title: "配置名称",
      render: (n) => {
        const ch = CHANNELS.find((c) => c.value === n.channel);
        const Icon = ch?.icon ?? Mail;
        return (
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded-md bg-muted text-foreground">
              <Icon className="h-4 w-4" />
            </div>
            <span className="font-medium text-foreground">{n.name}</span>
          </div>
        );
      },
    },
    {
      key: "channel",
      title: "渠道",
      render: (n) => (
        <span className="inline-flex rounded bg-muted px-2 py-0.5 text-small font-medium text-muted-foreground">
          {CHANNELS.find((c) => c.value === n.channel)?.label ?? n.channel}
        </span>
      ),
    },
    {
      key: "target",
      title: "目标",
      render: (n) => {
        const cfg = n.config as Record<string, unknown>;
        const target = (cfg.to as string) || (cfg.webhook as string) || "—";
        return (
          <span className="font-mono text-small text-muted-foreground">
            {target.length > 40 ? target.slice(0, 40) + "…" : target}
          </span>
        );
      },
    },
    {
      key: "enabled",
      title: "状态",
      width: "80px",
      render: (n) =>
        n.enabled ? (
          <span className="inline-flex rounded bg-success/10 px-2 py-0.5 text-small font-medium text-success">
            启用
          </span>
        ) : (
          <span className="inline-flex rounded bg-muted px-2 py-0.5 text-small text-muted-foreground">
            禁用
          </span>
        ),
    },
    {
      key: "testResult",
      title: "测试结果",
      render: (n) => {
        const r = testMsg[n.id];
        if (!r) return <span className="text-small text-muted-foreground">未测试</span>;
        return (
          <span
            className={
              "inline-flex items-center gap-1 text-small " +
              (r.ok ? "text-success" : "text-destructive")
            }
            title={r.msg}
          >
            {r.ok ? <CheckCircle2 className="h-3.5 w-3.5" /> : <XCircle className="h-3.5 w-3.5" />}
            {r.msg.length > 20 ? r.msg.slice(0, 20) + "…" : r.msg}
          </span>
        );
      },
    },
    {
      key: "actions",
      title: "操作",
      width: "150px",
      render: (n) => (
        <div className="flex gap-1.5">
          <Button size="sm" variant="default" onClick={() => handleTest(n.id)} disabled={testing === n.id}>
            {testing === n.id ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Send className="h-3.5 w-3.5" />}
            测试
          </Button>
          <Button size="sm" variant="ghost" onClick={() => deleteNotify(n.id)}>
            <Trash2 className="h-3.5 w-3.5 text-destructive" />
          </Button>
        </div>
      ),
    },
  ];

  return (
    <div className="space-y-10 lg:space-y-14">
      <PageHeader
        eyebrow="02 / 执行"
        title="通知配置"
        description="配置测试结果通知渠道，支持邮箱、钉钉、飞书"
        actions={
          <Button onClick={() => setOpen(true)}>
            <Plus className="h-4 w-4" /> 新建通知
          </Button>
        }
      />

      {isLoading ? (
        <Card className="p-10 text-center text-small text-muted-foreground">加载中…</Card>
      ) : !configs || configs.length === 0 ? (
        <EmptyState
          title="还没有通知配置"
          action={
            <Button onClick={() => setOpen(true)}>
              <Plus className="h-4 w-4" /> 新建通知
            </Button>
          }
        />
      ) : (
        <Table columns={columns} data={configs} />
      )}

      <Modal
        open={open}
        onClose={() => setOpen(false)}
        title="新建通知配置"
        footer={
          <>
            <Button variant="default" onClick={() => setOpen(false)}>
              取消
            </Button>
            <Button onClick={handleCreate}>保存</Button>
          </>
        }
      >
        <div className="space-y-4">
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">配置名称</label>
            <Input
              className="w-full"
              value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })}
              placeholder="如：测试团队钉钉群"
            />
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">通知渠道</label>
            <Select className="w-full" value={channel} onChange={(e) => setChannel(e.target.value)}>
              {CHANNELS.map((c) => (
                <option key={c.value} value={c.value}>
                  {c.label}
                </option>
              ))}
            </Select>
          </div>

          {channel === "email" ? (
            <>
              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                <div>
                  <label className="mb-1.5 block text-small text-muted-foreground">SMTP 服务器</label>
                  <Input
                    className="w-full"
                    value={form.host}
                    onChange={(e) => setForm({ ...form, host: e.target.value })}
                    placeholder="smtp.qq.com"
                  />
                </div>
                <div>
                  <label className="mb-1.5 block text-small text-muted-foreground">端口</label>
                  <Input
                    type="number"
                    className="w-full"
                    value={form.port}
                    onChange={(e) => setForm({ ...form, port: Number(e.target.value) })}
                  />
                </div>
              </div>
              <div>
                <label className="mb-1.5 block text-small text-muted-foreground">发件邮箱</label>
                <Input
                  className="w-full"
                  value={form.username}
                  onChange={(e) => setForm({ ...form, username: e.target.value })}
                />
              </div>
              <div>
                <label className="mb-1.5 block text-small text-muted-foreground">授权码 / 密码</label>
                <Input
                  type="password"
                  className="w-full"
                  value={form.password}
                  onChange={(e) => setForm({ ...form, password: e.target.value })}
                />
              </div>
              <div>
                <label className="mb-1.5 block text-small text-muted-foreground">收件人（多个用逗号分隔）</label>
                <Input
                  className="w-full"
                  value={form.to}
                  onChange={(e) => setForm({ ...form, to: e.target.value })}
                />
              </div>
            </>
          ) : (
            <>
              <div>
                <label className="mb-1.5 block text-small text-muted-foreground">Webhook 地址</label>
                <Input
                  className="w-full"
                  value={form.webhook}
                  onChange={(e) => setForm({ ...form, webhook: e.target.value })}
                  placeholder="机器人 Webhook URL"
                />
              </div>
              <div>
                <label className="mb-1.5 block text-small text-muted-foreground">加签密钥（可选）</label>
                <Input
                  className="w-full"
                  value={form.secret}
                  onChange={(e) => setForm({ ...form, secret: e.target.value })}
                />
              </div>
            </>
          )}
        </div>
      </Modal>
    </div>
  );
}
