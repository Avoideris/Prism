import type { Config } from "tailwindcss";

const config: Config = {
  darkMode: "class",
  content: [
    "./src/pages/**/*.{js,ts,jsx,tsx,mdx}",
    "./src/components/**/*.{js,ts,jsx,tsx,mdx}",
    "./src/app/**/*.{js,ts,jsx,tsx,mdx}",
  ],
  theme: {
    extend: {
      colors: {
        border: "hsl(var(--border))",
        input: "hsl(var(--input))",
        ring: "hsl(var(--ring))",
        background: "hsl(var(--background))",
        foreground: "hsl(var(--foreground))",
        primary: {
          DEFAULT: "hsl(var(--primary))",
          foreground: "hsl(var(--primary-foreground))",
        },
        secondary: {
          DEFAULT: "hsl(var(--muted))",
          foreground: "hsl(var(--foreground))",
        },
        destructive: {
          DEFAULT: "hsl(var(--destructive))",
          foreground: "hsl(var(--destructive-foreground))",
        },
        muted: {
          DEFAULT: "hsl(var(--muted))",
          foreground: "hsl(var(--muted-foreground))",
        },
        faint: {
          DEFAULT: "hsl(var(--muted))",
          foreground: "hsl(var(--faint-foreground))",
        },
        accent: {
          DEFAULT: "hsl(var(--accent))",
          foreground: "hsl(var(--accent-foreground))",
        },
        vermilion: {
          DEFAULT: "hsl(var(--vermilion))",
          foreground: "hsl(var(--vermilion-foreground))",
        },
        success: {
          DEFAULT: "hsl(var(--success))",
          foreground: "0 0% 100%",
        },
        warning: {
          DEFAULT: "hsl(var(--warning))",
          foreground: "0 0% 100%",
        },
        popover: {
          DEFAULT: "hsl(var(--popover))",
          foreground: "hsl(var(--popover-foreground))",
        },
        card: {
          DEFAULT: "hsl(var(--card))",
          foreground: "hsl(var(--card-foreground))",
        },
      },
      /* —— 字体层级：Ant Design 标准 —— 14px 正文为基准，标题逐级克制抬升 —— */
      fontSize: {
        display: ["2rem", { lineHeight: "1.2", letterSpacing: "-0.01em", fontWeight: "600" }],
        headline: ["1.5rem", { lineHeight: "1.3", letterSpacing: "-0.01em", fontWeight: "600" }],
        title: ["1.25rem", { lineHeight: "1.4", fontWeight: "600" }],
        h2: ["1.125rem", { lineHeight: "1.45", fontWeight: "600" }],
        h3: ["1rem", { lineHeight: "1.5", fontWeight: "600" }],
        body: ["0.875rem", { lineHeight: "1.5715", fontWeight: "400" }],
        small: ["0.8125rem", { lineHeight: "1.5", fontWeight: "400" }],
        caption: ["0.75rem", { lineHeight: "1.5", fontWeight: "400" }],
      },
      /* —— 间距：供呼吸留白；26/32 给旗舰段落更大气口 —— */
      spacing: {
        4.5: "1.125rem",
        5.5: "1.375rem",
        13: "3.25rem",
        15: "3.75rem",
        18: "4.5rem",
        22: "5.5rem",
        26: "6.5rem",
        32: "8rem",
      },
      /* —— 编辑式 measure：内容列收窄，xl 留出两侧呼吸余白 —— */
      maxWidth: {
        editorial: "68rem",
        /* AntD Pro 内容列更宽：密集后台铺满，xl 仍留边距 */
        pro: "88rem",
      },
      /* —— 圆角：面与控件解耦，各档直接映射 token（见 globals.css）——
         AntD 小圆角：控件 6px / 卡片 8px / 浮层 10px，改 token 即全站生效。 */
      borderRadius: {
        DEFAULT: "var(--radius-xs)",
        sm: "var(--radius-sm)",
        md: "var(--radius-md)",
        lg: "var(--radius-lg)",
        xl: "var(--radius-xl)",
      },
      /* —— 海拔阶梯：3D 纵深靠光影。e1 贴地 / e2 卡片 / e3 抬起 / e4 浮层 ——
         subtle 与 DEFAULT 保留为旧名别名，避免历史用法失去阴影。 */
      boxShadow: {
        subtle: "var(--e1)",
        DEFAULT: "var(--e2)",
        e1: "var(--e1)",
        e2: "var(--e2)",
        e3: "var(--e3)",
        e4: "var(--e4)",
        lift: "var(--lift-top)",
      },
      fontFamily: {
        sans: ["var(--font-inter)", "ui-sans-serif", "system-ui", "sans-serif"],
      },
    },
  },
  plugins: [],
};
export default config;
