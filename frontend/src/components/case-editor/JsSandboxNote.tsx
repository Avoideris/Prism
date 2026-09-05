"use client";

/** JS 脚本会怎么跑——用例前置 / 用例后置 / 接口前置 / 脚本库四处共用这一句。
 *
 * 收成一个组件是因为原来那句话在四个文件里各抄了一份：
 * 「JS 脚本可保存，但执行引擎暂不支持，运行时会跳过。」§5.46 装上 quickjs 之后
 * 这句话整句变成假的，而四份手抄件里改漏一份是必然的（§5.38 那次红在环境还是红在
 * 功能、§5.42 三处漏译都是同一形状）。
 *
 * 里面每一条都是真机量过的：`quickjs.Context()` 里 fetch / XMLHttpRequest /
 * setTimeout / setInterval / require / std / os 全是 undefined，console 也没有
 * （console.log 是本仓在沙箱前奏里补的，见 `runner/precondition._JS_PRELUDE`），
 * 30 秒来自 `run_pre_js` 的 `set_time_limit`。
 */
export function JsSandboxNote({ kind }: { kind: "前置" | "后置" }) {
  return (
    <p
      data-js-sandbox-note
      className="rounded-md border border-border bg-muted/30 px-3 py-2 text-small text-muted-foreground"
    >
      JS {kind}脚本在 <span className="font-medium text-foreground">QuickJS 沙箱</span>
      里执行（不是 Node）：可用 <code className="font-mono">set_var(&quot;名称&quot;, 值)</code>、
      <code className="font-mono">VARIABLES</code>、<code className="font-mono">console.log</code>；
      没有网络与文件访问，也没有 <code className="font-mono">require</code> /{" "}
      <code className="font-mono">setTimeout</code>，超过 30 秒会被掐断。
      部署机器装不上 quickjs 时这段脚本会被诚实跳过并记 warn，不会谎报通过。
    </p>
  );
}
