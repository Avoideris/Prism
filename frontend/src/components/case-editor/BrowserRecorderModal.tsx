"use client";

import { useCallback, useEffect, useState } from "react";
import { Circle, Loader2, Square, Video } from "lucide-react";
import { Button, Input, Modal } from "@/components/ui";
import {
  abortRecording,
  fetchRecorderCapabilities,
  listActiveRecordings,
  startBrowserRecording,
  type ActiveRecording,
} from "@/lib/hooks";
import { apiErrorMessage } from "@/lib/api";

/** 浏览器脚本录入 · 起录弹窗。
 *
 *  只负责「填名称/地址 + 选是否本机窗口 + 起录」这一步。点「打开浏览器并录制」后，
 *  起录成功即进入全屏录制页（/record/{id}），整场录制——
 *  实时画面、已录步骤、停止生成——都在那一页里进行，不再挤在这个弹窗里。
 *
 *  录制只有**一条路**（见后端 `api/v1/testdesign/recording.py`）：浏览器由后端在它自己那台
 *  机器上用 headless chromium 打开，画面经 CDP 出帧回显到实时页、输入反向转发回去。
 *  用户本机零安装，也不要求服务端有桌面。 */
export function BrowserRecorderModal({
  open,
  projectId,
  onClose,
  onStarted,
}: {
  open: boolean;
  projectId: number | null;
  onClose: () => void;
  /** 起录成功：把 recordingId 交给上层，由上层新开页签进入实时页。 */
  onStarted: (recordingId: string) => void;
}) {
  const [name, setName] = useState("录制 UI 用例");
  const [url, setUrl] = useState("https://www.baidu.com");
  // 在本机弹真实浏览器窗口、用户直接操作它（本地桌面部署的首选）；关掉则回到"画面在实时页里回显"。
  // 默认 false：这是个"后端那台机器有没有桌面"的事实问题，答案在后端，写死默认只会让
  // 容器部署的人每次都先撞一次 chromium 崩溃。打开弹窗时用能力位覆盖（见下面的 effect）。
  const [localWindow, setLocalWindow] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  /** 当前仍在进行的录制 + 并发上限：撞到上限时列出来让用户逐条停。 */
  const [active, setActive] = useState<ActiveRecording[]>([]);
  const [limit, setLimit] = useState(3);
  /** 正在停止的那场 id：按钮转圈用。 */
  const [stopping, setStopping] = useState<string | null>(null);

  const clearError = useCallback(() => setError(""), []);

  const refreshActive = useCallback(async () => {
    try {
      const res = await listActiveRecordings();
      setActive(res.items);
      setLimit(res.limit);
    } catch {
      // 列表拉不到不该挡住起录流程：静默，撞上限时后端 400 文案仍会提示
    }
  }, []);

  // 勾选框默认值由后端定：它才知道自己那台机器有没有桌面。取不到就不勾（最保守，且 start 那边也有兜底）。
  useEffect(() => {
    if (!open) return;
    let alive = true;
    void (async () => {
      try {
        const cap = await fetchRecorderCapabilities();
        if (alive) setLocalWindow(cap.visible_window);
      } catch {
        if (alive) setLocalWindow(false);
      }
    })();
    void refreshActive();
    return () => {
      alive = false;
    };
  }, [open, refreshActive]);

  /** 停掉某一场在录录制并刷新列表（清一个并发名额）。 */
  async function stopActive(id: string) {
    setStopping(id);
    clearError();
    try {
      await abortRecording(id);
      await refreshActive();
    } catch (e) {
      setError(apiErrorMessage(e, "停止录制失败"));
    } finally {
      setStopping(null);
    }
  }

  async function start() {
    if (!projectId || !name.trim() || !url.trim()) return;
    setBusy(true);
    clearError();
    try {
      const started = await startBrowserRecording({
        project_id: projectId,
        name: name.trim(),
        url: url.trim(),
        headless: !localWindow,
      });
      onStarted(started.id);
    } catch (e) {
      // 失败（尤其撞并发上限的 400）后刷新列表：让用户立刻看到「谁在占着」并逐条停。
      void refreshActive();
      setError(apiErrorMessage(e, "无法开始录制"));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal
      open={open}
      onClose={onClose}
      title="浏览器脚本录入"
      width="max-w-2xl"
      footer={
        <>
          <Button variant="default" onClick={onClose}>
            取消
          </Button>
          <Button onClick={start} disabled={busy || !projectId || !name.trim() || !url.trim()}>
            {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Circle className="h-4 w-4" />}
            打开浏览器并录制
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        <div>
          <label className="mb-1.5 block text-small text-muted-foreground">用例名称</label>
          <Input className="w-full" value={name} onChange={(e) => setName(e.target.value)} />
        </div>
        <div>
          <label className="mb-1.5 block text-small text-muted-foreground">录制地址</label>
          <Input className="w-full font-mono" value={url} onChange={(e) => setUrl(e.target.value)} />
        </div>
        <label className="flex cursor-pointer items-start gap-2 rounded-md border border-border bg-muted/30 px-3 py-2.5">
          <input
            type="checkbox"
            className="mt-0.5 h-4 w-4 shrink-0 accent-primary"
            checked={localWindow}
            onChange={(e) => setLocalWindow(e.target.checked)}
          />
          <span className="text-small">
            <span className="font-medium">在本机弹出真实浏览器窗口，我自己操作</span>
            <span className="mt-0.5 block text-caption text-muted-foreground">
              勾选后浏览器会在运行后端的这台机器上开一个可见窗口，你直接在那个窗口里点、打字即可；
              录制的每一步仍会实时出现在新开的录制页里。仅当后端跑在你自己的电脑上时可用（远端/无桌面服务器请取消勾选）。
            </span>
          </span>
        </label>
        <p className="text-small text-muted-foreground">
          {localWindow
            ? "点「打开浏览器并录制」后，会在本机弹出一个真实浏览器窗口，并新开一个录制页实时显示进度，你直接在那个窗口里操作即可。"
            : "点「打开浏览器并录制」后，浏览器由平台在后端所在机器上以 headless 方式打开，并新开一个录制页 —— 画面就显示在那一页里，你本机什么都不用装，直接在画面上操作。"}
          停止时后端会把这次操作生成可编辑的 UI 步骤，并保留一份 pytest 原生脚本。
        </p>
        {active.length > 0 ? (
          <div className="rounded-md border border-border bg-muted/20 p-3">
            <div className="mb-2 flex items-center gap-1.5 text-small font-medium">
              <Video className="h-4 w-4 text-muted-foreground" />
              正在进行的录制
              <span className="text-muted-foreground">（{active.length}/{limit}）</span>
            </div>
            {active.length >= limit ? (
              <p className="mb-2 text-caption text-destructive">
                已达到同时 {limit} 场上限，请先停止其中一场再开始新的录制。
              </p>
            ) : null}
            <ul className="space-y-1.5">
              {active.map((rec) => (
                <li
                  key={rec.id}
                  className="flex items-center justify-between gap-2 rounded border border-border bg-background px-2.5 py-1.5"
                >
                  <div className="min-w-0">
                    <div className="truncate text-small font-medium">{rec.name}</div>
                    <div className="truncate font-mono text-caption text-muted-foreground">
                      {rec.current_url || rec.url} · {rec.duration_seconds}s
                    </div>
                  </div>
                  <Button
                    variant="default"
                    onClick={() => stopActive(rec.id)}
                    disabled={stopping === rec.id}
                  >
                    {stopping === rec.id ? (
                      <Loader2 className="h-4 w-4 animate-spin" />
                    ) : (
                      <Square className="h-4 w-4" />
                    )}
                    停止
                  </Button>
                </li>
              ))}
            </ul>
          </div>
        ) : null}
        {error ? (
          <div className="rounded-md border border-destructive/30 bg-destructive/5 px-3 py-2 text-small text-destructive">
            <p>{error}</p>
          </div>
        ) : null}
      </div>
    </Modal>
  );
}
