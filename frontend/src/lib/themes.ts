/**
 * 色相方案数据源 —— 运行时主题切换的唯一真相来源。
 *
 * 每套方案含 light / dark 两档 token，均为 HSL 三元组字符串
 * （"H S% L%"），供 useTheme 以 CSS 变量形式注入 :root。
 * 改色只改这里；globals.css 仅保留默认 indigo 作为首屏兜底。
 *
 * 新增一套主题：往 SCHEMES 里加一项 + 在色板选择器即可见。
 */

export type ColorSchemeKey =
  | "daidai"
  | "prism"
  | "art-design"
  | "antd-pro"
  | "indigo"
  | "emerald"
  | "coral"
  | "ink"
  | "corporate"
  | "frost";

/** 面板材质：实色 / macOS 磨砂玻璃。与明暗、色相三维正交。 */
export type Material = "solid" | "glass";

/** 一档明暗的完整语义 token（HSL 字符串，不含 hsl() 壳）。 */
export interface ThemeTokens {
  background: string;
  foreground: string;
  card: string;
  "card-foreground": string;
  popover: string;
  "popover-foreground": string;
  elevated: string;
  "elevated-foreground": string;
  muted: string;
  "muted-foreground": string;
  "faint-foreground": string;
  primary: string;
  "primary-foreground": string;
  vermilion: string;
  "vermilion-foreground": string;
  accent: string;
  "accent-foreground": string;
  destructive: string;
  "destructive-foreground": string;
  success: string;
  warning: string;
  border: string;
  input: string;
  ring: string;
}

export interface ColorScheme {
  key: ColorSchemeKey;
  name: string; // 中文显示名
  swatch: { light: string; dark: string }; // 色块预览 HSL（主色+底色组合）
  tokens: { light: ThemeTokens; dark: ThemeTokens };
  /** 选中此方案时的默认材质；未声明等于 "solid"。用户手动改过材质后不再生效。 */
  defaultMaterial?: Material;
}

const white = "0 0% 100%";
const darkFgL = "222 30% 16%";
const lightFgD = "222 40% 94%";

export const SCHEMES: ColorScheme[] = [
  {
    key: "daidai",
    name: "呆呆",
    swatch: { light: "215.2 100.0% 55.9%", dark: "213.7 100.0% 65.1%" },
    defaultMaterial: "solid",
    tokens: {
      light: {
        "background": "220.0 23.1% 97.5%",
        "foreground": "240.0 3.3% 11.8%",
        "card": "0.0 0.0% 100.0%",
        "card-foreground": "240.0 3.3% 11.8%",
        "popover": "0.0 0.0% 100.0%",
        "popover-foreground": "240.0 3.3% 11.8%",
        "elevated": "0.0 0.0% 100.0%",
        "elevated-foreground": "240.0 3.3% 11.8%",
        "muted": "214.3 25.9% 94.7%",
        "muted-foreground": "240.0 4.8% 28.4%",
        "faint-foreground": "240.0 4.6% 38.2%",
        "primary": "215.1 80.0% 51.0%",
        "primary-foreground": "0.0 0.0% 100.0%",
        "vermilion": "28.7 100.0% 56.1%",
        "vermilion-foreground": "240.0 3.3% 11.8%",
        "accent": "212.7 52.4% 95.9%",
        "accent-foreground": "240.0 3.3% 11.8%",
        "destructive": "357.9 59.3% 53.7%",
        "destructive-foreground": "0.0 0.0% 100.0%",
        "success": "147.1 72.9% 30.4%",
        "warning": "142.1 70.6% 45.3%",
        "border": "214.0 20.0% 84.0%",
        "input": "216.0 12.0% 55.0%",
        "ring": "215.2 100.0% 55.9%",
      },
      dark: {
        "background": "225.0 11.1% 14.1%",
        "foreground": "46.7 31.0% 94.3%",
        "card": "228.0 10.6% 18.4%",
        "card-foreground": "46.7 31.0% 94.3%",
        "popover": "229.1 10.7% 20.2%",
        "popover-foreground": "46.7 31.0% 94.3%",
        "elevated": "229.1 10.7% 20.2%",
        "elevated-foreground": "46.7 31.0% 94.3%",
        "muted": "230.0 10.2% 23.1%",
        "muted-foreground": "46.2 10.7% 76.3%",
        "faint-foreground": "46.2 7.0% 63.7%",
        "primary": "213.7 100.0% 65.1%",
        "primary-foreground": "240.0 5.6% 7.1%",
        "vermilion": "29.2 100.0% 64.5%",
        "vermilion-foreground": "240.0 5.6% 7.1%",
        "accent": "230.0 10.2% 23.1%",
        "accent-foreground": "46.7 31.0% 94.3%",
        "destructive": "358.4 100.0% 71.0%",
        "destructive-foreground": "240.0 5.6% 7.1%",
        "success": "146.7 60.0% 52.9%",
        "warning": "142.1 70.6% 55.0%",
        "border": "225.0 9.0% 32.0%",
        "input": "225.0 9.0% 38.0%",
        "ring": "213.7 100.0% 65.1%",
      },
    },
  },
  {
    key: "art-design",
    name: "Art Design",
    swatch: { light: "221 76% 55%", dark: "217 88% 62%" },
    defaultMaterial: "solid",
    tokens: {
      light: {
        // —— 简洁专业浅色（对齐 Art Design Pro X 观感）：冷灰底 + 纯白面 + 克制蓝 ——
        background: "216 33% 97%",
        foreground: "222 35% 15%",
        card: white,
        "card-foreground": "222 35% 15%",
        popover: white,
        "popover-foreground": "222 35% 15%",
        elevated: white,
        "elevated-foreground": "222 35% 15%",
        muted: "216 25% 95%",
        // UI-12：45% 在玻璃档实测只有 4.13:1（<4.5），压到 40% 后最坏底 4.95:1
        "muted-foreground": "221 12% 40%",
        "faint-foreground": "220 11% 60%",
        primary: "221 76% 55%",
        "primary-foreground": white,
        vermilion: "24 88% 52%",
        "vermilion-foreground": white,
        accent: "213 80% 58%",
        "accent-foreground": white,
        destructive: "0 78% 60%",
        "destructive-foreground": white,
        success: "142 66% 44%",
        warning: "38 90% 52%",
        border: "222 18% 90%",
        input: "222 16% 86%",
        ring: "221 76% 55%",
      },
      dark: {
        background: "222 28% 10%",
        foreground: "210 20% 92%",
        card: "222 24% 13%",
        "card-foreground": "210 20% 92%",
        popover: "222 22% 15%",
        "popover-foreground": "210 20% 92%",
        elevated: "222 22% 15%",
        "elevated-foreground": "210 20% 92%",
        muted: "222 18% 17%",
        "muted-foreground": "215 14% 66%",
        "faint-foreground": "215 12% 52%",
        primary: "217 91% 60%",
        "primary-foreground": "222 28% 8%",
        vermilion: "28 92% 58%",
        "vermilion-foreground": "222 28% 8%",
        accent: "193 85% 56%",
        "accent-foreground": "222 28% 8%",
        destructive: "0 80% 64%",
        "destructive-foreground": white,
        success: "142 68% 52%",
        warning: "38 92% 58%",
        border: "222 14% 22%",
        input: "222 14% 24%",
        ring: "217 91% 60%",
      },
    },
  },
  {
    key: "antd-pro",
    name: "拂晓蓝",
    swatch: { light: "217 100% 54%", dark: "213 94% 60%" },
    tokens: {
      light: {
        background: "0 0% 96%",
        foreground: "0 0% 15%",
        card: white,
        "card-foreground": "0 0% 15%",
        popover: white,
        "popover-foreground": "0 0% 15%",
        elevated: white,
        "elevated-foreground": "0 0% 15%",
        muted: "0 0% 96%",
        // UI-12：AntD 原值 rgba(0,0,0,.45) 自身面上仅 4.35:1、玻璃档 4.24:1，压到 38%（4.92:1）
        "muted-foreground": "0 0% 38%",
        "faint-foreground": "0 0% 65%",
        primary: "217 100% 54%",
        "primary-foreground": white,
        vermilion: "25 95% 53%",
        "vermilion-foreground": white,
        accent: "213 94% 60%",
        "accent-foreground": white,
        destructive: "358 69% 55%",
        "destructive-foreground": white,
        success: "100 78% 36%",
        warning: "36 100% 50%",
        border: "220 13% 91%",
        input: "220 13% 88%",
        ring: "217 100% 54%",
      },
      dark: {
        background: "0 0% 8%",
        foreground: "0 0% 92%",
        card: "0 0% 12%",
        "card-foreground": "0 0% 92%",
        popover: "0 0% 16%",
        "popover-foreground": "0 0% 92%",
        elevated: "0 0% 16%",
        "elevated-foreground": "0 0% 92%",
        muted: "0 0% 16%",
        "muted-foreground": "0 0% 62%",
        "faint-foreground": "0 0% 48%",
        primary: "213 94% 60%",
        "primary-foreground": "0 0% 8%",
        vermilion: "28 92% 58%",
        "vermilion-foreground": "0 0% 8%",
        accent: "213 92% 64%",
        "accent-foreground": "0 0% 8%",
        destructive: "358 68% 60%",
        "destructive-foreground": "0 0% 8%",
        success: "100 68% 48%",
        warning: "36 96% 56%",
        border: "0 0% 20%",
        input: "0 0% 26%",
        ring: "213 94% 60%",
      },
    },
  },
  {
    key: "indigo",
    name: "活力蓝紫",
    swatch: { light: "243 75% 59%", dark: "243 85% 70%" },
    tokens: {
      light: {
        background: "222 47% 96%",
        foreground: "222 30% 16%",
        card: white,
        "card-foreground": darkFgL,
        popover: white,
        "popover-foreground": darkFgL,
        elevated: white,
        "elevated-foreground": darkFgL,
        muted: "222 40% 93%",
        // UI-12：42% 在玻璃档真值仅 4.5010（擦线），压到 40%（4.85:1）
        "muted-foreground": "222 16% 40%",
        "faint-foreground": "222 14% 60%",
        primary: "243 75% 59%",
        "primary-foreground": white,
        vermilion: "32 95% 53%",
        "vermilion-foreground": white,
        accent: "243 75% 67%",
        "accent-foreground": white,
        destructive: "0 84% 60%",
        "destructive-foreground": white,
        success: "142 71% 45%",
        warning: "38 92% 50%",
        border: "222 30% 86%",
        input: "222 30% 88%",
        ring: "243 75% 59%",
      },
      dark: {
        background: "230 38% 12%",
        foreground: "222 40% 94%",
        card: "230 36% 16%",
        "card-foreground": lightFgD,
        popover: "230 34% 18%",
        "popover-foreground": lightFgD,
        elevated: "230 34% 18%",
        "elevated-foreground": lightFgD,
        muted: "230 30% 20%",
        "muted-foreground": "222 22% 68%",
        "faint-foreground": "222 18% 54%",
        primary: "243 85% 70%",
        "primary-foreground": "230 38% 10%",
        vermilion: "36 95% 58%",
        "vermilion-foreground": white,
        accent: "243 85% 74%",
        "accent-foreground": "230 38% 10%",
        destructive: "0 80% 64%",
        "destructive-foreground": white,
        success: "142 68% 52%",
        warning: "38 92% 58%",
        border: "230 24% 27%",
        input: "230 24% 28%",
        ring: "243 85% 70%",
      },
    },
  },
  {
    key: "emerald",
    name: "清新青绿",
    swatch: { light: "160 84% 39%", dark: "160 84% 45%" },
    tokens: {
      light: {
        background: "150 30% 97%",
        foreground: "160 30% 14%",
        card: white,
        "card-foreground": "160 30% 14%",
        popover: white,
        "popover-foreground": "160 30% 14%",
        elevated: white,
        "elevated-foreground": "160 30% 14%",
        muted: "150 24% 93%",
        // UI-12：42% 在自身 muted 面上仅 4.08:1，压到 38%
        "muted-foreground": "160 14% 38%",
        "faint-foreground": "160 12% 60%",
        primary: "160 84% 39%",
        "primary-foreground": white,
        vermilion: "24 95% 53%",
        "vermilion-foreground": white,
        accent: "189 94% 43%",
        "accent-foreground": white,
        destructive: "0 84% 60%",
        "destructive-foreground": white,
        success: "142 71% 45%",
        warning: "38 92% 50%",
        border: "160 18% 86%",
        input: "160 18% 88%",
        ring: "160 84% 39%",
      },
      dark: {
        background: "170 34% 11%",
        foreground: "150 30% 92%",
        card: "170 32% 15%",
        "card-foreground": "150 30% 92%",
        popover: "170 30% 17%",
        "popover-foreground": "150 30% 92%",
        elevated: "170 30% 17%",
        "elevated-foreground": "150 30% 92%",
        muted: "170 28% 19%",
        "muted-foreground": "150 18% 66%",
        "faint-foreground": "150 14% 52%",
        primary: "160 84% 45%",
        "primary-foreground": "170 34% 9%",
        vermilion: "28 95% 58%",
        "vermilion-foreground": white,
        accent: "189 90% 52%",
        "accent-foreground": "170 34% 9%",
        destructive: "0 80% 64%",
        "destructive-foreground": white,
        success: "142 68% 52%",
        warning: "38 92% 58%",
        border: "170 22% 26%",
        input: "170 22% 27%",
        ring: "160 84% 45%",
      },
    },
  },
  {
    key: "coral",
    name: "暖阳珊瑚",
    swatch: { light: "330 81% 60%", dark: "330 81% 68%" },
    tokens: {
      light: {
        background: "280 30% 97%",
        foreground: "300 20% 14%",
        card: white,
        "card-foreground": "300 20% 14%",
        popover: white,
        "popover-foreground": "300 20% 14%",
        elevated: white,
        "elevated-foreground": "300 20% 14%",
        muted: "290 26% 94%",
        "muted-foreground": "290 12% 42%",
        "faint-foreground": "290 10% 60%",
        primary: "330 81% 60%",
        "primary-foreground": white,
        vermilion: "40 95% 53%",
        "vermilion-foreground": "300 30% 12%",
        accent: "189 90% 45%",
        "accent-foreground": white,
        destructive: "0 84% 60%",
        "destructive-foreground": white,
        success: "152 68% 42%",
        warning: "38 92% 50%",
        border: "290 18% 88%",
        input: "290 18% 89%",
        ring: "330 81% 60%",
      },
      dark: {
        background: "290 32% 13%",
        foreground: "300 30% 93%",
        card: "290 30% 17%",
        "card-foreground": "300 30% 93%",
        popover: "290 28% 19%",
        "popover-foreground": "300 30% 93%",
        elevated: "290 28% 19%",
        "elevated-foreground": "300 30% 93%",
        muted: "290 26% 21%",
        "muted-foreground": "300 18% 68%",
        "faint-foreground": "300 14% 54%",
        primary: "330 81% 68%",
        "primary-foreground": "290 32% 12%",
        vermilion: "42 95% 60%",
        "vermilion-foreground": "290 32% 12%",
        accent: "189 86% 56%",
        "accent-foreground": "290 32% 12%",
        destructive: "0 80% 64%",
        "destructive-foreground": white,
        success: "152 64% 52%",
        warning: "38 92% 58%",
        border: "290 22% 28%",
        input: "290 22% 29%",
        ring: "330 81% 68%",
      },
    },
  },
  {
    key: "ink",
    name: "静谧墨色",
    swatch: { light: "220 14% 24%", dark: "220 20% 56%" },
    tokens: {
      light: {
        background: "220 20% 99.5%",
        foreground: "220 14% 10%",
        card: white,
        "card-foreground": "220 14% 10%",
        popover: white,
        "popover-foreground": "220 14% 10%",
        elevated: white,
        "elevated-foreground": "220 14% 10%",
        muted: "220 14% 97%",
        // UI-12：44% 在玻璃档实测 4.24:1，压到 40%（4.85:1）
        "muted-foreground": "220 9% 40%",
        "faint-foreground": "220 9% 62%",
        primary: "220 14% 24%",
        "primary-foreground": white,
        vermilion: "355 72% 52%",
        "vermilion-foreground": white,
        accent: "238 70% 56%",
        "accent-foreground": white,
        destructive: "0 70% 48%",
        "destructive-foreground": white,
        success: "142 60% 38%",
        warning: "38 80% 48%",
        border: "220 13% 90%",
        input: "220 13% 88%",
        ring: "220 14% 24%",
      },
      dark: {
        background: "220 20% 9%",
        foreground: "220 14% 96%",
        card: "220 16% 12.5%",
        "card-foreground": "220 14% 96%",
        popover: "220 16% 14%",
        "popover-foreground": "220 14% 96%",
        elevated: "220 16% 14%",
        "elevated-foreground": "220 14% 96%",
        muted: "220 14% 16%",
        "muted-foreground": "220 10% 64%",
        "faint-foreground": "220 8% 50%",
        // 墨色深色模式使用低饱和蓝灰作为主色，避免主按钮退化为刺眼的纯白。
        // 该亮度与深色前景文字保持足够对比，同时仍保留静谧、克制的墨色气质。
        primary: "220 20% 56%",
        "primary-foreground": "220 20% 8%",
        vermilion: "355 74% 62%",
        "vermilion-foreground": white,
        accent: "238 70% 68%",
        "accent-foreground": "220 20% 8%",
        destructive: "0 66% 56%",
        "destructive-foreground": white,
        success: "142 55% 52%",
        warning: "38 80% 58%",
        border: "220 14% 21.5%",
        input: "220 14% 22%",
        ring: "238 70% 68%",
      },
    },
  },
  {
    key: "corporate",
    name: "企业雪白",
    swatch: { light: "224 56% 30%", dark: "224 70% 62%" },
    tokens: {
      light: {
        // —— 雪白底:99% 亮度带极淡冷调,避免死白;远比 indigo 的 96% 蓝灰底更干净 ——
        background: "220 40% 99%",
        foreground: "222 26% 13%", // 深靛墨字:非纯黑,带克制色温
        card: white,
        "card-foreground": "222 26% 13%",
        popover: white,
        "popover-foreground": "222 26% 13%",
        elevated: white,
        "elevated-foreground": "222 26% 13%",
        muted: "220 20% 96%", // 次级面:低饱和蓝灰浅,作 Stat 区/hover
        "muted-foreground": "222 12% 40%",
        "faint-foreground": "222 10% 58%",
        // —— 主色:沉稳靛蓝(企业蓝 mid-navy),中低饱和,绝非鲜亮 ——
        primary: "224 56% 30%",
        "primary-foreground": white,
        vermilion: "28 80% 50%", // 琥珀降一档可控,保留 4 类主角语义
        "vermilion-foreground": white,
        accent: "218 60% 42%", // 略浅一档的蓝,作链接/tag
        "accent-foreground": white,
        destructive: "0 72% 50%",
        "destructive-foreground": white,
        success: "152 56% 38%",
        warning: "38 80% 48%",
        border: "220 16% 90%", // 弱发丝,企业级低对比分层
        input: "220 16% 90%",
        ring: "224 56% 30%",
      },
      dark: {
        // —— 靛蓝深底:纵深梯度,底深 / card 浮起 / popover 最亮 ——
        background: "224 32% 11%",
        foreground: "220 20% 92%",
        card: "224 28% 14%",
        "card-foreground": "220 20% 92%",
        popover: "224 26% 16%",
        "popover-foreground": "220 20% 92%",
        elevated: "224 26% 16%",
        "elevated-foreground": "220 20% 92%",
        muted: "224 24% 18%",
        "muted-foreground": "220 14% 66%",
        "faint-foreground": "220 12% 52%",
        // —— 主色:深色下提亮靛蓝,沉稳不艳 ——
        primary: "224 70% 62%",
        "primary-foreground": "224 32% 10%",
        vermilion: "32 88% 58%",
        "vermilion-foreground": "224 32% 10%",
        accent: "210 70% 66%",
        "accent-foreground": "224 32% 10%",
        destructive: "0 70% 62%",
        "destructive-foreground": white,
        success: "152 56% 52%",
        warning: "38 84% 58%",
        border: "224 18% 24%",
        input: "224 18% 25%",
        ring: "224 70% 62%",
      },
    },
  },
  {
    key: "frost",
    name: "简白",
    swatch: { light: "212 92% 45%", dark: "205 90% 62%" },
    defaultMaterial: "glass",
    tokens: {
      light: {
        // —— 比 corporate 更轻更中性:去掉企业蓝的方向感,主色提亮为清透天青 ——
        background: "210 30% 99%",
        foreground: "215 25% 15%",
        card: white,
        "card-foreground": "215 25% 15%",
        popover: white,
        "popover-foreground": "215 25% 15%",
        elevated: white,
        "elevated-foreground": "215 25% 15%",
        muted: "210 24% 97%",
        // UI-12：frost 默认材质就是 glass，42% 实测仅 4.62:1，压到 40%（4.98:1）
        "muted-foreground": "215 12% 40%",
        "faint-foreground": "215 10% 60%",
        primary: "212 92% 45%",
        "primary-foreground": white,
        vermilion: "28 85% 52%",
        "vermilion-foreground": white,
        accent: "199 89% 48%",
        "accent-foreground": white,
        destructive: "0 75% 55%",
        "destructive-foreground": white,
        success: "152 60% 40%",
        warning: "38 88% 50%",
        border: "214 20% 92%",
        input: "214 20% 90%",
        ring: "212 92% 45%",
      },
      dark: {
        background: "215 28% 12%",
        foreground: "210 22% 93%",
        card: "215 25% 15%",
        "card-foreground": "210 22% 93%",
        popover: "215 24% 17%",
        "popover-foreground": "210 22% 93%",
        elevated: "215 24% 17%",
        "elevated-foreground": "210 22% 93%",
        muted: "215 22% 19%",
        "muted-foreground": "210 15% 67%",
        "faint-foreground": "210 12% 53%",
        primary: "205 90% 62%",
        "primary-foreground": "215 28% 10%",
        vermilion: "32 88% 60%",
        "vermilion-foreground": "215 28% 10%",
        accent: "193 85% 58%",
        "accent-foreground": "215 28% 10%",
        destructive: "0 72% 62%",
        "destructive-foreground": white,
        success: "152 58% 52%",
        warning: "38 86% 58%",
        border: "215 18% 25%",
        input: "215 18% 26%",
        ring: "205 90% 62%",
      },
    },
  },
  {
    key: "prism",
    name: "Prism",
    swatch: { light: "261.8 61.6% 51.0%", dark: "255.0 100.0% 82.0%" },
    defaultMaterial: "solid",
    tokens: {
      light: {
        "background": "217.5 40.0% 96.1%",
        "foreground": "218.2 41.8% 15.5%",
        "card": "0.0 0.0% 100.0%",
        "card-foreground": "218.2 41.8% 15.5%",
        "popover": "0.0 0.0% 100.0%",
        "popover-foreground": "218.2 41.8% 15.5%",
        "elevated": "0.0 0.0% 100.0%",
        "elevated-foreground": "218.2 41.8% 15.5%",
        "muted": "218.2 33.3% 93.5%",
        "muted-foreground": "215.5 23.9% 36.1%",
        "faint-foreground": "215.5 20.0% 43.1%",
        "primary": "261.8 61.6% 51.0%",
        "primary-foreground": "0.0 0.0% 100.0%",
        "vermilion": "349.7 58.8% 39.0%",
        "vermilion-foreground": "0.0 0.0% 100.0%",
        "accent": "260.0 100.0% 95.3%",
        "accent-foreground": "262.9 62.4% 39.6%",
        "destructive": "349.7 58.8% 39.0%",
        "destructive-foreground": "0.0 0.0% 100.0%",
        "success": "158.2 62.6% 24.1%",
        "warning": "39.6 90.3% 24.3%",
        "border": "214.7 30.2% 87.6%",
        "input": "215.7 15.6% 53.5%",
        "ring": "261.8 61.6% 51.0%",
      },
      dark: {
        "background": "220.9 39.3% 11.0%",
        "foreground": "216.9 48.1% 94.7%",
        "card": "217.8 34.2% 15.5%",
        "card-foreground": "216.9 48.1% 94.7%",
        "popover": "216.4 32.7% 19.8%",
        "popover-foreground": "216.9 48.1% 94.7%",
        "elevated": "216.4 32.7% 19.8%",
        "elevated-foreground": "216.9 48.1% 94.7%",
        "muted": "217.8 39.1% 13.5%",
        "muted-foreground": "214.5 29.7% 78.2%",
        "faint-foreground": "214.7 26.4% 71.8%",
        "primary": "255.0 100.0% 82.0%",
        "primary-foreground": "260.0 52.5% 15.7%",
        "vermilion": "352.4 100.0% 87.6%",
        "vermilion-foreground": "336.4 30.8% 21.0%",
        "accent": "257.3 37.2% 23.7%",
        "accent-foreground": "257.3 100.0% 89.8%",
        "destructive": "352.4 100.0% 87.6%",
        "destructive-foreground": "336.4 30.8% 21.0%",
        "success": "152.6 66.9% 76.3%",
        "warning": "38.0 100.0% 75.9%",
        "border": "214.5 27.4% 28.6%",
        "input": "215.7 15.6% 53.5%",
        "ring": "254.4 100.0% 85.3%",
      },
    },
  },
];

/** 默认配色：Prism（prism）—— 结构化深色侧栏 + 鲜亮蓝 + 实色成型卡片，
 *  强对标 Art Design Pro 模板观感。Prism 声明 defaultMaterial:"solid"（实色密度感）。
 *  老用户(localStorage 已存 color-scheme/material 持久值)不受影响，读取时优先持久值。
 *  深色侧栏不在此配色里实现——侧栏深色是跨所有配色的结构视觉，见 globals.css 的 [data-shell-deep] 规则。 */
export const DEFAULT_SCHEME: ColorSchemeKey = "daidai";

/** 色板未声明 defaultMaterial 时的缺省回落材质。
 *  保持 solid：切到 AntD 风等未声明材质的色板应回到实色平面；
 *  新用户首访的实色材质来自 DEFAULT_SCHEME=prism 的 defaultMaterial。 */
export const DEFAULT_MATERIAL: Material = "solid";

export function getScheme(key: ColorSchemeKey): ColorScheme {
  return SCHEMES.find((s) => s.key === key) ?? SCHEMES[0];
}

/**
 * 解析当前应生效的材质。
 * 优先级：localStorage 持久值 → 色板声明的 defaultMaterial → "solid"。
 * 非法的持久值视同未设置。
 */
export function resolveMaterial(
  stored: string | null,
  schemeKey: ColorSchemeKey,
): Material {
  if (stored === "solid" || stored === "glass") return stored;
  return getScheme(schemeKey).defaultMaterial ?? DEFAULT_MATERIAL;
}
