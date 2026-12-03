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
import {
  DEFAULT_APPEARANCE,
  applyAppearance,
  readAppearance,
  writeAppearance,
  type AppearanceState,
  type BackgroundEffect,
} from "./appearance";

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

/** 读取当前明暗（以 DOM 的 .dark 类为准，避免读 localStorage 的竞态）。 */
function currentMode(): Mode {
  return document.documentElement.classList.contains("dark") ? "dark" : "light";
}

/**
 * 主题钩子：明暗（light/dark）、色相方案、材质三维，外加主题工坊的外观偏好
 * （主色 / 背景效果 / 圆角）作为第四维本地覆盖。
 * 初始返回 undefined，挂载后据实际状态收敛，避免 SSR 不一致。
 */
export function useTheme() {
  const [mode, setModeState] = useState<Mode | undefined>(undefined);
  const [scheme, setSchemeState] = useState<ColorSchemeKey | undefined>(
    undefined,
  );
  const [material, setMaterialState] = useState<Material | undefined>(undefined);
  const [appearance, setAppearanceState] = useState<AppearanceState | undefined>(
    undefined,
  );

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
    const app = readAppearance();
    document.documentElement.classList.toggle("dark", m === "dark");
    document.documentElement.setAttribute("data-color-scheme", sc);
    applyTokens(getScheme(sc).tokens[m]);
    applyAppearance(app, document.documentElement);
    applyMaterial(mat);
    setModeState(m);
    setSchemeState(sc);
    setMaterialState(mat);
    setAppearanceState(app);
  }, []);

  const setMode = useCallback(
    (m: Mode) => {
      document.documentElement.classList.toggle("dark", m === "dark");
      localStorage.setItem(MODE_KEY, m);
      const sc = readScheme();
      applyTokens(getScheme(sc).tokens[m]);
      applyAppearance(readAppearance(), document.documentElement);
      setModeState(m);
    },
    [],
  );

  const setScheme = useCallback((sc: ColorSchemeKey) => {
    localStorage.setItem(SCHEME_KEY, sc);
    document.documentElement.setAttribute("data-color-scheme", sc);
    const m: Mode = currentMode();
    applyTokens(getScheme(sc).tokens[m]);
    applyAppearance(readAppearance(), document.documentElement);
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

  // —— 主题工坊外观覆盖 ——
  /** 重灌当前方案 token（用于清除可能残留的主色内联覆盖）。 */
  const reapplyTokens = useCallback(() => {
    const sc = readScheme();
    applyTokens(getScheme(sc).tokens[currentMode()]);
  }, []);

  /** 整体替换（导入 / 恢复默认）。 */
  const setAppearance = useCallback(
    (next: AppearanceState) => {
      reapplyTokens();
      writeAppearance(next);
      applyAppearance(next, document.documentElement);
      setAppearanceState(next);
    },
    [reapplyTokens],
  );

  const setAccent = useCallback(
    (accent: string | null) => {
      if (accent === null) reapplyTokens(); // 清除旧主色覆盖，回落方案主色
      const next = { ...readAppearance(), accent };
      writeAppearance(next);
      applyAppearance(next, document.documentElement);
      setAppearanceState(next);
    },
    [reapplyTokens],
  );

  const setBackground = useCallback((background: BackgroundEffect) => {
    const next = { ...readAppearance(), background };
    writeAppearance(next);
    applyAppearance(next, document.documentElement);
    setAppearanceState(next);
  }, []);

  const setRadius = useCallback((radius: number | null) => {
    const next = { ...readAppearance(), radius };
    writeAppearance(next);
    applyAppearance(next, document.documentElement);
    setAppearanceState(next);
  }, []);

  const toggle = useCallback(() => {
    setMode(mode === "dark" ? "light" : "dark");
  }, [mode, setMode]);

  return {
    mode,
    scheme,
    material,
    appearance,
    toggle,
    setMode,
    setScheme,
    setMaterial,
    setAccent,
    setBackground,
    setRadius,
    setAppearance,
    schemes: SCHEMES,
    isDark: mode === "dark",
    isGlass: material === "glass",
  };
}
