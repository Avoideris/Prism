"use client";

import dynamic from "next/dynamic";
import { Maximize2, Minimize2 } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { useTheme } from "@/lib/useTheme";

/**
 * Monaco 编辑器包装。
 *
 * 必须 ssr:false —— Monaco 依赖 window，SSR 阶段会报 "window is not defined"。
 * 这里统一隔离该问题，其他组件直接用 <CodeEditor />。
 */
const MonacoEditor = dynamic(() => import("@monaco-editor/react"), {
  ssr: false,
  loading: () => (
    <div className="flex h-full items-center justify-center rounded-md border border-input bg-muted text-small text-muted-foreground">
      编辑器加载中...
    </div>
  ),
});

/** 拖拽调高的上下限：低于 160 连函数签名都看不全，高于 1200 已超出任何屏幕。 */
const MIN_HEIGHT = 160;
const MAX_HEIGHT = 1200;

/** `height` 形参是 CSS 长度（默认 "320px"）。拖拽要算数，先取出像素数。 */
function parsePx(height: string): number {
  const n = Number.parseFloat(height);
  return Number.isFinite(n) && n > 0 ? n : 320;
}

export function CodeEditor({
  value,
  onChange,
  language = "python",
  height = "320px",
}: {
  value: string;
  onChange: (value: string) => void;
  language?: string;
  height?: string;
}) {
  const { isDark } = useTheme();
  const [fullscreen, setFullscreen] = useState(false);
  // 拖拽后的高度（px）。null = 没拖过，用调用方给的 height —— 这样三处调用点
  // 各自的默认高度（280/360/320）依然生效，拖过之后才由本地状态接管。
  const [dragHeight, setDragHeight] = useState<number | null>(null);
  const dragFrom = useRef<{ y: number; h: number } | null>(null);

  // Esc 退出全屏：与 ui/index.tsx 里 Modal/Popover 同一套约定。
  // 只在全屏时挂，否则编辑器里按 Esc 会影响外层弹窗的关闭。
  useEffect(() => {
    if (!fullscreen) return;
    const onEsc = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        setFullscreen(false);
      }
    };
    document.addEventListener("keydown", onEsc);
    return () => document.removeEventListener("keydown", onEsc);
  }, [fullscreen]);

  // 全屏时锁 body 滚动：不锁的话滚轮滑到编辑器边界会继续滚背后的长表单。
  useEffect(() => {
    if (!fullscreen) return;
    const prev = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.body.style.overflow = prev;
    };
  }, [fullscreen]);

  const onPointerDown = useCallback(
    (e: React.PointerEvent<HTMLDivElement>) => {
      // 用 pointer capture 而不是往 document 挂 mousemove：拖到编辑器内部或
      // iframe 上时事件不会丢，松手也不需要手动清监听。
      e.preventDefault();
      e.currentTarget.setPointerCapture(e.pointerId);
      dragFrom.current = { y: e.clientY, h: dragHeight ?? parsePx(height) };
    },
    [dragHeight, height]
  );

  const onPointerMove = useCallback((e: React.PointerEvent<HTMLDivElement>) => {
    const from = dragFrom.current;
    if (!from) return;
    const next = from.h + (e.clientY - from.y);
    setDragHeight(Math.min(MAX_HEIGHT, Math.max(MIN_HEIGHT, next)));
  }, []);

  const onPointerUp = useCallback((e: React.PointerEvent<HTMLDivElement>) => {
    dragFrom.current = null;
    if (e.currentTarget.hasPointerCapture(e.pointerId)) {
      e.currentTarget.releasePointerCapture(e.pointerId);
    }
  }, []);

  const editor = (
    <MonacoEditor
      height="100%"
      theme={isDark ? "vs-dark" : "light"}
      language={language}
      value={value}
      onChange={(v) => onChange(v ?? "")}
      options={{
        minimap: { enabled: false },
        fontSize: 13,
        lineNumbers: "on",
        scrollBeyondLastLine: false,
        automaticLayout: true,
        tabSize: 2,
        wordWrap: "on",
      }}
    />
  );

  // 全屏开关：绝对定位浮在右上角，不占编辑器高度（也就不会把三处默认高度挤掉一行）
  const toggle = (
    <button
      type="button"
      onClick={() => setFullscreen((v) => !v)}
      className="absolute right-2 top-2 z-10 rounded-md border border-input bg-background/85 p-1.5 text-muted-foreground opacity-60 backdrop-blur transition hover:text-foreground hover:opacity-100"
      aria-label={fullscreen ? "退出全屏" : "全屏编辑"}
      title={fullscreen ? "退出全屏（Esc）" : "全屏编辑"}
    >
      {fullscreen ? <Minimize2 className="size-4" /> : <Maximize2 className="size-4" />}
    </button>
  );

  if (fullscreen) {
    return (
      <div className="fixed inset-0 z-50 flex flex-col bg-background p-4">
        <div className="relative flex-1 overflow-hidden rounded-md border border-input">
          {toggle}
          {editor}
        </div>
      </div>
    );
  }

  return (
    <div>
      <div
        className="relative overflow-hidden rounded-md border border-input"
        style={{ height: dragHeight !== null ? `${dragHeight}px` : height }}
      >
        {toggle}
        {editor}
      </div>
      {/* 底边拖拽把手：ns-resize 光标 + 中间一道短横线，和表格列宽拖拽同一视觉语言 */}
      <div
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={onPointerUp}
        onDoubleClick={() => setDragHeight(null)}
        className="group flex h-2.5 cursor-ns-resize items-center justify-center touch-none select-none"
        title="拖拽调整高度（双击复位）"
        aria-label="拖拽调整编辑器高度"
      >
        <div className="h-0.5 w-8 rounded-full bg-border transition group-hover:bg-muted-foreground" />
      </div>
    </div>
  );
}
