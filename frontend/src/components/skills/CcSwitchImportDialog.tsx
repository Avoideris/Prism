"use client";

/**
 * cc-switch 导入弹窗（§3.1）：预览 → 勾选 → 导入，Key 全程只显示掩码。
 * 状态与请求全部内聚在本组件；open 控制挂载，关闭即卸载重置。
 */
import { useEffect, useState } from "react";
import { AlertTriangle, Download, Loader2 } from "lucide-react";
import { Button, Input, Modal, Switch } from "@/components/ui";
import { importCCSwitch, type CCSwitchPreview } from "@/lib/hooks";

export function CcSwitchImportDialog({
  open,
  onClose,
}: {
  open: boolean;
  onClose: () => void;
}) {
  const [ccOpen, setCcOpen] = useState(false);
  const [ccPath, setCcPath] = useState("");
  const [ccPreview, setCcPreview] = useState<CCSwitchPreview | null>(null);
  const [ccPicked, setCcPicked] = useState<Set<string>>(new Set());
  const [ccProxy, setCcProxy] = useState(false);
  const [ccOverwrite, setCcOverwrite] = useState(false);
  const [ccBusy, setCcBusy] = useState(false);
  const [ccError, setCcError] = useState("");
  const [ccDone, setCcDone] = useState("");
  // 打开弹窗即自动读取 cc-switch（沿用原 openCcImport 的行为：留空自动找默认路径）
  useEffect(() => {
    if (open) void runCcPreview("");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  async function runCcPreview(path: string) {
    setCcBusy(true);
    setCcError("");
    setCcDone("");
    try {
      const { data } = await importCCSwitch({ path, dry_run: true });
      setCcPreview(data);
      setCcPicked(new Set(data.items.filter((i) => i.status === "new").map((i) => i.ref)));
    } catch (e) {
      setCcPreview(null);
      setCcError(e instanceof Error ? e.message : "读取 cc-switch 失败");
    } finally {
      setCcBusy(false);
    }
  }

  async function handleCcImport() {
    if (!ccPreview) return;
    setCcBusy(true);
    setCcError("");
    try {
      const { message, data } = await importCCSwitch({
        path: ccPath,
        dry_run: false,
        selected: Array.from(ccPicked),
        include_proxy: ccProxy,
        on_conflict: ccOverwrite ? "update" : "skip",
      });
      setCcPreview(data);
      setCcDone(message);
    } catch (e) {
      setCcError(e instanceof Error ? e.message : "导入失败");
    } finally {
      setCcBusy(false);
    }
  }

  function toggleCcPick(ref: string) {
    setCcPicked((prev) => {
      const next = new Set(prev);
      if (next.has(ref)) next.delete(ref);
      else next.add(ref);
      return next;
    });
  }

  return (
    <>
      {/* cc-switch 导入弹窗（§3.1）：预览 → 勾选 → 导入，Key 全程只显示掩码 */}
    <Modal
        open={open}
        onClose={onClose}
        title="从 cc-switch 导入大模型配置"
        width="max-w-3xl"
        footer={
          <>
            <Button variant="default" onClick={onClose}>
              关闭
            </Button>
            <Button
              onClick={handleCcImport}
              disabled={ccBusy || !ccPreview || (ccPicked.size === 0 && !ccProxy)}
            >
              {ccBusy ? (
                <>
                  <Loader2 className="h-4 w-4 animate-spin" /> 处理中…
                </>
              ) : (
                <>
                  <Download className="h-4 w-4" /> 导入所选 {ccPicked.size} 项
                </>
              )}
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">
              cc-switch 数据文件（留空自动找 ~/.cc-switch/cc-switch.db）
            </label>
            <div className="flex items-center gap-2">
              <Input
                className="w-full"
                value={ccPath}
                onChange={(e) => setCcPath(e.target.value)}
                placeholder="C:\Users\你\.cc-switch\cc-switch.db 或 config.json"
              />
              <Button variant="default" onClick={() => void runCcPreview(ccPath)} disabled={ccBusy}>
                重新读取
              </Button>
            </div>
            {/* 明说只读：cc-switch 是用户切模型的命门，得让人放心点这个按钮 */}
            <p className="mt-1.5 text-caption text-faint-foreground">
              只读打开，不会修改 cc-switch 的任何数据。目前支持 claude 与 openclaw 两类条目。
            </p>
          </div>

          {/* 这条警告不能省：导入等于把中转密钥复制成第二份，用户有权在点之前知道 */}
          <div className="flex gap-2 rounded-lg border border-warning/30 bg-warning/8 px-3 py-2.5 text-caption text-foreground">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-warning" />
            <span>
              导入后，密钥将复制到 Prism 数据库（明文存储）。cc-switch 里后续改了密钥不会自动同步过来，
              需要重新导入；在 Prism 删除配置也不影响 cc-switch。
            </span>
          </div>

          {ccError && (
            <p className="rounded-lg bg-destructive/8 px-3 py-2 text-small text-destructive">{ccError}</p>
          )}
          {ccDone && (
            <p className="rounded-lg bg-success/8 px-3 py-2 text-small text-success">{ccDone}</p>
          )}

          {ccBusy && !ccPreview ? (
            <div className="flex items-center justify-center py-10 text-muted-foreground">
              <Loader2 className="mr-2 h-5 w-5 animate-spin" /> 读取中…
            </div>
          ) : ccPreview ? (
            <>
              <div className="max-h-72 overflow-auto rounded-lg border border-border">
                {/* min-w 是给窄屏的：不给的话 4 列会被挤成每列三四个字宽，地址和原因全折成竖条。
                    外层 overflow-auto 会把它变成"框内横向滑动"，不会顶出页面级横向溢出。 */}
                <table className="w-full min-w-[560px] text-small">
                  <thead className="sticky top-0 bg-muted/60 text-caption text-muted-foreground">
                    <tr>
                      <th className="w-8 px-2 py-2" />
                      <th className="px-2 py-2 text-left">名称 / 来源</th>
                      <th className="px-2 py-2 text-left">模型</th>
                      <th className="px-2 py-2 text-left">地址 / 密钥</th>
                      <th className="px-2 py-2 text-left">状态</th>
                    </tr>
                  </thead>
                  <tbody>
                    {ccPreview.items.map((item) => {
                      const pickable = item.status !== "needs_review";
                      return (
                        <tr key={item.ref} className="border-t border-border align-top">
                          <td className="px-2 py-2">
                            <input
                              type="checkbox"
                              className="accent-foreground"
                              aria-label={`选择 ${item.name}`}
                              checked={ccPicked.has(item.ref)}
                              disabled={!pickable}
                              onChange={() => toggleCcPick(item.ref)}
                            />
                          </td>
                          <td className="px-2 py-2">
                            <div className="font-medium text-foreground">{item.name}</div>
                            <div className="text-caption text-faint-foreground">
                              {item.app_type}
                              {item.in_failover_queue && " · 在转移队列"}
                            </div>
                          </td>
                          <td className="whitespace-nowrap px-2 py-2 text-muted-foreground">
                            {item.model || "—"}
                          </td>
                          <td className="px-2 py-2">
                            <div className="break-all text-muted-foreground">{item.base_url || "—"}</div>
                            {/* 只显示后端给的掩码串，前端从头到尾拿不到明文 */}
                            <div className="text-caption text-faint-foreground">
                              {item.key_masked || "未填密钥"}
                            </div>
                          </td>
                          <td className="px-2 py-2">
                            <span
                              className={
                                item.status === "new"
                                  ? "text-success"
                                  : item.status === "exists"
                                    ? "text-muted-foreground"
                                    : "text-warning"
                              }
                            >
                              {item.status === "new"
                                ? "可导入"
                                : item.status === "exists"
                                  ? "已存在"
                                  : "需处理"}
                            </span>
                            {item.reason && (
                              <div className="text-caption text-faint-foreground">{item.reason}</div>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
              <p className="text-caption text-muted-foreground">
                共 {ccPreview.counts.total} 条：可导入 {ccPreview.counts.new}、已存在{" "}
                {ccPreview.counts.exists}、需处理 {ccPreview.counts.needs_review}。
                导入项排在手工配置之后，不会顶掉你已排好的转移顺序，也不会改动默认模型。
              </p>
              {/* 收窄掉的条目要如实报数：cc-switch 里往往还有 codex/gemini，
                  不说一声用户会以为平台读漏了，转头去查"为什么少了几条" */}
              {ccPreview.skipped_app_types && Object.keys(ccPreview.skipped_app_types).length > 0 && (
                <p className="text-caption text-faint-foreground">
                  另有{" "}
                  {Object.entries(ccPreview.skipped_app_types)
                    .map(([type, n]) => `${type} ${n} 条`)
                    .join("、")}
                  未列出：这些走的不是 Anthropic Messages 协议，Prism 暂无对应调用分支。
                </p>
              )}

              <div className="space-y-3 rounded-lg border border-border px-3 py-2.5">
                <div className="flex items-center justify-between gap-4">
                  <div>
                    <div className="text-small text-foreground">覆盖已存在的同名/同地址配置</div>
                    <div className="text-caption text-faint-foreground">
                      关闭时「已存在」的条目直接跳过；打开则用 cc-switch 的地址、模型与密钥更新它们。
                    </div>
                  </div>
                  <Switch label="覆盖已存在" checked={ccOverwrite} onChange={setCcOverwrite} />
                </div>
                <div className="flex items-center justify-between gap-4 border-t border-border pt-3">
                  <div>
                    <div className="text-small text-foreground">同时加入 cc-switch 本地代理作为底座</div>
                    <div className="text-caption text-faint-foreground">
                      {ccPreview.proxy.available
                        ? `走 ${ccPreview.proxy.base_url}，由 cc-switch 统一记账并做上游切换。`
                        : "未在 cc-switch 中找到 claude 的代理配置。"}
                    </div>
                    {/* 两个开关只要有一个没开，代理端口就是拒连——必须把原因摆出来，
                        否则用户加完这条配置只会看到「模型调用失败」，查不到症结 */}
                    {ccPreview.proxy.available && !ccPreview.proxy.running && (
                      <div className="mt-1 flex gap-1.5 text-caption text-warning">
                        <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                        <span>{ccPreview.proxy.reason}</span>
                      </div>
                    )}
                  </div>
                  <Switch
                    label="加入本地代理"
                    checked={ccProxy}
                    onChange={setCcProxy}
                    disabled={!ccPreview.proxy.available}
                  />
                </div>
              </div>
            </>
          ) : null}
        </div>
    </Modal>
    </>
  );
}

