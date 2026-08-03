/** 路由切换骨架屏 —— Minimal:发丝分层、muted 占位;eyebrow 眉题随收敛改 muted。 */
export default function Loading() {
  return (
    <div className="space-y-10">
      {/* 标题骨架 —— 预演 eyebrow(朱砂细条)+ 陡层级 title */}
      <div className="space-y-2.5">
        <div className="h-3 w-16 animate-pulse rounded bg-muted" />
        <div className="h-8 w-44 animate-pulse rounded bg-muted" />
        <div className="h-4 w-64 animate-pulse rounded bg-muted/60" />
      </div>

      {/* 指标骨架 —— 对齐 dashboard 的发丝分隔区 */}
      <div className="grid grid-cols-2 gap-x-8 gap-y-10 border-b border-border py-10 lg:grid-cols-4">
        {Array.from({ length: 4 }).map((_, i) => (
          <div key={i} className="space-y-3">
            <div className="h-3 w-16 animate-pulse rounded bg-muted" />
            <div className="h-8 w-24 animate-pulse rounded bg-muted/80" />
            <div className="h-3 w-12 animate-pulse rounded bg-muted/60" />
          </div>
        ))}
      </div>

      {/* 表格骨架 */}
      <div className="space-y-3">
        <div className="h-5 w-32 animate-pulse rounded bg-muted" />
        {Array.from({ length: 5 }).map((_, i) => (
          <div key={i} className="h-11 animate-pulse rounded bg-muted/40" />
        ))}
      </div>
    </div>
  );
}
