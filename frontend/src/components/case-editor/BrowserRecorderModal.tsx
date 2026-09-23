"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Circle, Loader2, RotateCcw, Square } from "lucide-react";
import { Button, Input, Modal } from "@/components/ui";
import { RecorderScreen } from "./RecorderScreen";
import {
  fetchBrowserRecording,
  startBrowserRecording,
  stopBrowserRecording,
  type BrowserRecordingInfo,
  type RecordedStep,
} from "@/lib/hooks";
import { apiErrorMessage } from "@/lib/api";

/** 步骤轮询：一秒一次。画面走 RecorderScreen 自己那条更快的轮询（8 拍/秒），
 *  两者分开计时——步骤是给人看的，跟着画面一起抖只会白刷。 */
const STEPS_MS = 1000;

/** 还在录的状态：`starting` 是起进程那一瞬，`ready` 是浏览器已就绪。 */
function isLive(status: string): boolean {
  return status === "starting" || status === "ready";
}

/** 浏览器脚本录入：起一场服务端录制 → 在弹窗里的画面直接操作 → 停止并生成用例。
 *
 *  录制只有**一条路**（见后端 `api/v1/testdesign/recording.py`）：浏览器由后端在它自己那台
 *  机器上用 headless chromium 打开，画面经 CDP 出帧回显在这个弹窗里、输入反向转发回去。
 *  用户本机零安装，也不要求服务端有桌面——「本机 helper 回传脚本」与「浏览器自带录制器
 *  导入 JSON」两条路已删除（三者产物完全相同，差别只在各自的环境要求）。
 */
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
  const [info, setInfo] = useState<BrowserRecordingInfo | null>(null);
  const [steps, setSteps] = useState<RecordedStep[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  // 生成结果：只有「有话要说」（有未转成步骤的行）时才留在弹窗里等用户看完，
  // 一切正常就照旧直接跳进用例编辑器，不给 happy path 加一次点击。
  const [outcome, setOutcome] = useState<{ caseId: number; stepCount: number; warnings: string[] } | null>(null);
  /** 已经拿到的步骤数：下一轮该传的 `since`（只增不减，见后端 `step_cursor`）。 */
  const cursorRef = useRef(0);
  const stepsEndRef = useRef<HTMLDivElement>(null);

  const reset = useCallback(() => {
    setRecordingId(null);
    setInfo(null);
    setSteps([]);
    setOutcome(null);
    cursorRef.current = 0;
  }, []);

  const clearError = useCallback(() => {
    setError("");
  }, []);

  /** 会话没了（后端重启、进程已停）：说清就收工，让用户能重新开始，而不是对着死画面等。 */
  const loseSession = useCallback(
    (message: string) => {
      reset();
      setError(message);
    },
    [reset],
  );

  // 步骤轮询。浏览器自己在录制期间退出是常态（用户手滑关掉、页面崩了），一秒一次的
  // 状态轮询是唯一能说出「为什么停了」的途径——只靠画面的话，用户看到的是画面不动，
  // 而画面不动也可能是「页面本来就没变」。
  useEffect(() => {
    if (!recordingId) return;
    let alive = true;
    let timer: number | undefined;
    const poll = async () => {
      try {
        const next = await fetchBrowserRecording(recordingId, cursorRef.current);
        if (!alive) return;
        cursorRef.current = next.step_cursor;
        if (next.steps.length) setSteps((prev) => [...prev, ...next.steps]);
        setInfo(next);
        // 终态不会再变，停在这儿：停止按钮还要用这份快照（已录到的步数、退出原因）
        if (!isLive(next.status)) return;
      } catch (e) {
        if (!alive) return;
        loseSession(apiErrorMessage(e, "录制会话已失效（服务可能重启过），请重新开始录制。"));
        return;
      }
      timer = window.setTimeout(poll, STEPS_MS);
    };
    void poll();
    return () => {
      alive = false;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [recordingId, loseSession]);

  // 新步骤进来自动滚到底：录的时候视线在画面上，不该再手动去追列表
  useEffect(() => {
    stepsEndRef.current?.scrollIntoView({ block: "end" });
  }, [steps.length]);

  async function start() {
    if (!projectId || !name.trim() || !url.trim()) return;
    setBusy(true);
    clearError();
    try {
      const started = await startBrowserRecording({
        project_id: projectId,
        name: name.trim(),
        url: url.trim(),
      });
      reset();
      setRecordingId(started.id);
    } catch (e) {
      setError(apiErrorMessage(e, "无法开始录制"));
    } finally {
      setBusy(false);
    }
  }

  async function stop() {
    if (!recordingId) return;
    setBusy(true);
    clearError();
    const id = recordingId;
    try {
      const result = await stopBrowserRecording(id);
      if (result.warnings.length > 0) {
        // 有行没转成步骤：留在弹窗里逐条说清，让用户决定是去补步骤还是直接用脚本跑
        reset();
        setOutcome({ caseId: result.case_id, stepCount: result.step_count, warnings: result.warnings });
        return;
      }
      reset();
      onCreated(result.case_id);
    } catch (e) {
      setError(apiErrorMessage(e, "生成用例失败"));
    } finally {
      setBusy(false);
    }
  }

  const live = !!recordingId && (!info || isLive(info.status));
  const stepCount = steps.length;
  /** 浏览器已经关了、又一步都没录到：停也停不出东西，唯一出路是重开一场 */
  const dead = !!recordingId && !live && stepCount === 0;

  return (
    <Modal
      open={open}
      onClose={() => {
        if (!recordingId) onClose();
      }}
      title="浏览器脚本录入"
      width={recordingId ? "max-w-4xl" : "max-w-2xl"}
      footer={
        outcome ? (
          <Button
            onClick={() => {
              const id = outcome.caseId;
              reset();
              onCreated(id);
            }}
          >
            知道了，去编辑用例
          </Button>
        ) : recordingId ? (
          <>
            {dead ? (
              <Button variant="default" onClick={reset}>
                <RotateCcw className="h-4 w-4" />
                重新开始
              </Button>
            ) : null}
            <Button onClick={stop} disabled={busy}>
              {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Square className="h-4 w-4" />}
              停止录制并生成用例
            </Button>
          </>
        ) : (
          <>
            <Button variant="default" onClick={onClose}>
              取消
            </Button>
            <Button onClick={start} disabled={busy || !projectId || !name.trim() || !url.trim()}>
              {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Circle className="h-4 w-4" />}
              打开浏览器并录制
            </Button>
          </>
        )
      }
    >
      <div className="space-y-4">
        {outcome ? (
          <>
            <div className="rounded-md border border-border bg-muted/40 p-3 text-small text-foreground">
              <p className="font-medium">
                {outcome.stepCount > 0
                  ? `已生成用例，并把录制操作转成了 ${outcome.stepCount} 个步骤。`
                  : "已生成用例并保存录制脚本，但没有解析出可编辑步骤。"}
              </p>
              <p className="mt-1 text-muted-foreground">
                {outcome.stepCount > 0
                  ? "下面这些操作没有对应的步骤动作，需要你到「UI 步骤」里手动补。原始脚本已完整保存在「脚本」页签，可随时对照。"
                  : "执行时将直接运行整段脚本。原始脚本在「脚本」页签。"}
              </p>
            </div>
            <ul className="max-h-48 space-y-1.5 overflow-auto">
              {outcome.warnings.map((warning, index) => (
                <li
                  key={index}
                  className="rounded border border-border bg-background px-2.5 py-1.5 font-mono text-caption text-muted-foreground"
                >
                  {warning}
                </li>
              ))}
            </ul>
          </>
        ) : recordingId ? (
          <>
            <div className="flex items-center justify-between gap-3 text-small">
              <div className="flex items-center gap-2 font-medium">
                {live ? (
                  <span className="h-2 w-2 animate-pulse rounded-full bg-destructive" />
                ) : (
                  <span className="h-2 w-2 rounded-full bg-muted-foreground" />
                )}
                {live ? `正在录制 · ${info?.duration_seconds ?? 0}s` : "录制浏览器已关闭"}
              </div>
              <span className="truncate font-mono text-caption text-muted-foreground">
                {info?.current_url ?? url}
              </span>
            </div>
            <div className="grid gap-3 lg:grid-cols-[minmax(0,1fr)_240px]">
              <div className="space-y-1.5">
                <RecorderScreen recordingId={recordingId} live={live} onLost={loseSession} />
                <p className="text-small text-muted-foreground">
                  {live
                    ? "画面就是后端那个浏览器，直接在上面点、滚动、打字即可；操作会实时变成右边的步骤。"
                    : "已录到的操作还在，点「停止录制并生成用例」即可保存。"}
                </p>
                {!live && info?.error ? (
                  // 进程自己退了（页面崩了、内核缺库）时后端会把日志尾巴放在这里：
                  // 只说「浏览器已关闭」的话，用户唯一能自救的线索就没了
                  <pre className="max-h-32 overflow-auto whitespace-pre-wrap break-all rounded-md border border-destructive/30 bg-destructive/5 px-2.5 py-1.5 font-mono text-caption text-destructive">
                    {info.error}
                  </pre>
                ) : null}
              </div>
              <div className="flex min-h-0 flex-col rounded-md border border-border bg-background">
                <div className="border-b border-border px-2.5 py-1.5 text-small font-medium">
                  已录步骤
                  <span className="ml-1 text-muted-foreground">（{stepCount}）</span>
                </div>
                <ol className="max-h-64 min-h-[8rem] flex-1 space-y-1 overflow-auto p-2">
                  {steps.length === 0 ? (
                    <li className="px-1 py-2 text-small text-muted-foreground">
                      还没有操作。在左边的画面里点一下就会出现在这里。
                    </li>
                  ) : (
                    steps.map((step, index) => (
                      <li key={index} className="rounded bg-muted/40 px-2 py-1.5 text-small">
                        <div className="flex items-baseline gap-1.5">
                          <span className="text-caption text-muted-foreground">{index + 1}</span>
                          <span className="truncate">{step.title}</span>
                        </div>
                        {step.locator_label ? (
                          <span className="mt-0.5 block truncate font-mono text-caption text-muted-foreground">
                            {step.locator_label}
                          </span>
                        ) : null}
                      </li>
                    ))
                  )}
                  <div ref={stepsEndRef} />
                </ol>
                {info && info.warnings.length > 0 ? (
                  <p className="border-t border-border px-2.5 py-1.5 text-caption text-muted-foreground">
                    有 {info.warnings.length} 条操作没法转成步骤，停止后会逐条列出。
                  </p>
                ) : null}
              </div>
            </div>
          </>
        ) : (
          <>
            <div>
              <label className="mb-1.5 block text-small text-muted-foreground">用例名称</label>
              <Input className="w-full" value={name} onChange={(e) => setName(e.target.value)} />
            </div>
            <div>
              <label className="mb-1.5 block text-small text-muted-foreground">录制地址</label>
              <Input className="w-full font-mono" value={url} onChange={(e) => setUrl(e.target.value)} />
            </div>
            <p className="text-small text-muted-foreground">
              点「打开浏览器并录制」后，浏览器由平台在服务器上打开（headless），画面就显示在这个弹窗里 ——
              你本机什么都不用装，直接在画面上操作即可。停止时后端会把这次操作生成可编辑的 UI 步骤，
              并保留一份 pytest 原生脚本。
            </p>
          </>
        )}
        {error ? (
          <div className="rounded-md border border-destructive/30 bg-destructive/5 px-3 py-2 text-small text-destructive">
            <p>{error}</p>
          </div>
        ) : null}
      </div>
    </Modal>
  );
}
