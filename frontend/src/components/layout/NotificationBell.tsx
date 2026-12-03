"use client";

import { useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { Bell, CheckCircle2, XCircle } from "lucide-react";
import { EmptyState } from "@/components/ui";
import { pushDeepLink } from "@/lib/deepLink";
import {
  markAllNotificationsRead,
  markNotificationRead,
  useNotifications,
  type NotificationItem,
} from "@/lib/hooks";
import { cn, formatRelativeTime } from "@/lib/utils";
import { ICON_BTN, OVERLAY_PANEL } from "./shellUi";

/**
 * 一条通知点下去该落到哪。返回 null → 只标已读、不跳转。
 *
 * 两种 null 都得拦住：`source_id === null`（从来就没有源）与 `source_deleted`
 * （当初有源、现在没了）。**后一条以前是判不出来的**：模型刻意不给 source_id 加外键，
 * 删记录时也不清它，于是这里那句 `source_id === null` 对"记录被删"这种情况永远不成立——
 * 分支写着退化逻辑，实际一次都没走到过，点下去就是跳到一个 404 的 record 上静默无反应。
 * 现在由后端在读的时候算出 `source_deleted`（见 `inbox.resolve_dead_sources`）。
 */
function targetOf(n: NotificationItem): { path: string; key: string } | null {
  if (n.source_id === null || n.source_deleted) return null;
  if (n.category === "execution") return { path: "/execution/records", key: "record" };
  if (n.category === "ai_chat") return { path: "/ai/chat", key: "session" };
  return null; // 将来新增的类别：先只标已读，不猜路由
}

/**
 * 源被删掉的行尾提示。**只对 `source_deleted` 出**：无源通知（`source_id === null`）
 * 没什么"被删"可说，给它挂个「已删除」是假话。
 */
function deadHint(n: NotificationItem): string | null {
  if (!n.source_deleted) return null;
  if (n.category === "execution") return "执行记录已删除";
  if (n.category === "ai_chat") return "会话已删除";
  return "来源已删除";
}

/**
 * 右上角铃铛：站内通知收件箱。
 *
 * 角标读**真实未读数**——此前这里是一颗写死在模板里、永远亮着的红点。
 * 弹层**条件挂载**（`{open && …}`）：`header` 的取证脚本断言最后一个 `<button>`
 * 贴右，弹层里的按钮常挂着就会把那条断言顶翻。
 */
export function NotificationBell() {
  const router = useRouter();
  const { data } = useNotifications();
  const [open, setOpen] = useState(false);
  const [clearing, setClearing] = useState(false);
  const boxRef = useRef<HTMLDivElement>(null);

  // 点外面关掉。与 Topbar 里 palette / 用户菜单同一套写法。
  useEffect(() => {
    function onClick(e: MouseEvent) {
      if (boxRef.current && !boxRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    }
    document.addEventListener("mousedown", onClick);
    return () => document.removeEventListener("mousedown", onClick);
  }, []);

  const items = data?.items ?? [];
  const unread = data?.unread ?? 0;

  async function onPick(n: NotificationItem) {
    const target = targetOf(n);
    /* 跳得动才关弹层。**源没了就刻意留着**：关掉又不跳，看着就是"点了没反应"——
       用户报的正是这个。留着能看见这一行当场从加粗竖条变成灰行，那一下变化本身就是回执，
       和下面「全部已读」不关弹层同一个道理。 */
    if (target !== null) setOpen(false);
    if (target && n.source_id !== null) {
      // 包一层箭头函数而不是直接传 router.push：别把方法从它的对象上摘下来
      pushDeepLink((href) => router.push(href), target.path, target.key, n.source_id);
    }
    // 标已读放最后：失败了也不该拦住跳转（人已经看见这条了）
    try {
      if (n.read_at === null) await markNotificationRead(n.id);
    } catch {
      // 静默：下一轮轮询会把真实已读状态拉回来
    }
  }

  /**
   * 全部已读。**刻意不关弹层**：人点它的目的是清红点，不是关窗口——列表当场从
   * 加粗竖条变成灰行，本身就是这次操作的回执。
   */
  async function onReadAll() {
    setClearing(true);
    try {
      await markAllNotificationsRead();
    } catch {
      // 静默：与单条标已读同一策略，下一轮轮询会把真实状态拉回来
    } finally {
      setClearing(false);
    }
  }

  return (
    <div className="relative shrink-0" ref={boxRef}>
      <button
        aria-label="通知"
        onClick={() => setOpen((v) => !v)}
        className={cn(ICON_BTN, "relative")}
      >
        <Bell className="h-[18px] w-[18px]" />
        {unread > 0 && (
          <span className="absolute -right-0.5 -top-0.5 flex h-4 min-w-4 items-center justify-center rounded-full bg-vermilion px-1 text-[10px] font-medium leading-none text-vermilion-foreground">
            {unread > 99 ? "99+" : unread}
          </span>
        )}
      </button>

      {open && (
        <div
          data-surface="overlay"
          /* 宽度分档，不是审美问题而是**窄屏会被切掉左边**：弹层 right-0 对齐的是
             铃铛按钮的右缘，而铃铛右边还压着用户菜单。390px 下铃铛右缘在 298px，
             w-80（320px）于是从 -22px 起画，左侧整整少一截。max-w 治不了这个——
             越界来自定位，不是宽度超限。
             所以 sm 以下按可用宽算：100vw - 16(左内边距) - 76(用户菜单 68 + gap-2 8)
             - 16(右内边距) = 100vw - 6.75rem，任何窄度下左缘都稳定落在 16px。
             sm 及以上屏够宽，回到固定 w-80。
             **这个常量和顶栏右簇的宽度是死绑的**：用户菜单在 sm 以下把名字藏了
             （`hidden sm:inline`），所以它是个定值 —— p-1(4) + 头像 28 + gap-2(8)
             + 箭头 16 + pr-3(12) = 68。§5.38 把 pr-2 改成 pr-3 收胶囊，这里就从
             6.5rem（当时是 64）跟着变成 6.75rem。改右簇的任何内边距都要回来重算，
             `_verify_notify_bell.mjs` 的「左缘对齐页面内边距 16px」会先炸给你看。 */
          className={cn(OVERLAY_PANEL, "w-[calc(100vw_-_6.75rem)] sm:w-80")}
        >
          <div className="flex items-center justify-between gap-2 border-b border-border px-3 py-2">
            <span className="text-caption font-medium uppercase tracking-wide text-muted-foreground">
              通知
            </span>
            {unread > 0 && (
              <span className="flex shrink-0 items-center gap-2">
                <span className="text-caption text-muted-foreground">{unread} 条未读</span>
                <button
                  aria-label="全部已读"
                  onClick={onReadAll}
                  disabled={clearing}
                  className="rounded text-caption text-primary transition-colors hover:underline disabled:cursor-not-allowed disabled:text-muted-foreground"
                >
                  全部已读
                </button>
              </span>
            )}
          </div>

          {items.length === 0 ? (
            <div className="p-3">
              <EmptyState title="暂无通知" />
            </div>
          ) : (
            /* data-notify-list 是取证钩子：表头现在也有按钮（全部已读），
               门禁数条目时不能再拿 `弹层内所有 button` 当行数。 */
            <div data-notify-list className="max-h-96 overflow-y-auto py-1">
              {items.map((n) => {
                const isUnread = n.read_at === null;
                const ok = n.level === "success";
                const dead = deadHint(n);
                return (
                  <button
                    key={n.id}
                    onClick={() => onPick(n)}
                    data-notify-dead={dead ? "1" : undefined}
                    className={cn(
                      "flex w-full items-start gap-2.5 border-l-2 px-3 py-2.5 text-left transition-colors hover:bg-muted",
                      isUnread ? "border-l-primary" : "border-l-transparent"
                    )}
                  >
                    {ok ? (
                      <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-success" />
                    ) : (
                      <XCircle className="mt-0.5 h-4 w-4 shrink-0 text-destructive" />
                    )}
                    <span className="min-w-0 flex-1">
                      <span
                        className={cn(
                          "block truncate text-small",
                          isUnread
                            ? "font-medium text-foreground"
                            : "text-muted-foreground"
                        )}
                      >
                        {n.title}
                      </span>
                      {n.body && (
                        <span className="mt-0.5 line-clamp-2 block text-caption text-muted-foreground">
                          {n.body}
                        </span>
                      )}
                      <span className="mt-1 flex items-center gap-1.5 text-caption text-faint-foreground">
                        {formatRelativeTime(n.created_at)}
                        {/* 提示写在点之前，而不是点完弹个 toast：人看见"已删除"就不会
                            去点它等跳转，比事后解释为什么没跳好。 */}
                        {dead && (
                          <span
                            data-notify-dead-hint
                            className="shrink-0 rounded-full bg-muted px-1.5 py-px text-caption text-muted-foreground"
                          >
                            {dead}
                          </span>
                        )}
                      </span>
                    </span>
                    {isUnread && (
                      <span
                        aria-hidden
                        className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-vermilion"
                      />
                    )}
                  </button>
                );
              })}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
