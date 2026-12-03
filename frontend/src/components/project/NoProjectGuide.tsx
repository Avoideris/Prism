"use client";

import Link from "next/link";
import { FolderPlus, ArrowRight } from "lucide-react";

/**
 * 「还没有项目」引导块。
 *
 * 环境/数据/数据库/接口/元素/用例/套件等页面都挂在某个项目下：一个项目都没有时，
 * 这些页的筛选器是空的、新建按钮也无从落脚。与其显示「该项目下暂无 X」这种会让用户
 * 以为是选错项目的空态，不如直接说清「要先建项目」并给一个指到项目管理页的入口。
 *
 * 创建项目的表单是项目管理页上的弹窗（无独立新建路由），所以这里指到 /project/list 并带上
 * `?new=1` —— 该页读到后会自动弹出新建弹窗（见 project/list 的 mount effect），少一次点击。
 */
export function NoProjectGuide({ feature }: { feature: string }) {
  return (
    <div className="flex flex-col items-center justify-center rounded-lg border border-dashed border-border/70 px-6 py-20 text-center">
      <div className="mb-4 flex h-14 w-14 items-center justify-center rounded-full bg-primary/10 text-primary">
        <FolderPlus className="h-7 w-7" />
      </div>
      <h3 className="mb-1.5 text-headline text-foreground">还没有任何项目</h3>
      <p className="mb-6 max-w-sm text-body text-muted-foreground">
        {feature}挂在具体项目下。先创建一个项目，再回到这里就能开始配置了。
      </p>
      <Link
        href="/project/list?new=1"
        className="inline-flex items-center gap-2 rounded-md bg-primary px-5 py-2.5 text-body font-medium text-primary-foreground transition-colors hover:bg-primary/90"
      >
        <FolderPlus className="h-4 w-4" />
        去新建项目
        <ArrowRight className="h-4 w-4" />
      </Link>
    </div>
  );
}
