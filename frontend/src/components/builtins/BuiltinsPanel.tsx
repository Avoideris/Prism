"use client";

import { useMemo, useState } from "react";
import { Check, Copy, Loader2 } from "lucide-react";
import { SearchInput } from "@/components/ui";
import { useBuiltins, useVariables, type BuiltinFn } from "@/lib/hooks";
import { cn } from "@/lib/utils";

/**
 * 内置函数与项目变量的速查面板（§5.32 / §5.34）。
 *
 * 清单全部来自后端 `GET /design/builtins`，前端不维护副本：抄一份必然漂成假话
 * （本仓在登录页文案上栽过一次——刻着三条平台其实没有的用法）。
 * 「本项目变量」那一组来自 `useVariables`，让人在同一屏看清 `${可用的名字}` 有哪些。
 *
 * 布局：**头部固定、只有清单滚动**。这面板装在弹窗里，早先整块一起滚，
 * 于是搜索框会滚出视野、开屏还被两段说明挤到只剩两条函数可见。
 * 说明压成一行一句的要点条；清单在宽屏下两列，18 个函数一眼扫得完。
 *
 * `fill`（装在弹窗里时置位）决定清单的高度**从哪来**，这是「最后一条显示不全」那条的修法：
 * 清单原先一律 `max-h-[min(58vh,26rem)]`——凭空猜的高度，不知道自己上面还压着 153px 说明条
 * 与 32px 搜索框，也不知道弹窗自己还要扣掉标题栏与留白。视口矮到 ~710px 以下（125% 缩放
 * 的 1080 屏就是这个数）时面板就比弹窗正文高，清单的**下边缘落到可视区外面**，在清单里
 * 再怎么滚也差半截；`overscroll-contain` 又不把滚轮传给外层，于是那半截是**到不了**的，
 * 不是"再滚一下就好"。
 *
 * 修法是让清单吃"剩下的空间"而不是猜一个数：`fill` 下清单 `flex-1`，面板整体靠 flex-shrink
 * 收到弹窗正文的实际高度（`Modal fill` 把正文改成纵向 flex 才收得到，见那边的注释——
 * 子元素写 `h-full` 在这里是不生效的）。`max-h-[26rem]` 留着两个作用：高视口下观感与原先
 * 一模一样（面板天然高度仍是 625px，弹窗不会自己长满整屏），以及它同时**限住了清单参与
 * 弹窗高度计算时的贡献值**——去掉它，弹窗会按清单的完整内容高（830px）去要空间。
 * 常驻页签那份（测试数据 → 内置函数）没有弹窗给它定高，继续用 `max-h` 收着。
 * 门禁：`scripts/ui-verify/_verify_builtins_panel.mjs`（三种姿态量正文溢出与末条三行）。
 */
export function BuiltinsPanel({
  projectId,
  fill = false,
  onPick,
}: {
  projectId: number | null;
  /** 装在定高容器（弹窗）里：面板撑满，清单吃掉剩余空间 */
  fill?: boolean;
  /**
   * 给出「插入」入口：调用方拿到写法串自己往光标处插。
   *
   * 不传就只有复制按钮——面板还挂在四处只读速查的地方（接口 Headers/Params/Body、
   * 元素定位表达式），那些地方没有"往哪插"的概念。**插入不替掉复制**：复制是跨字段、
   * 跨页面搬写法的唯一手段。
   */
  onPick?: (usage: string) => void;
}) {
  const { data: groups, isLoading, error } = useBuiltins();
  const { data: variables } = useVariables(projectId);
  const [keyword, setKeyword] = useState("");
  const kw = keyword.trim().toLowerCase();

  const filtered = useMemo(() => {
    if (!groups) return [];
    if (!kw) return groups;
    // 名字、签名、说明三处都能搜到：用户可能记得"随机"两个字，也可能只记得 random
    return groups
      .map((g) => ({
        ...g,
        items: g.items.filter((i) =>
          [i.name, i.signature, i.description, i.group].some((t) =>
            t.toLowerCase().includes(kw)
          )
        ),
      }))
      .filter((g) => g.items.length > 0);
  }, [groups, kw]);

  const vars = useMemo(() => {
    const rows = (variables ?? []).filter((v) => v.name);
    if (!kw) return rows;
    return rows.filter((v) =>
      [v.name, v.value ?? "", v.description ?? ""].some((t) => t.toLowerCase().includes(kw))
    );
  }, [variables, kw]);

  const empty = !isLoading && !error && filtered.length === 0;

  return (
    <div
      data-builtins-panel
      className={cn("flex min-h-0 flex-col gap-3", fill && "shrink")}
    >
      <div className="shrink-0 space-y-1.5 rounded-md border border-border bg-muted/40 px-3 py-2.5">
        <Tip>
          路径 / 请求头 / 参数 / 请求体、元素定位表达式里都能写 <C>{"${字段名}"}</C> 引用变量，
          <C>{"${$函数名}"}</C> 调用内置函数（<C>{"{{同名写法}}"}</C> 等价）。
        </Tip>
        <Tip>
          替换在服务端。<b className="font-medium text-foreground">名字写错就直接判失败、不发请求</b>
          ，报文点名是哪个占位符；要原样发出去写成 <C>{"\\${…}"}</C> 转义。
        </Tip>
        <Tip>
          <b className="font-medium text-foreground">同一次请求里同一个写法只求值一次</b>
          ——<C>{"${$uuid}"}</C> 写在两个字段就是同一个值（验证码关联、
          <C>{"${$md5(${$timestampMs})}"}</C> 这种签名靠它才对得上）。要多个不同值就加后缀：
          <C>{"${$uuid#a}"}</C> / <C>{"${$uuid#b}"}</C>。
        </Tip>
      </div>

      <SearchInput
        grow
        // shrink-0：矮视口下面板整体被收缩时，别把 32px 的搜索框压成 24px（实测会）
        className="shrink-0"
        placeholder="搜函数名、说明或变量名"
        value={keyword}
        onChange={(e) => setKeyword(e.target.value)}
      />

      {isLoading && (
        <div className="flex items-center gap-2 py-6 text-small text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" />
          正在读取清单
        </div>
      )}
      {error && (
        <div className="rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-small text-destructive">
          清单读取失败，请确认后端已启动
        </div>
      )}

      {!isLoading && !error && (
        <div
          data-builtins-list
          className={cn(
            "overflow-y-auto overscroll-contain rounded-md border border-border bg-card",
            // fill：吃掉剩余空间（矮视口下自己变矮，而不是把下边缘顶出可视区）
            fill ? "min-h-[8rem] flex-1 max-h-[26rem]" : "min-h-0 max-h-[min(58vh,26rem)]"
          )}
        >
          {projectId !== null && (
            <Group title="本项目变量" count={vars.length}>
              {vars.length === 0 ? (
                <p className="col-span-full px-3 py-2 text-small text-faint-foreground">
                  {kw
                    ? "没有匹配的变量"
                    : "还没有变量。在「测试数据」页新增全局变量后即可用 ${名字} 引用。"}
                </p>
              ) : (
                vars.map((v) => (
                  <Row
                    key={v.id}
                    copy={`\${${v.name}}`}
                    usage={`\${${v.name}}`}
                    onPick={onPick}
                    description={v.description || "项目变量"}
                    example={v.value ?? ""}
                  />
                ))
              )}
            </Group>
          )}

          {filtered.map((g) => (
            <Group key={g.group} title={g.group} count={g.items.length}>
              {g.items.map((item) => (
                <Row
                  key={item.name}
                  copy={item.usage}
                  usage={item.usage}
                  onPick={onPick}
                  signature={item.signature}
                  description={item.description}
                  example={item.example}
                />
              ))}
            </Group>
          ))}

          {empty && (
            <p className="py-8 text-center text-small text-faint-foreground">
              没有匹配「{keyword}」的内置函数
            </p>
          )}
        </div>
      )}
    </div>
  );
}

/** 要点条的一行：小字、行距收紧，三条加起来仍比原先两段散文矮。 */
function Tip({ children }: { children: React.ReactNode }) {
  return <p className="text-xs leading-relaxed text-muted-foreground">{children}</p>;
}

/** 行内代码片。写法本身是这面板的主角，给它一点对比度。 */
function C({ children }: { children: React.ReactNode }) {
  return (
    <code className="mx-0.5 rounded bg-background/70 px-1 font-mono text-[11px] text-foreground">
      {children}
    </code>
  );
}

/**
 * 一个分组。标题吸顶（`sticky`）：滚到「随机」那一组时还看得见自己在哪一组里。
 * 用不透明的 `bg-muted` 而不是半透明——底下滚过去的是同色卡片，透出来就成了糊的。
 */
function Group({
  title,
  count,
  children,
}: {
  title: string;
  count: number;
  children: React.ReactNode;
}) {
  return (
    <section>
      <div className="sticky top-0 z-10 flex items-center gap-1.5 border-b border-border bg-muted px-3 py-1.5 text-xs font-medium text-muted-foreground">
        {title}
        {count > 0 && <span className="text-faint-foreground">{count}</span>}
      </div>
      <div className="grid grid-cols-1 gap-px bg-border sm:grid-cols-2">{children}</div>
    </section>
  );
}

/** 一条：可复制的写法 + 签名 + 说明 + 示例输出。两列布局下要能被压窄，全部 truncate。 */
function Row({
  copy,
  usage,
  signature,
  description,
  example,
  onPick,
}: {
  copy: string;
  usage: string;
  signature?: string;
  description: string;
  example: string;
  onPick?: (usage: string) => void;
}) {
  const [copied, setCopied] = useState(false);

  async function handleCopy() {
    try {
      await navigator.clipboard.writeText(copy);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1200);
    } catch {
      // 非 HTTPS 且非 localhost 时 clipboard 不可用；写法本身在界面上可读，手抄即可
    }
  }

  return (
    <div
      data-builtins-row
      className="group flex items-start gap-2 bg-card px-3 py-1.5 transition-colors hover:bg-muted/50"
    >
      <div className="min-w-0 flex-1">
        <code className="block truncate font-mono text-small text-primary" title={usage}>
          {usage}
        </code>
        <div className="truncate text-xs text-muted-foreground" title={description}>
          {description}
        </div>
        <div className="flex items-baseline gap-2 font-mono text-[11px] text-faint-foreground">
          {signature && signature !== usage && (
            <span className="shrink-0 truncate" title={signature}>
              {signature}
            </span>
          )}
          {example !== "" && <span className="truncate">→ {example}</span>}
        </div>
      </div>
      {/* 插入排在复制之前：有插入入口时它才是主动作。两个都常驻，
          不做"有 onPick 就换掉复制"——复制是跨字段搬写法的唯一手段。 */}
      {onPick && (
        <button
          type="button"
          onClick={() => onPick(copy)}
          title="插入到光标处"
          aria-label={`插入 ${copy}`}
          className="mt-0.5 shrink-0 rounded px-1.5 py-1 text-[11px] text-muted-foreground opacity-0 transition-all hover:bg-primary/8 hover:text-primary focus-visible:opacity-100 group-hover:opacity-100"
        >
          插入
        </button>
      )}
      <button
        type="button"
        onClick={handleCopy}
        title="复制写法"
        aria-label={`复制 ${copy}`}
        className="mt-0.5 shrink-0 rounded p-1 text-faint-foreground opacity-0 transition-all hover:bg-primary/8 hover:text-primary focus-visible:opacity-100 group-hover:opacity-100"
      >
        {copied ? (
          <Check className="h-3.5 w-3.5 text-success" />
        ) : (
          <Copy className="h-3.5 w-3.5" />
        )}
      </button>
    </div>
  );
}

export type { BuiltinFn };
