"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useParams, useRouter } from "next/navigation";
import { ArrowLeft, Loader2, RotateCcw, Square } from "lucide-react";
import { Button } from "@/components/ui";
import { RecorderScreen } from "@/components/case-editor/RecorderScreen";
import {
  fetchBrowserRecording,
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

/** 浏览器脚本录入 · 实时页。
 *
 *  由「脚本录入」弹窗起录后新开一个页签打开本页（URL 带 recordingId）。整场录制——实时画面、
 *  已录步骤、停止生成——都在这一整页里进行，不再挤在列表页的弹窗里。录制进程在后端，
 *  与本页签解耦：刷新本页只是按 id 重新挂载，不会重复起录。 */
export default function RecordingLivePage() {
  const { id: recordingId } = useParams<{ id: string }>();
  const router = useRouter();
  const [info, setInfo] = useState<BrowserRecordingInfo | null>(null);
  const [steps, setSteps] = useState<RecordedStep[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  // 生成结果：只有「有话要说」（有未转成步骤的行）时才留在本页等用户看完，
  // 一切正常就直接跳进用例编辑器，不给 happy path 加一次点击。
  const [outcome, setOutcome] = useState<{ caseId: number; stepCount: number; warnings: string[] } | null>(null);
  /** 已经拿到的步骤数：下一轮该传的 `since`（只增不减，见后端 `step_cursor`）。 */
  const cursorRef = useRef(0);
  const stepsEndRef = useRef<HTMLDivElement>(null);

  /** 会话没了（后端重启、进程已停）：说清就收工，让用户能回列表重开，而不是对着死画面等。 */
  const loseSession = useCallback((message: string) => {
    setError(message);
    setInfo((prev) => (prev ? { ...prev, status: "stopped", error: prev.error || message } : prev));
  }, []);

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
        loseSession(apiErrorMessage(e, "录制会话已失效（服务可能重启过），请返回列表重新开始录制。"));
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

  async function stop() {
    if (!recordingId) return;
    setBusy(true);
    setError("");
    try {
      const result = await stopBrowserRecording(recordingId);
      if (result.warnings.length > 0) {
        // 有行没转成步骤：留在本页逐条说清，让用户决定是去补步骤还是直接用脚本跑
        setOutcome({ caseId: result.case_id, stepCount: result.step_count, warnings: result.warnings });
        return;
      }
      router.push(`/design/cases/${result.case_id}`);
    } catch (e) {
      setError(apiErrorMessage(e, "生成用例失败"));
    } finally {
      setBusy(false);
    }
  }

  const live = !info || isLive(info.status);
  const stepCount = steps.length;
  /** 浏览器已经关了、又一步都没录到：停也停不出东西，唯一出路是回列表重开一场 */
  const dead = !live && stepCount === 0 && !outcome;
  // 本场实际是不是无头：headed 时不渲染可交互画布，避免与真窗口双重驱动。info 到手前先按
  // headless 当作常见情形（容器部署），拿到回执再据 headless 字段切换。
  const sessionHeadless = info?.headless !== false;

  return (
    <div className="flex min-h-[calc(100vh-6rem)] flex-col gap-4">
      <div className="flex items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <Button variant="default" onClick={() => router.push("/design/cases")}>
            <ArrowLeft className="h-4 w-4" />
            返回用例列表
          </Button>
          <div className="flex items-center gap-2 text-small font-medium">
            {live ? (
              <span className="h-2 w-2 animate-pulse rounded-full bg-destructive" />
            ) : (
              <span className="h-2 w-2 rounded-full bg-muted-foreground" />
            )}
            {live ? `正在录制 · ${info?.duration_seconds ?? 0}s` : "录制浏览器已关闭"}
          </div>
          {info?.current_url ? (
            <span className="hidden max-w-md truncate font-mono text-caption text-muted-foreground md:inline">
              {info.current_url}
            </span>
          ) : null}
        </div>
        {outcome ? (
          <Button
            onClick={() => router.push(`/design/cases/${outcome.caseId}`)}
          >
            知道了，去编辑用例
          </Button>
        ) : dead ? (
          <Button variant="default" onClick={() => router.push("/design/cases")}>
            <RotateCcw className="h-4 w-4" />
            回列表重开
          </Button>
        ) : (
          <Button onClick={stop} disabled={busy || !!outcome}>
            {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Square className="h-4 w-4" />}
            停止录制并生成用例
          </Button>
        )}
      </div>

      {outcome ? (
        <div className="space-y-4">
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
          <ul className="max-h-[60vh] space-y-1.5 overflow-auto">
            {outcome.warnings.map((warning, index) => (
              <li
                key={index}
                className="rounded border border-border bg-background px-2.5 py-1.5 font-mono text-caption text-muted-foreground"
              >
                {warning}
              </li>
            ))}
          </ul>
        </div>
      ) : (
        <div className="grid min-h-0 flex-1 gap-4 lg:grid-cols-[minmax(0,1fr)_300px]">
          <div className="flex min-h-0 flex-col gap-2">
            {sessionHeadless ? (
              <>
                <RecorderScreen recordingId={recordingId} live={live} onLost={loseSession} />
                <p className="text-small text-muted-foreground">
                  {live
                    ? "画面就是后端那个浏览器，直接在上面点、滚动、打字即可；操作会实时变成右边的步骤。"
                    : "已录到的操作还在，点「停止录制并生成用例」即可保存。"}
                </p>
              </>
            ) : (
              // headed 模式：浏览器是本机上一个真实窗口，用户直接操作它。不渲染可交互
              // 画布——那会和真窗口双重驱动，且 headed 下也没必要再看一路截屏回显。
              <div className="flex min-h-[24rem] flex-1 flex-col items-center justify-center gap-2 rounded-md border border-dashed border-border bg-muted/30 p-6 text-center">
                <span
                  className={`h-2.5 w-2.5 rounded-full ${live ? "animate-pulse bg-destructive" : "bg-muted-foreground"}`}
                />
                <p className="text-small font-medium">
                  {live ? "录制浏览器窗口已在本机打开" : "录制浏览器窗口已关闭"}
                </p>
                <p className="max-w-sm text-caption text-muted-foreground">
                  {live
                    ? "请切到那个浏览器窗口里操作（点、滚动、打字），每一步都会实时出现在右边；完成后回到这里点「停止录制并生成用例」。"
                    : "已录到的操作还在，点「停止录制并生成用例」即可保存。"}
                </p>
              </div>
            )}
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
            <ol className="min-h-[8rem] flex-1 space-y-1 overflow-auto p-2">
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
      )}

      {error ? (
        <div className="rounded-md border border-destructive/30 bg-destructive/5 px-3 py-2 text-small text-destructive">
          <p>{error}</p>
        </div>
      ) : null}
    </div>
  );
}
