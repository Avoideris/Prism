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
      /* —— 字体层级：编辑式陡落差 —— 主指标/标题 Inter 700，逐档下沉到 caption 500 —— */
      fontSize: {
        display: ["3.25rem", { lineHeight: "1.0", letterSpacing: "-0.03em", fontWeight: "700" }],
        headline: ["2rem", { lineHeight: "1.1", letterSpacing: "-0.025em", fontWeight: "700" }],
        title: ["2rem", { lineHeight: "1.15", letterSpacing: "-0.022em", fontWeight: "700" }],
        h2: ["1.375rem", { lineHeight: "1.25", letterSpacing: "-0.015em", fontWeight: "600" }],
        h3: ["1.0625rem", { lineHeight: "1.35", fontWeight: "600" }],
        body: ["0.9375rem", { lineHeight: "1.6", fontWeight: "400" }],
        small: ["0.8125rem", { lineHeight: "1.5", fontWeight: "400" }],
        caption: ["0.6875rem", { lineHeight: "1.4", letterSpacing: "0.06em", fontWeight: "500" }],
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
      },
      borderRadius: {
        lg: "var(--radius)",
        md: "calc(var(--radius) - 2px)",
        sm: "calc(var(--radius) - 4px)",
      },
      /* —— Minimal 几乎不用阴影：仅留发丝级极淡一档 —— */
      boxShadow: {
        subtle: "0 1px 2px 0 rgb(0 0 0 / 0.02)",
        DEFAULT: "0 1px 3px 0 rgb(0 0 0 / 0.03), 0 1px 2px -1px rgb(0 0 0 / 0.02)",
      },
      fontFamily: {
        sans: ["var(--font-inter)", "ui-sans-serif", "system-ui", "sans-serif"],
      },
    },
  },
  plugins: [],
};
export default config;
