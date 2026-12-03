/**
 * 主题工坊：本地外观偏好（主色 / 背景效果 / 圆角）。
 * 与 useTheme 的 明暗 × 配色方案 × 材质 正交；只写 localStorage，无全站、无后端。
 */

export type BackgroundEffect = "theme" | "plain" | "aurora" | "grid";

export interface AppearanceState {
  /** 主色 hex（如 "#7c3aed"）；null = 跟随当前配色方案。 */
  accent: string | null;
  /** 背景效果。 */
  background: BackgroundEffect;
  /** 圆角基值 0–28px；null = 跟随当前配色方案。 */
  radius: number | null;
}

export const ACCENT_SWATCHES = [
  "#2563eb",
  "#7c3aed",
  "#db2777",
  "#ea580c",
  "#059669",
  "#0891b2",
  "#ca8a04",
  "#dc2626",
];

export const BACKGROUND_EFFECTS: { value: BackgroundEffect; label: string }[] = [
  { value: "theme", label: "跟随主题" },
  { value: "plain", label: "纯色" },
  { value: "aurora", label: "极光" },
  { value: "grid", label: "网格" },
];

export const RADIUS_MIN = 0;
export const RADIUS_MAX = 28;

export const DEFAULT_APPEARANCE: AppearanceState = {
  accent: null,
  background: "theme",
  radius: null,
};

const STORAGE_KEY = "appearance";
const RADIUS_VARS = [
  "radius-xs",
  "radius-sm",
  "radius-md",
  "radius-lg",
  "radius-xl",
  "radius",
] as const;

/** 只接受 6 位 hex（可带 #）；非法返回 null。 */
export function normalizeAccent(input: string): string | null {
  const m = /^#?([0-9a-fA-F]{6})$/.exec(input.trim());
  return m ? `#${m[1].toLowerCase()}` : null;
}

/** 按感知亮度挑对比前景：浅主色配深字，深主色配白字（返回 HSL 三元组字符串）。 */
export function accentForeground(hex: string): string {
  const r = parseInt(hex.slice(1, 3), 16);
  const g = parseInt(hex.slice(3, 5), 16);
  const b = parseInt(hex.slice(5, 7), 16);
  const lum = (r * 299 + g * 587 + b * 114) / 1000;
  return lum > 150 ? "240 3.3% 11.8%" : "0 0% 100%";
}

/** #rrggbb → "H S% L%"（与 ThemeTokens 一致的 HSL 三元组字符串）。 */
export function hexToHsl(hex: string): string {
  const r = parseInt(hex.slice(1, 3), 16) / 255;
  const g = parseInt(hex.slice(3, 5), 16) / 255;
  const b = parseInt(hex.slice(5, 7), 16) / 255;
  const max = Math.max(r, g, b);
  const min = Math.min(r, g, b);
  const l = (max + min) / 2;
  if (max === min) return `0 0% ${pct(l * 100)}%`;
  const d = max - min;
  const s = l > 0.5 ? d / (2 - max - min) : d / (max + min);
  let h: number;
  if (max === r) h = (g - b) / d + (g < b ? 6 : 0);
  else if (max === g) h = (b - r) / d + 2;
  else h = (r - g) / d + 4;
  return `${Math.round(h * 60)} ${pct(s * 100)}% ${pct(l * 100)}%`;
}

function pct(n: number): number {
  return Math.round(n * 10) / 10;
}

export function clampRadius(n: number): number {
  if (!Number.isFinite(n)) return RADIUS_MIN;
  return Math.min(RADIUS_MAX, Math.max(RADIUS_MIN, Math.round(n)));
}

/** 由基圆角推出整套 --radius-*（px 字符串，供内联覆盖）。 */
export function scaleRadii(
  base: number,
): Record<(typeof RADIUS_VARS)[number], string> {
  const b = clampRadius(base);
  return {
    "radius-xs": `${Math.round(b * 0.45)}px`,
    "radius-sm": `${Math.round(b * 0.6)}px`,
    "radius-md": `${b}px`,
    "radius-lg": `${Math.round(b * 1.05)}px`,
    "radius-xl": `${Math.round(b * 1.2)}px`,
    radius: `${b}px`,
  };
}

function isBackgroundEffect(v: unknown): v is BackgroundEffect {
  return v === "theme" || v === "plain" || v === "aurora" || v === "grid";
}

/** 读 localStorage；字段逐个校验，坏值回退默认（绝不抛错）。 */
export function readAppearance(): AppearanceState {
  if (typeof localStorage === "undefined") return { ...DEFAULT_APPEARANCE };
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return { ...DEFAULT_APPEARANCE };
    const parsed = JSON.parse(raw) as Partial<AppearanceState>;
    const accent =
      typeof parsed.accent === "string" ? normalizeAccent(parsed.accent) : null;
    return {
      accent,
      background: isBackgroundEffect(parsed.background)
        ? parsed.background
        : "theme",
      radius:
        typeof parsed.radius === "number" && Number.isFinite(parsed.radius)
          ? clampRadius(parsed.radius)
          : null,
    };
  } catch {
    return { ...DEFAULT_APPEARANCE };
  }
}

export function writeAppearance(state: AppearanceState): void {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
  } catch {
    /* 隐私模式等写入失败时静默：外观仅本次会话生效 */
  }
}

/**
 * 把外观偏好写到 DOM。须在 applyTokens 之后调用，才能正确覆盖主色。
 * 主色：有值覆盖 --primary / --ring / --primary-foreground；null 不碰（沿用方案值）。
 */
export function applyAppearance(state: AppearanceState, root: HTMLElement): void {
  if (state.accent) {
    const hsl = hexToHsl(state.accent);
    root.style.setProperty("--primary", hsl);
    root.style.setProperty("--ring", hsl);
    root.style.setProperty(
      "--primary-foreground",
      accentForeground(state.accent),
    );
  }
  if (state.radius != null) {
    const radii = scaleRadii(state.radius);
    for (const k of RADIUS_VARS) root.style.setProperty(`--${k}`, radii[k]);
  } else {
    for (const k of RADIUS_VARS) root.style.removeProperty(`--${k}`);
  }
  if (state.background === "theme") root.removeAttribute("data-bg-effect");
  else root.setAttribute("data-bg-effect", state.background);
}

export function serializeAppearance(state: AppearanceState): string {
  return JSON.stringify({ version: 1, ...state }, null, 2);
}

/** 导入并严格校验；字段非法整体拒绝（返回 null）。 */
export function deserializeAppearance(json: string): AppearanceState | null {
  try {
    const parsed = JSON.parse(json) as Record<string, unknown>;
    if (parsed.version !== 1) return null;
    if (!isBackgroundEffect(parsed.background)) return null;
    const accent =
      parsed.accent == null ? null : normalizeAccent(String(parsed.accent));
    if (parsed.accent != null && accent === null) return null;
    let radius: number | null = null;
    if (parsed.radius != null) {
      if (typeof parsed.radius !== "number" || !Number.isFinite(parsed.radius)) {
        return null;
      }
      radius = clampRadius(parsed.radius);
    }
    return { accent, background: parsed.background, radius };
  } catch {
    return null;
  }
}
