"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useParams, useRouter } from "next/navigation";
import { ArrowLeft, Loader2, PanelRightClose, PanelRightOpen, RotateCcw, Square, X } from "lucide-react";
import { SWRProvider } from "@/lib/SWRProvider";
import { useAuth } from "@/lib/auth";
import { Button } from "@/components/ui";
import { RecorderScreen } from "@/components/case-editor/RecorderScreen";
import {
  abortRecording,
  fetchBrowserRecording,
  stopBrowserRecording,
  createElement,
  createElementPage,
  useElementPages,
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

/** 浏览器脚本录入 · 全屏实时页（录制内核）。
 *
 *  本页在 (main) 之外的顶层路由，不套 AppShell —— 没有侧边栏/顶栏/留白，录制画面铺满整屏。
 *  由「脚本录入」弹窗起录后新开一个浏览器页签打开本页（URL 带 recordingId）。整场录制——实时画面、
 *  已录步骤、停止生成——都在这一整页里进行。录制进程在后端，与本页签解耦：刷新本页只是按 id
 *  重新挂载，不会重复起录。 */
function RecordingLiveInner({ recordingId }: { recordingId: string }) {
  const router = useRouter();
  const [info, setInfo] = useState<BrowserRecordingInfo | null>(null);
  const [steps, setSteps] = useState<RecordedStep[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  /** 步骤侧栏是否展开：默认展开，点一下收起让画面吃满整屏。 */
  const [panelOpen, setPanelOpen] = useState(true);
  /** 侧栏页签：步骤 / 抓到的接口。 */
  const [panelTab, setPanelTab] = useState<"steps" | "apis">("steps");
  /** 「存为接口元素」中的 url（防重复点）。 */
  const [savingApi, setSavingApi] = useState<string | null>(null);
  const [savedApis, setSavedApis] = useState<Record<string, boolean>>({});
  const projectId = info?.project_id ?? null;
  const { data: elementPages } = useElementPages(projectId);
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

  /** 关闭（不生成用例）：丢弃本场录制、释放后端 chromium，回到用例列表。
   *  与「停止并生成」区别就在不派生用例——用户只是想退出，不要这次录的东西。 */
  async function closeDiscard() {
    if (!recordingId) return;
    setBusy(true);
    setError("");
    try {
      await abortRecording(recordingId);
      router.push("/design/cases");
    } catch (e) {
      setError(apiErrorMessage(e, "关闭录制失败"));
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
  const apis = info?.apis ?? [];

  /** 把一条抓到的接口存成「接口」类型元素：落到项目第一个页面（没有就建一个「接口」页面）。 */
  async function saveApiAsElement(apiItem: { url: string; method: string }) {
    if (!projectId || savingApi) return;
    const key = `${apiItem.method} ${apiItem.url}`;
    setSavingApi(key);
    setError("");
    try {
      // 匹配模式：取 URL 的 path 部分做子串匹配（去掉 host/query，更稳）
      let pattern = apiItem.url;
      try {
        const u = new URL(apiItem.url);
        pattern = u.pathname;
      } catch {
        /* 非法 URL 就原样用 */
      }
      // 落到项目第一个页面；没有页面先建一个「接口」页面
      let pageId = elementPages?.[0]?.id;
      if (!pageId) {
        await createElementPage({ project_id: projectId, name: "接口" });
        const refreshed = await fetchBrowserRecording(recordingId, cursorRef.current).catch(() => null);
        void refreshed;
        // createElementPage 已 mutate 列表；下一拍 useElementPages 会刷新，这里兜底再取一次
        pageId = elementPages?.[0]?.id;
      }
      if (!pageId) {
        setError("请先在元素管理里为该项目建一个页面，再存接口元素。");
        return;
      }
      const shortPath = pattern.split("/").filter(Boolean).slice(-2).join("/") || pattern;
      await createElement({
        page_id: pageId,
        name: `接口 ${apiItem.method} ${shortPath}`,
        element_kind: "api",
        api_match: { url_pattern: `*${pattern}*`, method: apiItem.method },
        api_extractors: [],
      });
      setSavedApis((prev) => ({ ...prev, [key]: true }));
    } catch (e) {
      setError(apiErrorMessage(e, "存为接口元素失败"));
    } finally {
      setSavingApi(null);
    }
  }



  // 录制进行中离开本页（关标签/刷新/地址栏跳走）弹原生「确认离开」：误关后录制还在后台
  // 占着一个并发名额，用户却找不到它。只在 live、未出结果时拦；正常停止/关闭/生成后不拦。
  useEffect(() => {
    if (!live || outcome) return;
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => window.removeEventListener("beforeunload", onBeforeUnload);
  }, [live, outcome]);
  return (
    <div className="flex h-screen w-screen flex-col overflow-hidden bg-background">
      {/* 顶部操作条：返回 / 状态 / 地址 / 折叠步骤 / 停止。固定高度，剩余全给画面。 */}
      <header className="flex shrink-0 items-center justify-between gap-3 border-b border-border px-4 py-2.5">
        <div className="flex min-w-0 items-center gap-3">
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
            <span className="hidden min-w-0 max-w-md truncate font-mono text-caption text-muted-foreground lg:inline">
              {info.current_url}
            </span>
          ) : null}
        </div>
        <div className="flex shrink-0 items-center gap-2">
          {!outcome && !dead ? (
            <Button
              variant="default"
              onClick={() => setPanelOpen((v) => !v)}
              title={panelOpen ? "收起步骤面板" : "展开步骤面板"}
            >
              {panelOpen ? <PanelRightClose className="h-4 w-4" /> : <PanelRightOpen className="h-4 w-4" />}
              步骤（{stepCount}）
            </Button>
          ) : null}
          {outcome ? (
            <Button onClick={() => router.push(`/design/cases/${outcome.caseId}`)}>知道了，去编辑用例</Button>
          ) : dead ? (
            <Button variant="default" onClick={() => router.push("/design/cases")}>
              <RotateCcw className="h-4 w-4" />
              回列表重开
            </Button>
          ) : (
            <>
              <Button variant="default" onClick={closeDiscard} disabled={busy} title="丢弃本场录制并关闭">
                <X className="h-4 w-4" />
                关闭（不生成）
              </Button>
              <Button onClick={stop} disabled={busy}>
                {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Square className="h-4 w-4" />}
                停止录制并生成用例
              </Button>
            </>
          )}
        </div>
      </header>

      {outcome ? (
        <div className="mx-auto w-full max-w-3xl flex-1 space-y-4 overflow-auto p-6">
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
          <ul className="space-y-1.5">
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
        <div className="flex min-h-0 flex-1">
          <div className="flex min-h-0 min-w-0 flex-1 flex-col">
            {sessionHeadless ? (
              // 铺满模式：画面按 16:9 等比放大填满这块区域（四周留黑边），控件自然变大、好点中。
              <RecorderScreen recordingId={recordingId} live={live} onLost={loseSession} fit />
            ) : (
              // headed 模式：浏览器是本机上一个真实窗口，用户直接操作它。不渲染可交互
              // 画布——那会和真窗口双重驱动，且 headed 下也没必要再看一路截屏回显。
              <div className="flex flex-1 flex-col items-center justify-center gap-2 bg-muted/30 p-6 text-center">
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
              <pre className="max-h-32 shrink-0 overflow-auto whitespace-pre-wrap break-all border-t border-destructive/30 bg-destructive/5 px-2.5 py-1.5 font-mono text-caption text-destructive">
                {info.error}
              </pre>
            ) : null}
          </div>
          {panelOpen ? (
            <aside className="flex w-[320px] shrink-0 flex-col border-l border-border bg-background">
              <div className="flex border-b border-border text-small font-medium">
                <button
                  type="button"
                  onClick={() => setPanelTab("steps")}
                  className={`flex-1 px-2.5 py-1.5 ${panelTab === "steps" ? "border-b-2 border-accent text-foreground" : "text-muted-foreground"}`}
                >
                  已录步骤（{stepCount}）
                </button>
                <button
                  type="button"
                  onClick={() => setPanelTab("apis")}
                  className={`flex-1 px-2.5 py-1.5 ${panelTab === "apis" ? "border-b-2 border-accent text-foreground" : "text-muted-foreground"}`}
                >
                  抓到接口（{apis.length}）
                </button>
              </div>
              {panelTab === "steps" ? (
                <>
                  <ol className="min-h-0 flex-1 space-y-1 overflow-auto p-2">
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
                </>
              ) : (
                <div className="min-h-0 flex-1 space-y-1 overflow-auto p-2">
                  {apis.length === 0 ? (
                    <p className="px-1 py-2 text-small text-muted-foreground">
                      还没抓到接口。在左边操作触发页面请求（如点搜索），这里会列出页面发出的接口。
                    </p>
                  ) : (
                    apis.map((apiItem) => {
                      const key = `${apiItem.method} ${apiItem.url}`;
                      const saved = savedApis[key];
                      let shortUrl = apiItem.url;
                      try {
                        shortUrl = new URL(apiItem.url).pathname;
                      } catch {
                        /* 原样 */
                      }
                      return (
                        <div key={key} className="rounded bg-muted/40 px-2 py-1.5 text-small">
                          <div className="flex items-baseline gap-1.5">
                            <span className="shrink-0 rounded bg-accent/10 px-1 font-mono text-caption text-foreground">
                              {apiItem.method || "?"}
                            </span>
                            <span className="truncate font-mono text-caption" title={apiItem.url}>
                              {shortUrl}
                            </span>
                          </div>
                          <div className="mt-1 flex items-center justify-between">
                            <span className="text-caption text-faint-foreground">
                              {apiItem.status ?? "—"}
                            </span>
                            <Button
                              size="sm"
                              variant="ghost"
                              disabled={!projectId || saved || savingApi === key}
                              onClick={() => saveApiAsElement(apiItem)}
                            >
                              {saved ? "已存为元素" : savingApi === key ? "保存中…" : "存为接口元素"}
                            </Button>
                          </div>
                        </div>
                      );
                    })
                  )}
                  <p className="px-1 pt-2 text-caption text-faint-foreground">
                    存为接口元素后，去用例「抓取接口」步骤引用它，并在元素管理补提取字段。
                  </p>
                </div>
              )}
            </aside>
          ) : null}
        </div>
      )}

      {error ? (
        <div className="shrink-0 border-t border-destructive/30 bg-destructive/5 px-4 py-2 text-small text-destructive">
          <p>{error}</p>
        </div>
      ) : null}
    </div>
  );
}

/** 全屏录制页。本路由在 (main) 之外，没有 AppShell 的认证守卫，故这里自带一份最小守卫：
 *  会话恢复由根布局的 SessionHydrator 统一触发，本页只读 ready/token。未登录弹回登录页。 */
export default function RecordingLivePage() {
  const { id: recordingId } = useParams<{ id: string }>();
  const router = useRouter();
  const { token, ready } = useAuth();

  useEffect(() => {
    if (ready && !token) {
      router.replace(`/login?next=${encodeURIComponent(`/record/${recordingId}`)}`);
    }
  }, [ready, token, router, recordingId]);

  if (!ready) {
    return (
      <div className="flex h-screen items-center justify-center text-muted-foreground">加载中…</div>
    );
  }
  if (!token) return null;

  return (
    <SWRProvider>
      <RecordingLiveInner recordingId={recordingId} />
    </SWRProvider>
  );
}
