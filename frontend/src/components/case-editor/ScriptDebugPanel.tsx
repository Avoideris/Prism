"use client";

import type { ScriptDebugResult } from "@/lib/hooks";

/** 脚本模板调试的结果面板（ScriptLibraryModal 编辑态用）。
 * 单独成文件是为了能单测（跟 Modal 走会连 Monaco 一起 import）。
 * stale=true = 结果还在但脚本已改：不清掉面板，而是把「这是改动前那一版的结果」标在脸上，避免拿旧结果验新脚本。
 */
export function ScriptDebugPanel({
  result,
  stale,
  language = "python",
}: {
  result: ScriptDebugResult;
  stale: boolean;
  /** 决定"沙箱是什么"与"输出叫什么"两句话。默认 python：调用方不传也不会说成假话。 */
  language?: string;
}) {
  // 跳过既不是成功也不是失败：语言不认、或部署机器没装 quickjs 时脚本一行都没跑，
  // 显示成"失败"会让人去改脚本，显示成"成功"则是撒谎（执行期正是静默跳过）。
  const verdict = result.skipped
    ? { label: "跳过", cls: "bg-warning/10 text-warning" }
    : result.ok
    ? { label: "成功", cls: "bg-success/10 text-success" }
    : { label: "失败", cls: "bg-destructive/10 text-destructive" };

  // 两种语言的隔离方式不是一回事，这句不能只写一份：Python 起受限子进程，
  // JS 是本进程内的 QuickJS 上下文。给 JS 也写"子进程隔离"就是假话，而且是
  // 会让人误判安全边界的那种假话。
  const isJs = language !== "python";
  const sandbox = isJs
    ? "沙箱与正式执行同一套（QuickJS 上下文，无网络/无 require）"
    : "沙箱与正式执行同一套（子进程隔离 + 受限内置）";
  const outputLabel = isJs ? "console.log / print 输出" : "print 输出";

  // kind 是后端枚举（new/changed/same）。中文在这里落地，界面上不许出现原值——
  // §5.42 那三处漏译就是"存英文、显示时缺一层翻译"这一个形状。
  const KIND_LABEL: Record<string, string> = {
    new: "新增",
    changed: "覆盖原值",
    same: "值未变",
  };
  const KIND_CLS: Record<string, string> = {
    new: "bg-success/10 text-success",
    changed: "bg-accent/10 text-foreground",
    same: "bg-muted text-faint-foreground",
  };

  return (
    <div
      data-script-debug-result
      data-verdict={result.skipped ? "skipped" : result.ok ? "ok" : "failed"}
      className="space-y-2.5 rounded-md border border-border bg-muted/30 p-3"
    >
      <div className="flex flex-wrap items-center gap-2">
        <span className={`rounded px-1.5 py-0.5 text-caption font-medium ${verdict.cls}`}>
          {verdict.label}
        </span>
        <span className="tnum text-caption text-faint-foreground">{result.elapsed_ms} ms</span>
        <span className="text-caption text-faint-foreground">{sandbox}，只是不落库</span>
      </div>

      {stale && (
        <p className="rounded border border-warning/30 bg-warning/10 px-2 py-1.5 text-caption text-warning">
          脚本在这次调试之后又改过了，下面是改动前那一版的结果。
        </p>
      )}

      {result.error && (
        <pre className="max-h-32 overflow-auto whitespace-pre-wrap break-words rounded border border-destructive/30 bg-destructive/5 px-2 py-1.5 font-mono text-caption text-destructive">
          {result.error}
        </pre>
      )}

      <div>
        <p className="mb-1 text-caption text-muted-foreground">{outputLabel}</p>
        {result.output ? (
          <pre className="max-h-40 overflow-auto whitespace-pre-wrap break-words rounded border border-border bg-card px-2 py-1.5 font-mono text-caption text-foreground">
            {result.output}
          </pre>
        ) : (
          <p className="text-caption text-faint-foreground">
            （脚本没有 {isJs ? "console.log" : "print"} 任何内容）
          </p>
        )}
      </div>

      <div>
        <p className="mb-1 text-caption text-muted-foreground">
          set_var 落下的变量（{result.set_vars.length}）
        </p>
        {result.set_vars.length === 0 ? (
          <p className="text-caption text-faint-foreground">
            （这段脚本没有给任何变量赋值；后续步骤的 ${"{"}变量名{"}"} 取不到东西）
          </p>
        ) : (
          <div className="space-y-1">
            {result.set_vars.map((row) => (
              <div
                key={row.name}
                className="flex items-start gap-2 rounded border border-border bg-card px-2 py-1"
              >
                <span className="shrink-0 font-mono text-caption text-foreground">{row.name}</span>
                <span
                  className={`shrink-0 rounded px-1 text-caption ${
                    KIND_CLS[row.kind] ?? "bg-muted text-faint-foreground"
                  }`}
                >
                  {KIND_LABEL[row.kind] ?? row.kind}
                </span>
                <span className="min-w-0 flex-1 break-all font-mono text-caption text-muted-foreground">
                  {typeof row.value === "string" ? row.value : JSON.stringify(row.value)}
                </span>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* 只列名字不列值：项目变量里有令牌密码，调试面板顺手回显一份就成了读密钥的入口
          （后端也不回值，见 `/design/scripts/debug` 的 available）。
          脚本自己 print 出来的是作者自己的输出，那条路不拦。 */}
      <p className="text-caption text-faint-foreground" title={result.available.join("、")}>
        脚本里 variables[…] 可取到 {result.available.length} 个项目变量
        {result.available.length > 0 && `：${result.available.slice(0, 6).join("、")}`}
        {result.available.length > 6 && " 等"}
        （出于安全不回显值）
      </p>
    </div>
  );
}
