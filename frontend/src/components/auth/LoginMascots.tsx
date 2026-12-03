"use client";

import { useEffect, useRef } from "react";

export type MascotMood =
  | "idle"
  | "typing"
  | "password"
  | "peek"
  | "success"
  | "error";

const MOOD_LABEL: Record<MascotMood, string> = {
  idle: "两只小动物安静地看着你",
  typing: "小动物正注视着你输入用户名",
  password: "小动物捂住了眼睛，不偷看你的密码",
  peek: "小动物偷偷瞄了一眼你正在输入的密码",
  success: "小动物开心地笑了，登录成功",
  error: "小动物难过地看着你，登录失败",
};

export function LoginMascots({
  mood,
  className = "",
}: {
  mood: MascotMood;
  className?: string;
}) {
  const rootRef = useRef<HTMLDivElement>(null);
  const moodRef = useRef<MascotMood>(mood);

  useEffect(() => {
    moodRef.current = mood;
  }, [mood]);

  useEffect(() => {
    const root = rootRef.current;
    if (!root) return;
    const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    const touch = window.matchMedia?.("(hover: none)").matches;
    if (reduced || touch) return;

    let frame = 0;
    let lastX = 0;
    let lastY = 0;

    const apply = () => {
      frame = 0;
      if (moodRef.current !== "idle" && moodRef.current !== "success") return;
      root.querySelectorAll<HTMLElement>(".mascot-eye > i").forEach((pupil) => {
        const eye = pupil.parentElement;
        if (!eye) return;
        const r = eye.getBoundingClientRect();
        const cx = r.left + r.width / 2;
        const cy = r.top + r.height / 2;
        const angle = Math.atan2(lastY - cy, lastX - cx);
        const d = Math.min(2.5, Math.hypot(lastX - cx, lastY - cy) / 60);
        pupil.style.transform = `translate(${(Math.cos(angle) * d).toFixed(2)}px, ${(Math.sin(angle) * d).toFixed(2)}px)`;
      });
    };

    const move = (e: PointerEvent) => {
      lastX = e.clientX;
      lastY = e.clientY;
      if (moodRef.current !== "idle" && moodRef.current !== "success") return;
      if (!frame) frame = window.requestAnimationFrame(apply);
    };

    window.addEventListener("pointermove", move, { passive: true });
    return () => {
      window.removeEventListener("pointermove", move);
      if (frame) window.cancelAnimationFrame(frame);
    };
  }, []);

  return (
    <div
      ref={rootRef}
      role="img"
      aria-label={MOOD_LABEL[mood]}
      data-mood={mood}
      className={`login-mascots${className ? ` ${className}` : ""}`}
    >
      <style>{mascotCss}</style>
      <span className="mascot mascot--blue" aria-hidden="true">
        <span className="mascot-eye" style={{ left: 11, top: 24 }}>
          <i />
        </span>
        <span className="mascot-eye" style={{ left: 28, top: 24 }}>
          <i />
        </span>
        <span className="mascot-mouth" />
      </span>
      <span className="mascot mascot--orange" aria-hidden="true">
        <span className="mascot-eye" style={{ left: 9, top: 20 }}>
          <i />
        </span>
        <span className="mascot-eye" style={{ left: 25, top: 20 }}>
          <i />
        </span>
        <span className="mascot-mouth" />
      </span>
    </div>
  );
}

const mascotCss = `
.login-mascots {
  --mascot-blue: #1e7bff;
  --mascot-green: #22c55e;
  --mascot-eye-white: #ffffff;
  --mascot-ink: #111111;
  display: flex;
  align-items: flex-end;
  justify-content: center;
  gap: 10px;
  height: 112px;
  margin: 0;
  pointer-events: none;
}
.mascot {
  position: relative;
  display: block;
  flex: none;
  border: 1.5px solid var(--border);
}
.mascot--blue {
  width: 52px;
  height: 100px;
  border-radius: 18px 18px 12px 12px;
  background: var(--mascot-blue);
}
.mascot--blue::after {
  content: "";
  position: absolute;
  left: 50%;
  bottom: 10px;
  width: 26px;
  height: 28px;
  transform: translateX(-50%);
  border-radius: 13px;
  background: rgba(255, 255, 255, 0.28);
}
.mascot--orange {
  width: 46px;
  height: 86px;
  border-radius: 18px;
  background: var(--mascot-green);
}
.mascot--orange::after {
  content: "";
  position: absolute;
  left: 50%;
  bottom: 9px;
  width: 22px;
  height: 22px;
  transform: translateX(-50%);
  border-radius: 11px;
  background: rgba(255, 255, 255, 0.28);
}
.mascot-eye {
  position: absolute;
  width: 12px;
  height: 12px;
  border-radius: 50%;
  background: var(--mascot-eye-white);
}
.mascot-eye > i {
  position: absolute;
  left: 3px;
  top: 3px;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--mascot-ink);
  transition: transform 0.12s linear;
}
.mascot-mouth {
  position: absolute;
  left: 50%;
  bottom: 46px;
  width: 8px;
  height: 2px;
  transform: translateX(-50%);
  border-radius: 1px;
  background: var(--mascot-ink);
}
.mascot--orange .mascot-mouth {
  bottom: 40px;
}
[data-mood="typing"] .mascot-eye > i {
  transform: translateY(2.5px);
}
[data-mood="password"] .mascot-eye {
  background: transparent;
}
[data-mood="password"] .mascot-eye > i {
  left: 1px;
  top: 5px;
  width: 10px;
  height: 3px;
  border-radius: 2px;
}
[data-mood="peek"] .mascot-eye:first-child {
  background: transparent;
}
[data-mood="peek"] .mascot-eye:first-child > i {
  left: 1px;
  top: 5px;
  width: 10px;
  height: 3px;
  border-radius: 2px;
}
[data-mood="success"] .mascot-mouth {
  width: 12px;
  height: 6px;
  bottom: 44px;
  background: transparent;
  border: 2px solid transparent;
  border-bottom: 2px solid var(--mascot-ink);
  border-radius: 0 0 12px 12px;
}
[data-mood="error"] .mascot-mouth {
  width: 12px;
  height: 6px;
  bottom: 44px;
  background: transparent;
  border: 2px solid transparent;
  border-top: 2px solid var(--mascot-ink);
  border-radius: 12px 12px 0 0;
}
`;
