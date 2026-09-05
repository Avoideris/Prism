"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Check, Circle, Copy, Download, Loader2, Square, Upload } from "lucide-react";
import { Button, Input, Modal, Segmented, Textarea } from "@/components/ui";
import {
  downloadClientScript,
  fetchBrowserRecording,
  fetchRecorderCapabilities,
  importRecorderJson,
  startBrowserRecording,
  startLocalRecording,
  stopBrowserRecording,
  type LocalRecordingSession,
  type RecorderCapabilities,
} from "@/lib/hooks";

/** 轮询间隔：录制进程可能在任意时刻自己退出，用户要在两秒内看到原因而不是假的「正在录制」。 */
const POLL_MS = 1500;

/** 谁来录、浏览器开在哪台机器上。
 *
 *  这是这个弹窗唯一的重要选择，所以放在最上面：
 *  - local：浏览器开在**用户自己的电脑**上，录完由客户端脚本把 pytest 文本回传给平台。
 *    服务器一侧不需要任何浏览器/图形依赖，代价是本机要有 Python 3.10+。
 *  - server：浏览器开在后端所在机器上。后端跑在有桌面的机器上时（本机开发、带 noVNC 的
 *    容器）这条路最省事——点一下就弹窗，本机什么都不用装，所以探测到可用就默认它。
 *  - import：用 Chrome / Edge **自带的**录制器（F12 → 录制器）录，导出 JSON 再导进来。
 *    浏览器同样开在用户自己电脑上，但两边都不用装任何东西——服务端没有桌面（远程部署的
 *    常态）时它是唯一不用装东西的路，因此那种情况下默认它。
 *  三条路的产物完全一样（`--target=python-pytest` 脚本），后续解析、建用例、建元素共用同一份实现。 */
type Where = "local" | "server" | "import";
type Platform = "powershell" | "shell";

/** 探测结果按模块缓存：服务端图形环境不会在一次会话里变，重开弹窗就不该再闪一次默认值。 */
let capsCache: RecorderCapabilities | null = null;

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
  // 默认「浏览器自带录制器」：两边都不用装东西，探测不出结果时也一定能走通。
  // 探测到服务端能开出看得见的浏览器就改成 server（见下面的 effect）。
  const [where, setWhere] = useState<Where>("import");
  /** 导入模式的用例名，与另外两条路的 name 分开：这里留空是有意义的（用录制文件里的 title）。 */
  const [importName, setImportName] = useState("");
  /** 录制器导出的 JSON 原文。文件选择与粘贴共用它，后端只认这一个入口。 */
  const [recorderJson, setRecorderJson] = useState("");
  const [fileName, setFileName] = useState("");
  const fileRef = useRef<HTMLInputElement>(null);
  /** 服务端录制能力；null=还没探测出结果，此时按零安装的「浏览器自带录制器」渲染。 */
  const [caps, setCaps] = useState<RecorderCapabilities | null>(capsCache);
  const [platform, setPlatform] = useState<Platform>("powershell");
  const [recordingId, setRecordingId] = useState<string | null>(null);
  /** 本机录制的作业单（含一次性回传凭据的客户端脚本）。只在 where=local 时有值。 */
  const [job, setJob] = useState<LocalRecordingSession | null>(null);
  const [seconds, setSeconds] = useState(0);
  const [scriptReady, setScriptReady] = useState(false);
  // 进程已退出但脚本还在：仍允许「停止并生成用例」把已录到的操作捞出来（服务器录制才有）
  const [died, setDied] = useState<{ exit_code: number | null; error: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState("");
  const [errorDetail, setErrorDetail] = useState("");
  // 生成结果：只有「有话要说」（有未转成步骤的行）时才留在弹窗里等用户看完，
  // 一切正常就照旧直接跳进用例编辑器，不给happy path加一次点击。
  const [outcome, setOutcome] = useState<{ caseId: number; stepCount: number; warnings: string[] } | null>(null);
  const stoppedRef = useRef(false);
  /** 用户手动动过「录制位置」之后，探测结果就不再覆盖他的选择。 */
  const whereTouchedRef = useRef(false);

  // 客户端脚本默认给用户当前系统的那一份（只在浏览器里判断，避免 SSR 水合不一致）
  useEffect(() => {
    if (!/Windows/i.test(navigator.userAgent)) setPlatform("shell");
  }, []);

  // 默认录制位置由服务端环境决定，不让前端猜：后端所在机器能开出人看得见的浏览器
  // （本机开发、带 noVNC 的容器）就默认「服务器浏览器」——用户点一下就弹窗，本机零依赖。
  // 探测失败一律静默留在「浏览器自带录制器」：那条路两边都不用装东西，永远可用。
  useEffect(() => {
    if (!open) return;
    whereTouchedRef.current = false;
    let alive = true;
    (async () => {
      try {
        const found = capsCache ?? (await fetchRecorderCapabilities());
        capsCache = found;
        if (!alive) return;
        setCaps(found);
        if (found.server_recording && !whereTouchedRef.current) setWhere("server");
      } catch {
        // 探测本身失败（未登录、后端旧版本没这个路由）不该拦住录制，保持零安装默认
      }
    })();
    return () => {
      alive = false;
    };
  }, [open]);

  const reset = useCallback(() => {
    setRecordingId(null);
    setJob(null);
    setSeconds(0);
    setScriptReady(false);
    setDied(null);
    setOutcome(null);
    setCopied(false);
    setRecorderJson("");
    setFileName("");
    stoppedRef.current = false;
  }, []);

  // 秒表 + 状态轮询：后者才是判断「浏览器是否还活着」（服务器）或
  // 「脚本回来了没有」（本机）的唯一依据
  useEffect(() => {
    if (!recordingId) return;
    stoppedRef.current = false;
    const started = Date.now();
    const tick = window.setInterval(() => setSeconds(Math.floor((Date.now() - started) / 1000)), 1000);
    const poll = window.setInterval(async () => {
      if (stoppedRef.current) return;
      const finish = () => {
        stoppedRef.current = true;
        window.clearInterval(poll);
        window.clearInterval(tick);
      };
      try {
        const info = await fetchBrowserRecording(recordingId);
        setScriptReady(info.script_ready);
        if (where === "local") {
          // 本机录制没有服务端进程，status 只有两种含义：脚本到了，或者会话过期了
          if (info.script_ready) {
            finish();
          } else if (info.status === "stopped") {
            finish();
            setError("录制会话已过期（有效期 2 小时），请重新生成录制命令。");
            setErrorDetail(info.error ?? "");
            reset();
          }
          return;
        }
        if (info.status !== "stopped") return;
        finish();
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
  }, [recordingId, where, reset]);

  async function start() {
    if (!projectId || !name.trim() || !url.trim()) return;
    setBusy(true);
    setError("");
    setErrorDetail("");
    try {
      if (where === "local") {
        const info = await startLocalRecording({
          project_id: projectId,
          name: name.trim(),
          url: url.trim(),
        });
        reset();
        setJob(info);
        setRecordingId(info.id);
      } else {
        const info = await startBrowserRecording({
          project_id: projectId,
          name: name.trim(),
          url: url.trim(),
          // 服务器上只有 Playwright 自带内核。曾经这里可以选「本机 Chrome」，
          // 但容器里没有 Chrome 发行版，勾了必然启动失败——语义已收敛到本机录制。
          browser_channel: "",
        });
        reset();
        setRecordingId(info.id);
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "无法开始录制");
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
      if (result.warnings.length > 0) {
        // 有行没转成步骤：留在弹窗里逐条说清，让用户决定是去补步骤还是直接用脚本跑
        setRecordingId(null);
        setJob(null);
        setDied(null);
        stoppedRef.current = false;
        setOutcome({ caseId: result.case_id, stepCount: result.step_count, warnings: result.warnings });
        return;
      }
      reset();
      onCreated(result.case_id);
    } catch (e) {
      setError(e instanceof Error ? e.message : "生成用例失败");
      if (died) reset(); // 进程早就死了，停不出脚本就没什么可等的了
    } finally {
      setBusy(false);
    }
  }

  /** 读一份导出的 JSON 文件进来。只填进下面那个文本框——文件与粘贴共用一条路径，
   *  用户永远能看到（并修改）真正要提交的内容。 */
  async function pickFile(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    // 清掉 value，否则同一个文件重选一次不会再触发 change（用户会以为按钮坏了）
    e.target.value = "";
    if (!file) return;
    setError("");
    setErrorDetail("");
    try {
      const text = await file.text();
      setFileName(file.name);
      setRecorderJson(text);
    } catch {
      setError("读不到这个文件，请改用「粘贴 JSON」。");
    }
  }

  /** 把录制器导出的 JSON 交给后端转成用例。一次请求就出结果，没有轮询、没有会话。 */
  async function runImport() {
    if (!projectId || !recorderJson.trim()) return;
    setBusy(true);
    setError("");
    setErrorDetail("");
    try {
      const result = await importRecorderJson({
        project_id: projectId,
        name: importName.trim(),
        recorder_json: recorderJson,
      });
      if (result.warnings.length > 0) {
        // 有步骤没导进来：留在弹窗里逐条说清，别让用户以为整段录制都在里面了
        setOutcome({ caseId: result.case_id, stepCount: result.step_count, warnings: result.warnings });
        return;
      }
      reset();
      onCreated(result.case_id);
    } catch (e) {
      setError(e instanceof Error ? e.message : "导入失败");
    } finally {
      setBusy(false);
    }
  }

  const script = job ? (platform === "powershell" ? job.powershell : job.shell) : "";

  async function copyScript() {
    try {
      await navigator.clipboard.writeText(script);
    } catch {
      // http://<内网 IP>:3066 不是安全上下文，navigator.clipboard 直接不存在。
      // 这段脚本是拿到一次性凭据的唯一途径，不能让复制静默失败。
      const ta = document.createElement("textarea");
      ta.value = script;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand("copy");
      document.body.removeChild(ta);
      if (!ok) {
        setError("复制失败，请手动全选下面的脚本内容。");
        return;
      }
    }
    setCopied(true);
    window.setTimeout(() => setCopied(false), 1500);
  }

  /** 服务端探测说「能开出看得见的浏览器」。 */
  const serverDefault = caps?.server_recording === true;
  /** 「推荐」字样落在哪一项：后端开得出浏览器就推荐它（点一下就录），否则推荐零安装的自带录制器。
   *  这和上面 effect 里的默认选中逻辑是同一条规则，两处必须一致，否则「推荐」会指向没被选中的那项。 */
  const recommended: Where = serverDefault ? "server" : "import";

  const inProgress = !!recordingId;

  return (
    <Modal
      open={open}
      onClose={() => { if (!inProgress) onClose(); }}
      title="浏览器脚本录入"
      width="max-w-2xl"
      footer={outcome ? (
        <Button onClick={() => { const id = outcome.caseId; reset(); onCreated(id); }}>
          知道了，去编辑用例
        </Button>
      ) : inProgress && where === "local" ? (
        <>
          <Button variant="default" onClick={reset}>放弃</Button>
          <Button onClick={stop} disabled={busy || !scriptReady}>
            {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Square className="h-4 w-4" />}
            {scriptReady ? "生成用例" : "等待本机回传…"}
          </Button>
        </>
      ) : inProgress ? (
        <Button onClick={stop} disabled={busy}>
          {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Square className="h-4 w-4" />}
          停止录制并生成用例
        </Button>
      ) : where === "import" ? (
        <>
          <Button variant="default" onClick={onClose}>取消</Button>
          <Button onClick={runImport} disabled={busy || !projectId || !recorderJson.trim()}>
            {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Upload className="h-4 w-4" />}
            导入并生成用例
          </Button>
        </>
      ) : (
        <>
          <Button variant="default" onClick={onClose}>取消</Button>
          <Button onClick={start} disabled={busy || !projectId || !name.trim() || !url.trim()}>
            {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Circle className="h-4 w-4" />}
            {where === "local" ? "生成本机录制命令" : "打开浏览器并录制"}
          </Button>
        </>
      )}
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
        ) : (
          <>
            <div>
              <label className="mb-1.5 block text-small text-muted-foreground">录制位置</label>
              <Segmented<Where>
                className="w-full"
                options={[
                  { value: "import", label: recommended === "import" ? "浏览器自带（推荐）" : "浏览器自带" },
                  { value: "local", label: "我的电脑" },
                  { value: "server", label: recommended === "server" ? "服务器浏览器（推荐）" : "服务器浏览器" },
                ]}
                value={where}
                onChange={(v) => {
                  if (inProgress) return;
                  whereTouchedRef.current = true;
                  setWhere(v);
                  reset();
                  setError("");
                }}
              />
              <p className="mt-1.5 text-small text-muted-foreground">
                {where === "import"
                  ? "用 Chrome / Edge 自带的录制器录（F12 → 录制器 / Recorder），导出 JSON 再导进来。浏览器就是你平时用的那个，你的电脑和服务器两边都不用装任何东西。"
                  : where === "local"
                    ? "浏览器在你自己的电脑上打开，录完自动把脚本回传给平台。需要本机有 Python 3.10+；执行用例仍然跑在服务器上。"
                    : serverDefault
                      ? `浏览器由后端直接打开（${caps?.reason}），点「打开浏览器并录制」就能操作，本机不用装任何东西。`
                      : caps
                        ? `后端现在开不出能看见的浏览器：${caps.reason}。要走这条路得让镜像带 noVNC 并设 ENABLE_RECORDER_VNC=true，否则建议用「浏览器自带」。`
                        : "浏览器开在服务器上。容器部署需要镜像带 noVNC 且 ENABLE_RECORDER_VNC=true，否则你看不到也点不到那个浏览器。"}
              </p>
            </div>
            {where === "import" ? (
              <div>
                <label className="mb-1.5 block text-small text-muted-foreground">用例名称</label>
                <Input
                  className="w-full"
                  placeholder="留空则用录制文件里的名称"
                  value={importName}
                  onChange={(e) => setImportName(e.target.value)}
                />
              </div>
            ) : (
              <>
                <div>
                  <label className="mb-1.5 block text-small text-muted-foreground">用例名称</label>
                  <Input className="w-full" value={name} onChange={(e) => setName(e.target.value)} disabled={inProgress} />
                </div>
                <div>
                  <label className="mb-1.5 block text-small text-muted-foreground">录制地址</label>
                  <Input className="w-full font-mono" value={url} onChange={(e) => setUrl(e.target.value)} disabled={inProgress} />
                </div>
              </>
            )}
            {job ? (
              <>
                <div
                  className={
                    scriptReady
                      ? "rounded-md border border-border bg-muted/40 p-3 text-small text-foreground"
                      : "rounded-md border border-destructive/30 bg-destructive/5 p-3 text-small text-foreground"
                  }
                >
                  <div className="flex items-center gap-2 font-medium">
                    {scriptReady ? (
                      <>
                        <span className="h-2 w-2 rounded-full bg-primary" />已收到录制脚本 · 共 {seconds}s
                      </>
                    ) : (
                      <>
                        <span className="h-2 w-2 animate-pulse rounded-full bg-destructive" />等待本机回传 · {seconds}s
                      </>
                    )}
                  </div>
                  <p className="mt-1 text-muted-foreground">
                    {scriptReady
                      ? "点击「生成用例」把脚本解析成可编辑的 UI 步骤。"
                      : "在你的电脑上执行下面的脚本：浏览器会打开，操作完直接关掉浏览器窗口，脚本会自动回传。"}
                  </p>
                </div>
                <div className="flex items-center justify-between gap-2">
                  <Segmented<Platform>
                    options={[
                      { value: "powershell", label: "Windows" },
                      { value: "shell", label: "macOS / Linux" },
                    ]}
                    value={platform}
                    onChange={setPlatform}
                  />
                  <div className="flex items-center gap-2">
                    <Button size="sm" variant="default" onClick={copyScript}>
                      {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
                      {copied ? "已复制" : "复制脚本"}
                    </Button>
                    <Button
                      size="sm"
                      variant="default"
                      onClick={() => downloadClientScript(platform, script, job.id)}
                    >
                      <Download className="h-3.5 w-3.5" />
                      下载 {platform === "powershell" ? ".ps1" : ".sh"}
                    </Button>
                  </div>
                </div>
                <Textarea className="h-40 w-full font-mono text-caption" readOnly value={script} />
                <p className="text-small text-muted-foreground">
                  {platform === "powershell"
                    ? "整段粘进 PowerShell 窗口回车，或下载后右键「使用 PowerShell 运行」。"
                    : "下载后执行 bash prism-record-*.sh（需要本机有图形界面）。"}
                  {" "}脚本里带这次录制的一次性回传凭据（2 小时内有效，只能回传一次），请勿转发给他人。
                </p>
              </>
            ) : inProgress ? (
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
                    : "请在后端打开的那个浏览器窗口里完成操作（容器部署时是 noVNC 页面），结束后回到这里点击“停止录制并生成用例”。"}
                </p>
              </div>
            ) : where === "import" ? (
              <>
                <div className="rounded-md border border-border bg-muted/40 p-3 text-small text-foreground">
                  <p className="font-medium">在 Chrome / Edge 里录，三步导出</p>
                  <ol className="mt-1.5 list-decimal space-y-1 pl-5 text-muted-foreground">
                    <li>打开要测的页面，按 F12 打开开发者工具，切到「录制器 / Recorder」面板（找不到就点面板栏的 » 更多）。</li>
                    <li>点「创建新的录制」，填个名字开始录，在页面上正常操作，完事点「结束录制」。</li>
                    <li>点录制右上角的导出图标，选「JSON」下载，把文件拖到下面的按钮里（或直接粘贴内容）。</li>
                  </ol>
                </div>
                <div className="flex items-center gap-2">
                  <input
                    ref={fileRef}
                    type="file"
                    accept=".json,application/json"
                    className="hidden"
                    onChange={pickFile}
                  />
                  <Button size="sm" variant="default" onClick={() => fileRef.current?.click()}>
                    <Upload className="h-3.5 w-3.5" />
                    选择导出的 JSON 文件
                  </Button>
                  <span className="truncate text-small text-muted-foreground">
                    {fileName || "也可以直接把 JSON 粘到下面"}
                  </span>
                </div>
                <Textarea
                  className="h-40 w-full font-mono text-caption"
                  placeholder='{"title": "Recording ...", "steps": [ ... ]}'
                  value={recorderJson}
                  onChange={(e) => {
                    setRecorderJson(e.target.value);
                    setFileName("");
                  }}
                />
                <p className="text-small text-muted-foreground">
                  录制器里的滚动、网络模拟等步骤在平台里没有对应动作，导入时会逐条告诉你哪几步没进来；
                  aria 定位的元素也会跳过（那不是可执行的选择器）。原始脚本会完整保存在用例的「脚本」页签。
                </p>
              </>
            ) : (
              <p className="text-small text-muted-foreground">系统使用 Playwright codegen 记录操作，解析成可编辑的 UI 步骤，并保留 pytest 原生脚本。</p>
            )}
          </>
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
