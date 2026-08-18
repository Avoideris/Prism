"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Circle, Loader2, Square } from "lucide-react";
import { Button, Input, Modal } from "@/components/ui";
import { fetchBrowserRecording, startBrowserRecording, stopBrowserRecording } from "@/lib/hooks";

/** 轮询间隔：录制进程可能在任意时刻自己退出，用户要在两秒内看到原因而不是假的「正在录制」。 */
const POLL_MS = 1500;

export function BrowserRecorderModal({
  open,
  projectId,
  onClose,
  onCreated,
}: {
  open: boolean;
  projectId: number | null;
  onClose: () => void;
  onCreated: (caseId: number) => void;
}) {
  const [name, setName] = useState("录制 UI 用例");
  const [url, setUrl] = useState("https://www.baidu.com");
  const [recordingId, setRecordingId] = useState<string | null>(null);
  const [seconds, setSeconds] = useState(0);
  const [scriptReady, setScriptReady] = useState(false);
  // 进程已退出但脚本还在：仍允许「停止并生成用例」把已录到的操作捞出来
  const [died, setDied] = useState<{ exit_code: number | null; error: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [errorDetail, setErrorDetail] = useState("");
  const stoppedRef = useRef(false);

  const reset = useCallback(() => {
    setRecordingId(null);
    setSeconds(0);
    setScriptReady(false);
    setDied(null);
    stoppedRef.current = false;
  }, []);

  // 秒表 + 状态轮询：后者才是判断浏览器是否还活着的唯一依据
  useEffect(() => {
    if (!recordingId) return;
    stoppedRef.current = false;
    const started = Date.now();
    const tick = window.setInterval(() => setSeconds(Math.floor((Date.now() - started) / 1000)), 1000);
    const poll = window.setInterval(async () => {
      if (stoppedRef.current) return;
      try {
        const info = await fetchBrowserRecording(recordingId);
        setScriptReady(info.script_ready);
        if (info.status !== "stopped") return;
        stoppedRef.current = true;
        window.clearInterval(poll);
        window.clearInterval(tick);
        if (info.script_ready) {
          // 脚本已经写出来了，别把用户的操作丢掉——留着让他点「停止录制并生成用例」
          setDied({ exit_code: info.exit_code ?? null, error: info.error ?? "" });
          setError("录制浏览器已关闭，但已捕获到脚本，可直接生成用例。");
          setErrorDetail(info.error ?? "");
        } else {
          setError(
            `录制浏览器自行关闭了（退出码 ${info.exit_code ?? "未知"}），没有捕获到任何操作，请重试。`,
          );
          setErrorDetail(info.error ?? "");
          reset();
        }
      } catch {
        // 会话查不到（后端重启等）就别再刷了，交给用户重试
        stoppedRef.current = true;
        window.clearInterval(poll);
        window.clearInterval(tick);
        setError("录制会话已失效（服务可能重启过），请重新开始录制。");
        reset();
      }
    }, POLL_MS);
    return () => {
      window.clearInterval(tick);
      window.clearInterval(poll);
    };
  }, [recordingId, reset]);

  async function start() {
    if (!projectId || !name.trim() || !url.trim()) return;
    setBusy(true);
    setError("");
    setErrorDetail("");
    try {
      const info = await startBrowserRecording({ project_id: projectId, name: name.trim(), url: url.trim() });
      reset();
      setRecordingId(info.id);
    } catch (e) {
      setError(e instanceof Error ? e.message : "无法启动浏览器录制");
    } finally {
      setBusy(false);
    }
  }

  async function stop() {
    if (!recordingId) return;
    setBusy(true);
    setError("");
    setErrorDetail("");
    const id = recordingId;
    try {
      const result = await stopBrowserRecording(id);
      reset();
      onCreated(result.case_id);
    } catch (e) {
      setError(e instanceof Error ? e.message : "停止录制失败");
      if (died) reset(); // 进程早就死了，停不出脚本就没什么可等的了
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal
      open={open}
      onClose={() => { if (!recordingId) onClose(); }}
      title="浏览器脚本录入"
      footer={recordingId ? (
        <Button onClick={stop} disabled={busy}>
          {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Square className="h-4 w-4" />}
          停止录制并生成用例
        </Button>
      ) : (
        <>
          <Button variant="default" onClick={onClose}>取消</Button>
          <Button onClick={start} disabled={busy || !projectId || !name.trim() || !url.trim()}>
            {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Circle className="h-4 w-4" />}
            打开浏览器并录制
          </Button>
        </>
      )}
    >
      <div className="space-y-4">
        <div>
          <label className="mb-1.5 block text-small text-muted-foreground">用例名称</label>
          <Input className="w-full" value={name} onChange={(e) => setName(e.target.value)} disabled={!!recordingId} />
        </div>
        <div>
          <label className="mb-1.5 block text-small text-muted-foreground">录制地址</label>
          <Input className="w-full font-mono" value={url} onChange={(e) => setUrl(e.target.value)} disabled={!!recordingId} />
        </div>
        {recordingId ? (
          <div className="rounded-md border border-destructive/30 bg-destructive/5 p-3 text-small text-foreground">
            {died ? (
              <div className="flex items-center gap-2 font-medium">
                <span className="h-2 w-2 rounded-full bg-muted-foreground" />浏览器已关闭 · 共 {seconds}s
              </div>
            ) : (
              <div className="flex items-center gap-2 font-medium">
                <span className="h-2 w-2 animate-pulse rounded-full bg-destructive" />正在录制 · {seconds}s
                {scriptReady ? <span className="text-muted-foreground">（已捕获操作）</span> : null}
              </div>
            )}
            <p className="mt-1 text-muted-foreground">
              {died
                ? "已录到的操作还在，点击“停止录制并生成用例”即可保存。"
                : "请在弹出的 Chromium 中完成操作，结束后回到这里点击“停止录制并生成用例”。"}
            </p>
          </div>
        ) : (
          <p className="text-small text-muted-foreground">系统使用 Playwright codegen 记录操作，并生成保留 pytest 原生写法的 UI 测试脚本。</p>
        )}
        {error ? (
          <div className="rounded-md border border-destructive/30 bg-destructive/5 px-3 py-2 text-small text-destructive">
            <p>{error}</p>
            {errorDetail ? (
              <details className="mt-1.5">
                <summary className="cursor-pointer text-muted-foreground">查看录制进程日志</summary>
                <pre className="mt-1 max-h-40 overflow-auto whitespace-pre-wrap break-all font-mono text-caption text-muted-foreground">{errorDetail}</pre>
              </details>
            ) : null}
          </div>
        ) : null}
      </div>
    </Modal>
  );
}
