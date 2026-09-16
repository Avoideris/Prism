"use client";

/**
 * 请求历史面板：展示某次压测的 request_samples（JMeter View Results Tree 对标）。
 * 样本池是失败优先的，头部必须连真实计数一起报，避免把失败占比读错。
 */
import { AlertTriangle, ListTree, X } from "lucide-react";
import { Button, Card } from "@/components/ui";
import type { PerfResultItem } from "@/lib/hooks";

export function RequestHistoryPanel({
  history,
  onClose,
}: {
  history: PerfResultItem;
  onClose: () => void;
}) {
  return (
    <>
      {/* 请求历史面板（并入报告流：点历史行的"请求历史"按钮 → 在此展开明细） */}
      <Card className="p-5" data-perf-requests>
          <div className="mb-4 flex items-center justify-between">
            <h4 className="flex items-center gap-2 text-body font-medium text-foreground">
              <ListTree className="h-4 w-4" /> 请求历史 · 结果 #{history.id}
              {/* 采样口径必须连真实计数一起报：样本池是**失败优先**的（池满时失败顶替成功），
                  只写"失败优先"会让人把"52/100 条失败"读成失败率 52%，而真实是 1705 次里错 52 次 = 3.05%。 */}
              <span className="text-caption font-normal text-muted-foreground">
                （{history.metrics?.request_samples?.length ?? 0} 条样本，失败优先采样，不代表真实比例
                {typeof history.metrics?.total === "number"
                  ? ` · 全程 ${history.metrics.total} 次请求 / 失败 ${history.metrics.errors ?? 0} 次 / ${history.metrics.error_rate ?? 0}%`
                  : ""}
                ）
              </span>
            </h4>
            <Button size="sm" variant="ghost" onClick={onClose}>
              <X className="h-3.5 w-3.5" /> 收起
            </Button>
          </div>
          {(history.metrics?.request_samples?.length ?? 0) === 0 ? (
            <p className="py-8 text-center text-small text-muted-foreground">
              该结果没有请求样本。
            </p>
          ) : (
            <div className="max-h-[70vh] space-y-2 overflow-y-auto pr-1">
              {[...(history.metrics?.request_samples ?? [])]
                .sort((a, b) => Number(a.ok) - Number(b.ok) || (b.rt_ms ?? 0) - (a.rt_ms ?? 0))
                .map((s, i) => (
                <div
                  key={i}
                  className={
                    "rounded-lg border px-3 py-2 " +
                    (s.ok ? "border-border" : "border-destructive/40 bg-destructive/5")
                  }
                >
                  <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-small">
                    <span className={s.ok ? "text-success font-semibold" : "text-destructive font-semibold"}>
                      {s.ok ? "✔ 成功" : "✘ 失败"}
                    </span>
                    <span className="font-mono font-semibold text-foreground">{s.name}</span>
                    <span className="tnum text-muted-foreground">
                      {s.status_code ?? "—"} · {s.rt_ms ?? 0}ms
                    </span>
                  </div>
                  {s.err && (
                    <p className="mt-1 text-small text-destructive">{s.err}</p>
                  )}
                  <div className="mt-1.5 space-y-1.5 text-caption text-muted-foreground">
                    <div>
                      <span className="font-medium text-foreground">请求头：</span>
                      <pre className="mt-0.5 max-h-32 overflow-y-auto whitespace-pre-wrap break-all rounded bg-muted/50 p-1.5 font-mono text-[11px]">
                        {JSON.stringify(s.req_headers ?? {}, null, 2)}
                      </pre>
                    </div>
                    <div>
                      <span className="font-medium text-foreground">参数：</span>
                      <pre className="mt-0.5 max-h-24 overflow-y-auto whitespace-pre-wrap break-all rounded bg-muted/50 p-1.5 font-mono text-[11px]">
                        {JSON.stringify(s.req_params ?? {}, null, 2)}
                      </pre>
                    </div>
                    <div>
                      <span className="font-medium text-foreground">请求体：</span>
                      <pre className="mt-0.5 max-h-40 overflow-y-auto whitespace-pre-wrap break-all rounded bg-muted/50 p-1.5 font-mono text-[11px]">
                        {s.req_body || "—"}
                      </pre>
                    </div>
                    <div>
                      <span className="font-medium text-foreground">响应体：</span>
                      <pre className="mt-0.5 max-h-60 overflow-y-auto whitespace-pre-wrap break-all rounded bg-muted/50 p-1.5 font-mono text-[11px]">
                        {s.resp_body || "—"}
                      </pre>
                    </div>
                  </div>
                  {(s.assertions?.length ?? 0) > 0 && (
                    <div className="mt-1.5 overflow-x-auto">
                      <table className="w-full text-caption tnum">
                        <thead>
                          <tr className="border-b border-border text-left text-muted-foreground">
                            <th className="py-1 pr-3 font-medium">断言类型</th>
                            <th className="py-1 pr-3 font-medium">期望</th>
                            <th className="py-1 pr-3 font-medium">实际</th>
                            <th className="py-1 font-medium">结果</th>
                          </tr>
                        </thead>
                        <tbody>
                          {s.assertions!.map((a: { type: string; expected: unknown; actual: unknown; status: string }, j: number) => (
                            <tr key={j} className="border-b border-border/50">
                              <td className="py-1 pr-3 font-mono">{a.type}</td>
                              <td className="max-w-40 break-all py-1 pr-3 font-mono text-[11px]">{String(a.expected)}</td>
                              <td className="max-w-40 break-all py-1 pr-3 font-mono text-[11px]">{String(a.actual)}</td>
                              <td className={a.status === "passed" ? "py-1 text-success" : "py-1 text-destructive"}>
                                {a.status === "passed" ? "通过" : "失败"}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </Card>
    </>
  );
}
