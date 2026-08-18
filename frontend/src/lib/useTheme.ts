"use client";

import { useCallback, useEffect, useState } from "react";
import {
  SCHEMES,
  DEFAULT_SCHEME,
  getScheme,
  resolveMaterial,
  type ColorSchemeKey,
  type Material,
  type ThemeTokens,
} from "./themes";
import {
  MATERIAL_KEY,
  MATERIAL_TOUCHED_KEY,
  materialOnSchemeChange,
} from "./material";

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

/** 材质只是 html 上的一个属性——材质 token 全在 CSS 里，无需 JS 注入。 */
function applyMaterial(m: Material) {
  document.documentElement.setAttribute("data-material", m);
  localStorage.setItem(MATERIAL_KEY, m);
}

function readMaterial(scheme: ColorSchemeKey): Material {
  return resolveMaterial(localStorage.getItem(MATERIAL_KEY), scheme);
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
  const [material, setMaterialState] = useState<Material | undefined>(undefined);


  // UI-13: mirror prefers-reduced-transparency onto data attr
  // (CSS media query is primary; attr enables tests + any matchMedia-only path)
  useEffect(() => {
    const mq = window.matchMedia("(prefers-reduced-transparency: reduce)");
    const apply = () => {
      if (mq.matches) document.documentElement.setAttribute("data-reduce-transparency", "1");
      else document.documentElement.removeAttribute("data-reduce-transparency");
    };
    apply();
    mq.addEventListener("change", apply);
    return () => mq.removeEventListener("change", apply);
  }, []);

  // 挂载时同步持久化状态并注入 token
  useEffect(() => {
    const m = readMode();
    const sc = readScheme();
    const mat = readMaterial(sc);
    document.documentElement.classList.toggle("dark", m === "dark");
    document.documentElement.setAttribute("data-color-scheme", sc);
    applyTokens(getScheme(sc).tokens[m]);
    applyMaterial(mat);
    setModeState(m);
    setSchemeState(sc);
    setMaterialState(mat);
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

    // 材质联动：用户没手动改过时，跟随目标色板的默认材质
    const next = materialOnSchemeChange({
      touched: localStorage.getItem(MATERIAL_TOUCHED_KEY) === "1",
      current: readMaterial(sc),
      nextScheme: sc,
    });
    applyMaterial(next);
    setMaterialState(next);
  }, []);

  const setMaterial = useCallback((m: Material) => {
    localStorage.setItem(MATERIAL_TOUCHED_KEY, "1");
    applyMaterial(m);
    setMaterialState(m);
  }, []);

  const toggle = useCallback(() => {
    setMode(mode === "dark" ? "light" : "dark");
  }, [mode, setMode]);

  return {
    mode,
    scheme,
    material,
    toggle,
    setMode,
    setScheme,
    setMaterial,
    schemes: SCHEMES,
    isDark: mode === "dark",
    isGlass: material === "glass",
  };
}
