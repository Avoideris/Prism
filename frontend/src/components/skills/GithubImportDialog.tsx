"use client";

/**
 * GitHub 导入 Skills 弹框：链接 + 可选自定义名称/描述。
 * 表单状态与提交内聚在本组件；实际导入通过 onImport 回调交给父层
 * （父层负责进度条与失败提示），resolve 后本组件自清表单并关闭。
 */
import { useState } from "react";
import { Download, Loader2 } from "lucide-react";
import { Button, Input, Modal } from "@/components/ui";
import { error as toastError } from "@/lib/toast";

export function GithubImportDialog({
  open,
  onClose,
  onImport,
}: {
  open: boolean;
  onClose: () => void;
  /** 抛错 = 导入失败（父层已做进度收尾，本组件负责提示） */
  onImport: (params: { url: string; description?: string; name?: string }) => Promise<void>;
}) {
  const [form, setForm] = useState({ url: "", description: "", name: "" });
  const [importing, setImporting] = useState(false);

  async function handleImport() {
    if (!form.url.trim()) return;
    setImporting(true);
    try {
      await onImport({
        url: form.url.trim(),
        description: form.description.trim() || undefined,
        name: form.name.trim() || undefined,
      });
      setForm({ url: "", description: "", name: "" });
      onClose();
    } catch (e) {
      toastError("导入失败:" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setImporting(false);
    }
  }

  return (
    <Modal
      open={open}
      onClose={onClose}
      title="从 GitHub 导入 Skills"
      footer={
        <>
          <Button variant="default" onClick={onClose}>
            取消
          </Button>
          <Button onClick={handleImport} disabled={importing || !form.url.trim()}>
            {importing ? (
              <>
                <Loader2 className="h-4 w-4 animate-spin" /> 导入中…
              </>
            ) : (
              <>
                <Download className="h-4 w-4" /> 下载导入
              </>
            )}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        <div>
          <label className="mb-1.5 block text-small text-muted-foreground">GitHub 链接或仓库名</label>
          <Input
            className="w-full"
            value={form.url}
            onChange={(e) => setForm({ ...form, url: e.target.value })}
            placeholder="https://github.com/owner/repo 或 owner/repo"
          />
        </div>
        <div>
          <label className="mb-1.5 block text-small text-muted-foreground">技能名称(可选)</label>
          <Input
            className="w-full"
            value={form.name}
            onChange={(e) => setForm({ ...form, name: e.target.value })}
            placeholder="不填则使用技能自带的名称"
          />
        </div>
        <div>
          <label className="mb-1.5 block text-small text-muted-foreground">描述(可选)</label>
          <Input
            className="w-full"
            value={form.description}
            onChange={(e) => setForm({ ...form, description: e.target.value })}
            placeholder="技能用途说明"
          />
        </div>
        <p className="text-caption text-faint-foreground">
          完整链接 / owner/repo / git@ SSH 地址均可。后端会尝试 git clone,失败则降级为登记。仓库含多个技能时自定义名称不生效(按仓库名单落库)。
        </p>
      </div>
    </Modal>
  );
}
