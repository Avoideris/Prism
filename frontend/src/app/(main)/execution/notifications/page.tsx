"use client";

import { useBulkSelection, BulkToolbar } from "@/components/ui/BulkActions";

import { useState } from "react";
import {
  Plus,
  Trash2,
  Send,
  Mail,
  MessageSquare,
  Loader2,
  CheckCircle2,
  XCircle,
  Pencil,
} from "lucide-react";
import {
  PageHeader,
  Button,
  Card,
  Input,
  Field,
  Textarea,
  Select,
  Modal,
  EmptyState,
  Table,
  type Column,
} from "@/components/ui";
import {
  useNotifyConfigs,
  useNotifyMeta,
  createNotify,
  updateNotify,
  deleteNotify,
  testNotify,
  type NotifyItem,
} from "@/lib/hooks";
import { error as toastError } from "@/lib/toast";

const CHANNELS = [
  { value: "email", label: "邮箱 (SMTP)", icon: Mail },
  { value: "dingtalk", label: "钉钉机器人", icon: MessageSquare },
  { value: "feishu", label: "飞书机器人", icon: MessageSquare },
  { value: "other", label: "其它方式", icon: MessageSquare },
];

// 渠道回显名：已知渠道用 label，未知渠道（自定义 channel）直接用原值。
function channelLabel(value: string): string {
  return CHANNELS.find((c) => c.value === value)?.label ?? value;
}

const EMPTY_FORM = {
  name: "",
  host: "",
  port: 465,
  username: "",
  password: "",
  to: "",
  webhook: "",
  secret: "",
  // —— 阈值规则与模板（存进 NotifyConfig.config，与渠道配置同一个自由 JSON）——
  when: "always",
  // 字符串而不是数字：空串与 0 是两件事（0 是"通过率低于 0 才通知"＝永不通知）。
  minPassRate: "",
  templateSuccess: "",
  templateFailure: "",
};

/** 规则摘要：列表里一眼看出这条配置"什么时候会响"。 */
function ruleSummary(
  cfg: Record<string, unknown>,
  whenLabels: Record<string, string>
): string {
  const when = typeof cfg.when === "string" && cfg.when ? cfg.when : "always";
  const parts = [whenLabels[when] ?? when];
  const rate = cfg.min_pass_rate;
  if (typeof rate === "number") parts.push(`通过率 < ${rate}%`);
  if (cfg.template_success || cfg.template_failure) parts.push("自定义模板");
  return parts.join(" · ");
}

export default function NotificationsPage() {
  const { data: configs, isLoading } = useNotifyConfigs();
  const bulk = useBulkSelection<NotifyItem>(isLoading ? [] : configs ?? [], "execution-notifications");
  // 规则/模板的可选值与占位符由后端给（`GET /notify/meta`），前端不抄词表。
  // 拿不到时退回空表：页面照常可用，只是下拉只剩当前值、占位符提示不显示。
  const { data: meta } = useNotifyMeta();
  const whenLabels = meta?.when_labels ?? {};
  const placeholders = meta?.placeholders ?? {};
  const [open, setOpen] = useState(false);
  const [editingId, setEditingId] = useState<number | null>(null);
  const [hasSecret, setHasSecret] = useState(false);
  const [channel, setChannel] = useState("email");
  const [saving, setSaving] = useState(false);
  const [nameErr, setNameErr] = useState("");
  const [testing, setTesting] = useState<number | null>(null);
  const [toggling, setToggling] = useState<number | null>(null);
  const [testMsg, setTestMsg] = useState<Record<number, { ok: boolean; msg: string }>>({});

  const [form, setForm] = useState(EMPTY_FORM);
  // 「其它方式」时用户自定义的渠道标识（如 wecom / http），存入 NotifyConfig.channel
  const [customChannel, setCustomChannel] = useState("");

  function openCreate() {
    setEditingId(null);
    setNameErr("");
    setHasSecret(false);
    setChannel("email");
    setCustomChannel("");
    setForm(EMPTY_FORM);
    setOpen(true);
  }

  function openEdit(n: NotifyItem) {
    const cfg = n.config as Record<string, unknown>;
    const known = CHANNELS.some((c) => c.value === n.channel && c.value !== "other");
    setEditingId(n.id);
    setNameErr("");
    setHasSecret(Boolean(cfg.has_secret));
    setChannel(known ? n.channel : "other");
    setCustomChannel(known ? "" : n.channel);
    setForm({
      name: n.name,
      host: (cfg.host as string) ?? "",
      port: Number(cfg.port ?? 465) || 465,
      username: (cfg.username as string) ?? "",
      password: "", // 后端已脱敏，留空表示不修改
      to: (cfg.to as string) ?? "",
      webhook: (cfg.webhook as string) ?? "",
      secret: "",
      // 老配置没有这几个键 → 落到默认值（每次都通知、不限通过率、用默认文案）
      when: typeof cfg.when === "string" && cfg.when ? cfg.when : "always",
      minPassRate: typeof cfg.min_pass_rate === "number" ? String(cfg.min_pass_rate) : "",
      templateSuccess: (cfg.template_success as string) ?? "",
      templateFailure: (cfg.template_failure as string) ?? "",
    });
    setOpen(true);
  }

  async function handleSubmit() {
    if (saving) return;
    if (!form.name.trim()) {
      setNameErr("请输入配置名称");
      return;
    }
    // 渠道：选「其它方式」时用用户填的自定义标识，否则用预设渠道值
    const finalChannel = channel === "other" ? (customChannel.trim() || "other") : channel;
    const channelConfig =
      channel === "email"
        ? { host: form.host, port: form.port, username: form.username, password: form.password, to: form.to }
        : { webhook: form.webhook, secret: form.secret };
    // 规则四个键**每次都发**（而不是只在非默认时发）：后端更新是 `{**old, **新}`，
    // 省略等于"保留旧值"——那样把"仅失败时通知"改回"每次都通知"就改不掉了。
    // 清空用 null / ""，两者在后端都读成"没配"。
    const rules = {
      when: form.when,
      min_pass_rate: form.minPassRate.trim() === "" ? null : Number(form.minPassRate),
      template_success: form.templateSuccess.trim(),
      template_failure: form.templateFailure.trim(),
    };
    const config = { ...channelConfig, ...rules };

    setSaving(true);
    try {
      if (editingId) {
        // 密码/密钥留空时后端保留原值，不会被清空
        await updateNotify(editingId, { name: form.name, channel: finalChannel, config });
      } else {
        await createNotify({ name: form.name, channel: finalChannel, config });
      }
      setOpen(false);
      setEditingId(null);
      setForm(EMPTY_FORM);
      setCustomChannel("");
    } catch (e) {
      toastError("保存失败：" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setSaving(false);
    }
  }

  async function handleToggle(n: NotifyItem) {
    setToggling(n.id);
    try {
      await updateNotify(n.id, { enabled: !n.enabled });
    } catch (e) {
      toastError("切换失败：" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setToggling(null);
    }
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
        const Icon = ch?.icon ?? MessageSquare;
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
          {channelLabel(n.channel)}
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
      key: "rule",
      title: "触发规则",
      render: (n) => (
        // 规则是"静默生效"的：不摆在列表里，用户只能点开编辑才知道这条配置什么时候会响。
        <span className="text-small text-muted-foreground">
          {ruleSummary(n.config as Record<string, unknown>, whenLabels)}
        </span>
      ),
    },
    {
      key: "enabled",
      title: "状态",
      width: "88px",
      render: (n) => (
        // 点击即启停（PUT /notify/{id}）
        <button
          onClick={() => handleToggle(n)}
          disabled={toggling === n.id}
          title={n.enabled ? "点击禁用" : "点击启用"}
          className={
            "inline-flex items-center gap-1 rounded px-2 py-0.5 text-small font-medium transition-colors disabled:opacity-50 " +
            (n.enabled
              ? "bg-success/10 text-success hover:bg-success/20"
              : "bg-muted text-muted-foreground hover:bg-muted/70")
          }
        >
          {toggling === n.id && <Loader2 className="h-3 w-3 animate-spin" />}
          {n.enabled ? "启用" : "禁用"}
        </button>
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
      width: "200px",
      render: (n) => (
        <div className="flex gap-1.5">
          <Button size="sm" variant="default" onClick={() => handleTest(n.id)} disabled={testing === n.id}>
            {testing === n.id ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Send className="h-3.5 w-3.5" />}
            测试
          </Button>
          <Button size="sm" variant="default" onClick={() => openEdit(n)}>
            <Pencil className="h-3.5 w-3.5" />
            编辑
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
          <Button onClick={openCreate}>
            <Plus className="h-4 w-4" /> 新建通知
          </Button>
        }
      />

      <BulkToolbar selection={bulk} actions={[
        { label: "批量启用", eligible: (row) => !row.enabled,
          confirm: (rows) => `确定启用所选 ${rows.length} 个通知配置？`,
          run: (row) => updateNotify(row.id, { enabled: true }) },
        { label: "批量停用", eligible: (row) => row.enabled,
          confirm: (rows) => `确定停用所选 ${rows.length} 个通知配置？已开始的执行不会因此中止。`,
          run: (row) => updateNotify(row.id, { enabled: false }) },
        { label: "批量删除", danger: true,
          confirm: (rows) => `确定永久删除所选 ${rows.length} 个通知配置？此操作无法撤销。`,
          run: (row) => deleteNotify(row.id) },
      ]} />

      {isLoading ? (
        <Card className="p-10 text-center text-small text-muted-foreground">加载中…</Card>
      ) : !configs || configs.length === 0 ? (
        <EmptyState
          title="还没有通知配置"
          action={
            <Button onClick={openCreate}>
              <Plus className="h-4 w-4" /> 新建通知
            </Button>
          }
        />
      ) : (
        <Table columns={columns} data={configs} selection={bulk} />
      )}

      <Modal
        open={open}
        onClose={() => setOpen(false)}
        title={editingId ? "编辑通知配置" : "新建通知配置"}
        footer={
          <>
            <Button variant="default" onClick={() => setOpen(false)}>
              取消
            </Button>
            <Button onClick={handleSubmit} disabled={saving || !form.name.trim()}>
              {saving ? "保存中…" : "保存"}
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          <Field label="配置名称" required error={nameErr}>
            <Input
              className="w-full"
              value={form.name}
              error={!!nameErr}
              onChange={(e) => {
                setForm({ ...form, name: e.target.value });
                if (nameErr) setNameErr("");
              }}
              placeholder="如：测试团队钉钉群"
            />
          </Field>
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

          {channel === "other" && (
            <div>
              <label className="mb-1.5 block text-small text-muted-foreground">渠道标识</label>
              <Input
                className="w-full"
                value={customChannel}
                onChange={(e) => setCustomChannel(e.target.value)}
                placeholder="如 wecom、http、自建 webhook 类型名"
              />
              <p className="mt-1.5 text-caption text-faint-foreground">
                该标识将存为渠道名。「等其它方式」按可扩展理解；后端暂未实现未知渠道的发送逻辑，配置可保存、列表可展示。
              </p>
            </div>
          )}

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
                  placeholder={editingId && hasSecret ? "留空表示保持原密码不变" : ""}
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
                  placeholder={editingId && hasSecret ? "留空表示保持原密钥不变" : ""}
                />
              </div>
            </>
          )}

          {/* —— 阈值规则与模板（§1.7）。存在 config 里，与渠道配置同一个自由 JSON —— */}
          <div className="border-t border-border pt-4">
            <div className="mb-3 text-small font-medium text-foreground">通知规则</div>
            <div className="space-y-4">
              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                <div>
                  <label className="mb-1.5 block text-small text-muted-foreground">什么时候通知</label>
                  <Select
                    className="w-full"
                    value={form.when}
                    onChange={(e) => setForm({ ...form, when: e.target.value })}
                  >
                    {(meta?.when_values ?? ["always", "failed", "passed"]).map((v) => (
                      <option key={v} value={v}>
                        {whenLabels[v] ?? v}
                      </option>
                    ))}
                  </Select>
                </div>
                <div>
                  <label className="mb-1.5 block text-small text-muted-foreground">
                    通过率低于此值才通知（%，留空不限）
                  </label>
                  <Input
                    type="number"
                    min={0}
                    max={100}
                    className="w-full"
                    value={form.minPassRate}
                    onChange={(e) => setForm({ ...form, minPassRate: e.target.value })}
                    placeholder="留空 = 不看通过率"
                  />
                </div>
              </div>
              <p className="text-caption text-faint-foreground">
                两个条件同时满足才发。想「失败就通知」选「仅失败时通知」；想「失败得多才打扰我」
                再填一个通过率阈值。
              </p>

              <div>
                <label className="mb-1.5 block text-small text-muted-foreground">
                  成功模板（留空用平台默认文案）
                </label>
                <Textarea
                  className="w-full"
                  rows={2}
                  value={form.templateSuccess}
                  onChange={(e) => setForm({ ...form, templateSuccess: e.target.value })}
                  placeholder="如：全绿 ✅ {name}（{passed}/{total}），耗时 {duration_ms} ms"
                />
              </div>
              <div>
                <label className="mb-1.5 block text-small text-muted-foreground">
                  失败模板（留空用平台默认文案）
                </label>
                <Textarea
                  className="w-full"
                  rows={2}
                  value={form.templateFailure}
                  onChange={(e) => setForm({ ...form, templateFailure: e.target.value })}
                  placeholder="如：❌ {name} 失败 {failed} 条，通过率 {pass_rate}%"
                />
              </div>
              {Object.keys(placeholders).length > 0 && (
                <p className="text-caption text-faint-foreground">
                  可用占位符：
                  {Object.entries(placeholders)
                    .map(([k, v]) => `{${k}} ${v}`)
                    .join("、")}
                </p>
              )}
            </div>
          </div>
        </div>
      </Modal>
    </div>
  );
}
