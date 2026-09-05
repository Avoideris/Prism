"use client";

import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { cn } from "@/lib/utils";

export interface ContextMenuItem {
  /** 菜单项文案 */
  label: string;
  /** 左侧图标（lucide 图标元素） */
  icon?: React.ReactNode;
  /** 点击回调；返回 Promise 时菜单立即关闭，不等待 */
  onSelect: () => void;
  /** 删除类操作：文案与 hover 走 destructive */
  destructive?: boolean;
  /** 置灰不可选 */
  disabled?: boolean;
  /** 在该项之前插入一条分隔线 */
  separatorBefore?: boolean;
}

export interface ContextMenuState {
  x: number;
  y: number;
  items: ContextMenuItem[];
}

/**
 * 右键菜单 —— 树节点就地增删改。
 *
 * 定位用 fixed + 视口夹紧（贴边时向左/上翻），避免菜单被裁切。
 * 键盘可达：↑↓ 移动、Enter 选中、Esc 关闭，打开时焦点进入菜单。
 */
export function ContextMenu({
  state,
  onClose,
}: {
  state: ContextMenuState | null;
  onClose: () => void;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const [mounted, setMounted] = useState(false);
  const [pos, setPos] = useState({ x: 0, y: 0 });
  const [active, setActive] = useState(-1);

  useEffect(() => setMounted(true), []);

  // 打开时重置高亮项
  useEffect(() => {
    if (state) setActive(-1);
  }, [state]);

  // 视口夹紧：绘制前算好最终位置，避免菜单闪一下再跳
  useLayoutEffect(() => {
    if (!state || !ref.current) return;
    const { offsetWidth: w, offsetHeight: h } = ref.current;
    const pad = 8;
    setPos({
      x: Math.min(state.x, window.innerWidth - w - pad),
      y: Math.min(state.y, window.innerHeight - h - pad),
    });
    // 菜单是 fixed 的，"滚过去看它"本来就无意义；preventScroll 免得 focus() 顺手滚一下
    // 祖先滚动容器——那一下会被下面"任意滚动即关闭"听成用户滚动，菜单刚开就自己没了。
    ref.current.focus({ preventScroll: true });
  }, [state]);

  /**
   * Esc 关菜单——**且把这个键吃掉**，不许它继续走到外层弹窗。
   *
   * 这里不能只在下面 `onKeyDown` 里 `stopPropagation()`：App Router 把整个 `document`
   * 交给 React 水合，React 的委托监听因此就挂在 `document` 的冒泡阶段，和 `Modal`／`Popover`
   * 自己那句 `document.addEventListener("keydown", onEsc)` **同节点同阶段**——`stopPropagation`
   * 管不了同节点的其他监听（那是 `stopImmediatePropagation` 的活），于是「右键点开菜单、又不想
   * 提了、按 Esc」会连着把「新增接口」弹窗一起关掉，未保存的接口就没了。
   *
   * 捕获阶段的 document 监听是整条派发路径上最先跑的一环，在这里 `stopPropagation()`
   * 才能让冒泡阶段的 document 监听压根收不到——最内层的浮层吃掉 Esc，本来也是该有的层级。
   */
  useEffect(() => {
    if (!state) return;
    const onEsc = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      e.preventDefault();
      e.stopPropagation();
      onClose();
    };
    document.addEventListener("keydown", onEsc, true);
    return () => document.removeEventListener("keydown", onEsc, true);
  }, [state, onClose]);

  // 外部点击 / 滚动 / 窗口变化即关闭（右键他处由 contextmenu 再次打开）
  useEffect(() => {
    if (!state) return;
    const onDown = (e: MouseEvent) => {
      if (!ref.current?.contains(e.target as Node)) onClose();
    };
    const close = () => onClose();
    document.addEventListener("mousedown", onDown);
    window.addEventListener("resize", close);
    // capture: 任意容器滚动都关，不只 window
    window.addEventListener("scroll", close, true);
    return () => {
      document.removeEventListener("mousedown", onDown);
      window.removeEventListener("resize", close);
      window.removeEventListener("scroll", close, true);
    };
  }, [state, onClose]);

  if (!state || !mounted) return null;

  const items = state.items;
  const enabled = items
    .map((it, i) => (it.disabled ? -1 : i))
    .filter((i) => i >= 0);

  function step(dir: 1 | -1) {
    if (enabled.length === 0) return;
    const cur = enabled.indexOf(active);
    const next =
      cur === -1
        ? dir === 1
          ? enabled[0]
          : enabled[enabled.length - 1]
        : enabled[(cur + dir + enabled.length) % enabled.length];
    setActive(next);
  }

  function choose(item: ContextMenuItem) {
    if (item.disabled) return;
    onClose();
    item.onSelect();
  }

  return createPortal(
    <div
      ref={ref}
      role="menu"
      tabIndex={-1}
      data-surface="overlay"
      style={{ left: pos.x, top: pos.y }}
      className="fixed z-50 min-w-[168px] rounded-md border border-border bg-popover py-1 text-popover-foreground outline-none"
      onKeyDown={(e) => {
        // Esc 不在这儿：上面那个捕获监听已经把它拦下了（写两处只会有一处生效）
        if (e.key === "ArrowDown") {
          e.preventDefault();
          step(1);
        } else if (e.key === "ArrowUp") {
          e.preventDefault();
          step(-1);
        } else if (e.key === "Enter" && active >= 0) {
          e.preventDefault();
          choose(items[active]);
        }
      }}
      // 菜单自身上右键不冒泡到父节点，避免连开两层
      onContextMenu={(e) => e.preventDefault()}
    >
      {items.map((item, i) => (
        <div key={`${item.label}-${i}`}>
          {item.separatorBefore && <div className="my-1 h-px bg-border" />}
          <button
            role="menuitem"
            disabled={item.disabled}
            onMouseEnter={() => setActive(i)}
            onClick={() => choose(item)}
            className={cn(
              "flex w-full items-center gap-2.5 px-3 py-1.5 text-left text-small transition-colors",
              item.disabled
                ? "cursor-not-allowed text-faint-foreground"
                : item.destructive
                ? "text-muted-foreground hover:bg-destructive/10 hover:text-destructive"
                : "text-muted-foreground hover:bg-muted hover:text-foreground",
              active === i &&
                !item.disabled &&
                (item.destructive
                  ? "bg-destructive/10 text-destructive"
                  : "bg-muted text-foreground")
            )}
          >
            <span className="flex h-4 w-4 shrink-0 items-center justify-center text-faint-foreground">
              {item.icon}
            </span>
            {item.label}
          </button>
        </div>
      ))}
    </div>,
    document.body
  );
}

/**
 * 右键菜单状态管理。
 *
 * 用法：
 *   const menu = useContextMenu();
 *   <div onContextMenu={menu.open([{ label: "重命名", onSelect: ... }])} />
 *   <ContextMenu state={menu.state} onClose={menu.close} />
 */
export function useContextMenu() {
  const [state, setState] = useState<ContextMenuState | null>(null);
  return {
    state,
    close: () => setState(null),
    /** 生成 onContextMenu 处理器：阻止浏览器原生菜单并在光标处开菜单 */
    open:
      (items: ContextMenuItem[]) =>
      (e: React.MouseEvent) => {
        e.preventDefault();
        e.stopPropagation();
        setState({ x: e.clientX, y: e.clientY, items });
      },
  };
}
