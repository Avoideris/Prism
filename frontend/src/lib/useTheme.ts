"use client";

import { useCallback, useEffect, useState } from "react";
import {
  SCHEMES,
  DEFAULT_SCHEME,
  getScheme,
  type ColorSchemeKey,
  type ThemeTokens,
} from "./themes";

type Mode = "light" | "dark";
const MODE_KEY = "theme";
const SCHEME_KEY = "color-scheme";

/** 把一档 token 以 CSS 变量形式写到 :root，命名与 globals.css 对齐。 */
function applyTokens(tokens: ThemeTokens) {
  const root = document.documentElement;
  for (const [k, v] of Object.entries(tokens)) {
    root.style.setProperty(`--${k}`, v);
  }
}

/** 读持久化的明暗（缺省回落到系统偏好）。 */
function readMode(): Mode {
  const stored = localStorage.getItem(MODE_KEY);
  if (stored === "light" || stored === "dark") return stored;
  return window.matchMedia("(prefers-color-scheme: dark)").matches
    ? "dark"
    : "light";
}

function readScheme(): ColorSchemeKey {
  const stored = localStorage.getItem(SCHEME_KEY) as ColorSchemeKey | null;
  if (stored && SCHEMES.some((s) => s.key === stored)) return stored;
  return DEFAULT_SCHEME;
}

/**
 * 主题钩子：明暗（light/dark）与色相方案两维解耦。
 * - 明暗 → 切 html 的 .dark 类（沿用旧机制，globals.css 的顶光/动画仍生效）。
 * - 色相 → 以 CSS 变量注入 :root，运行时换色无需重编译。
 * 初始返回 undefined，挂载后据实际状态收敛，避免 SSR 不一致。
 */
export function useTheme() {
  const [mode, setModeState] = useState<Mode | undefined>(undefined);
  const [scheme, setSchemeState] = useState<ColorSchemeKey | undefined>(
    undefined,
  );

  // 挂载时同步持久化状态并注入 token
  useEffect(() => {
    const m = readMode();
    const sc = readScheme();
    document.documentElement.classList.toggle("dark", m === "dark");
    applyTokens(getScheme(sc).tokens[m]);
    setModeState(m);
    setSchemeState(sc);
  }, []);

  const setMode = useCallback(
    (m: Mode) => {
      document.documentElement.classList.toggle("dark", m === "dark");
      localStorage.setItem(MODE_KEY, m);
      const sc = readScheme();
      applyTokens(getScheme(sc).tokens[m]);
      setModeState(m);
    },
    [],
  );

  const setScheme = useCallback((sc: ColorSchemeKey) => {
    localStorage.setItem(SCHEME_KEY, sc);
    document.documentElement.setAttribute("data-color-scheme", sc);
    const m: Mode = document.documentElement.classList.contains("dark")
      ? "dark"
      : "light";
    applyTokens(getScheme(sc).tokens[m]);
    setSchemeState(sc);
  }, []);

  const toggle = useCallback(() => {
    setMode(mode === "dark" ? "light" : "dark");
  }, [mode, setMode]);

  return {
    mode,
    scheme,
    toggle,
    setMode,
    setScheme,
    schemes: SCHEMES,
    isDark: mode === "dark",
  };
}
