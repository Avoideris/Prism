"use client";

/**
 * 新建性能测试计划弹框：计划名 + 描述 + CPU 采集方式（SSH 直连 / HTTP 端点）。
 * 表单状态与校验内聚在本组件；创建请求通过 onCreate 回调交给父层（父层刷新列表）。
 */
import { useState } from "react";
import { Button, Field, Input, Modal, Textarea, Segmented } from "@/components/ui";
import { error as toastError } from "@/lib/toast";

export interface PlanFormValue {
  name: string;
  description: string;
  metrics_url: string;
  collector: "ssh" | "url";
  ssh_host: string;
  ssh_port: string;
  ssh_username: string;
  ssh_password: string;
  ssh_key_path: string;
}

export const EMPTY_PLAN_FORM: PlanFormValue = {
  name: "", description: "", metrics_url: "",
  collector: "ssh",
  ssh_host: "", ssh_port: "22", ssh_username: "root", ssh_password: "",
  ssh_key_path: "",
};

export function PlanFormModal({
  open,
  onClose,
  onCreate,
}: {
  open: boolean;
  onClose: () => void;
  /** 抛错 = 创建失败（父层负责提示与列表刷新） */
  onCreate: (value: PlanFormValue) => Promise<void>;
}) {
  const [form, setForm] = useState<PlanFormValue>(EMPTY_PLAN_FORM);
  const [errors, setErrors] = useState<{ name?: string }>({});
  const [saving, setSaving] = useState(false);

  async function handleCreate() {
    if (!form.name.trim()) {
      setErrors({ name: "请输入计划名称" });
      return;
    }
    setErrors({});
    setSaving(true);
    try {
      await onCreate(form);
      setForm(EMPTY_PLAN_FORM);
      onClose();
    } catch (e) {
      toastError("创建失败：" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal
      open={open}
      onClose={onClose}
      title="新建性能测试计划"
      footer={
        <>
          <Button variant="default" onClick={onClose}>
            取消
          </Button>
          <Button onClick={handleCreate} disabled={saving}>
            {saving ? "保存中…" : "保存"}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        <Field label="计划名称" required error={errors.name}>
          <Input
            className="w-full"
            value={form.name}
            error={!!errors.name}
            onChange={(e) => {
              setForm({ ...form, name: e.target.value });
              if (errors.name) setErrors({});
            }}
            placeholder="如：登录接口压测"
          />
        </Field>
        <Field label="描述">
          <Textarea
            className="w-full"
            rows={2}
            value={form.description}
            onChange={(e) => setForm({ ...form, description: e.target.value })}
          />
        </Field>
        <Field label="CPU 采集方式（可选；压测结束后取一次）">
          <Segmented
            value={form.collector}
            onChange={(v) => setForm({ ...form, collector: v })}
            options={[
              { value: "ssh", label: "SSH 直连" },
              { value: "url", label: "HTTP 端点" },
            ]}
          />
          {form.collector === "ssh" ? (
            <div className="mt-2 grid grid-cols-2 gap-3">
              <div>
                <span className="mb-1 block text-caption text-muted-foreground">主机</span>
                <Input
                  className="w-full font-mono"
                  value={form.ssh_host}
                  onChange={(e) => setForm({ ...form, ssh_host: e.target.value })}
                  placeholder="被测服务器 IP"
                />
              </div>
              <div>
                <span className="mb-1 block text-caption text-muted-foreground">端口</span>
                <Input
                  type="number"
                  className="w-full"
                  value={form.ssh_port}
                  onChange={(e) => setForm({ ...form, ssh_port: e.target.value })}
                />
              </div>
              <div>
                <span className="mb-1 block text-caption text-muted-foreground">账号</span>
                <Input
                  className="w-full"
                  value={form.ssh_username}
                  onChange={(e) => setForm({ ...form, ssh_username: e.target.value })}
                />
              </div>
              <div>
                <span className="mb-1 block text-caption text-muted-foreground">密码（加密存储）</span>
                <Input
                  type="password"
                  className="w-full"
                  value={form.ssh_password}
                  onChange={(e) => setForm({ ...form, ssh_password: e.target.value })}
                />
              </div>
              <div className="col-span-2">
                <span className="mb-1 block text-caption text-muted-foreground">
                  私钥文件路径（可选，与密码二选一；后端服务器上的本地路径）
                </span>
                <Input
                  className="w-full font-mono"
                  value={form.ssh_key_path}
                  onChange={(e) => setForm({ ...form, ssh_key_path: e.target.value })}
                  placeholder="如 /app/backend/.sectors/id_rsa 或 C:\keys\id_rsa"
                />
              </div>
              <p className="col-span-2 text-caption text-muted-foreground">
                通过 SSH 在被测端跑 /proc/stat 采样算 CPU；压测期间每 2s 采一个点画 CPU 曲线；
                密码 Fernet 加密落库、永不回传；都配时密钥优先。
              </p>
            </div>
          ) : (
            <div className="mt-2">
              <Input
                className="w-full font-mono"
                value={form.metrics_url}
                onChange={(e) => setForm({ ...form, metrics_url: e.target.value })}
                placeholder={'http://被测端:port/metrics 返回 {"cpu": 0~100}'}
              />
              <p className="mt-1 text-caption text-muted-foreground">
                要求被测端先架好指标端点；拿不到时 CPU 如实标注未采集。
              </p>
            </div>
          )}
        </Field>
      </div>
    </Modal>
  );
}
