"use client";

import { useEffect, useRef } from "react";
import { cn } from "@/lib/utils";

/**
 * 侧边栏底部常驻的两只小动物（蓝 + 橙），沿用登录页 LoginMascots 的配色与描边。
 * 只有 idle 态 + 眼球跟随指针；尊重 reduced-motion 与触屏，颜色走 token 跟主题换。
 */

const SC_CSS = `
.sidebar-critters{display:flex;align-items:flex-end;gap:6px;height:40px}
.sidebar-critters .sc-figure{position:relative;flex:none;border:1.5px solid var(--border);transition:transform .2s ease}
.sidebar-critters .sc-figure--blue{width:26px;height:32px;background:#1e7bff;border-radius:10px 10px 4px 4px}
.sidebar-critters .sc-figure--orange{width:29px;height:29px;background:#ff8a1f;border-radius:50%;margin-bottom:2px}
.sidebar-critters .sc-eye{position:absolute;top:8px;width:8px;height:8px;background:#fff;border-radius:50%;overflow:hidden}
.sidebar-critters .sc-figure--blue .sc-eye--left{left:5px}
.sidebar-critters .sc-figure--blue .sc-eye--right{right:5px}
.sidebar-critters .sc-figure--orange .sc-eye--left{left:6px}
.sidebar-critters .sc-figure--orange .sc-eye--right{right:6px}
.sidebar-critters .sc-pupil{position:absolute;left:2px;top:2px;width:4px;height:4px;background:#111;border-radius:50%}
`;

export function SidebarCritters({ className = "" }: { className?: string }) {
  const rootRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const root = rootRef.current;
    if (!root || typeof window === "undefined") return;
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    if (window.matchMedia("(hover: none)").matches) return;

    let raf = 0;
    const pupils = Array.from(root.querySelectorAll<HTMLElement>(".sc-pupil"));
    const onMove = (e: PointerEvent) => {
      const rect = root.getBoundingClientRect();
      const mx = (e.clientX - rect.left) / rect.width - 0.5;
      const my = (e.clientY - rect.top) / rect.height - 0.5;
      const px = (mx * 3).toFixed(1);
      const py = (my * 2).toFixed(1);
      if (raf) cancelAnimationFrame(raf);
      raf = requestAnimationFrame(() => {
        pupils.forEach((p) =>
          p.style.setProperty("transform", `translate(${px}px, ${py}px)`)
        );
      });
    };
    window.addEventListener("pointermove", onMove);
    return () => {
      window.removeEventListener("pointermove", onMove);
      if (raf) cancelAnimationFrame(raf);
    };
  }, []);

  return (
    <div
      ref={rootRef}
      className={cn("sidebar-critters", className)}
      role="img"
      aria-label="侧边栏小动物（蓝与橙两只）"
    >
      <style>{SC_CSS}</style>
      <div className="sc-figure sc-figure--blue">
        <span className="sc-eye sc-eye--left">
          <i className="sc-pupil" />
        </span>
        <span className="sc-eye sc-eye--right">
          <i className="sc-pupil" />
        </span>
      </div>
      <div className="sc-figure sc-figure--orange">
        <span className="sc-eye sc-eye--left">
          <i className="sc-pupil" />
        </span>
        <span className="sc-eye sc-eye--right">
          <i className="sc-pupil" />
        </span>
      </div>
    </div>
  );
}
