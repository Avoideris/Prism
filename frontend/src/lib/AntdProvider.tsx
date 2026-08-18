"use client";

import React, { useMemo } from "react";
import { ConfigProvider, App, theme as antTheme } from "antd";
import zhCN from "antd/locale/zh_CN";
import { useTheme } from "@/lib/useTheme";
import { getScheme, type ThemeTokens } from "@/lib/themes";

function parseHSL(hsl: string): [number, number, number] {
  const parts = hsl.split(" ");
  return [parseFloat(parts[0]) || 0, parseFloat(parts[1]) || 0, parseFloat(parts[2]) || 0];
}

function toHslStr(h: number, s: number, l: number): string {
  return `hsl(${h}, ${s}%, ${l}%)`;
}

function tokensToAntdTheme(tokens: ThemeTokens, isDark: boolean) {
  const [ph, ps, pl] = parseHSL(tokens.primary);
  const [bh, bs, bl] = parseHSL(tokens.background);
  const [fh, fs, fl] = parseHSL(tokens.foreground);
  const [ch, cs, cl] = parseHSL(tokens.card);
  const [eh, es, el] = parseHSL(isDark ? tokens.elevated : tokens.card);
  const [brh, brs, brl] = parseHSL(tokens.border);
  const [dh, ds, dl] = parseHSL(tokens.destructive);
  const [sh, ss, sl] = parseHSL(tokens.success);
  const [wh, ws, wl] = parseHSL(tokens.warning);

  return {
    token: {
      colorPrimary: toHslStr(ph, ps, pl),
      colorInfo: toHslStr(ph, ps, pl),
      colorSuccess: toHslStr(sh, ss, sl),
      colorWarning: toHslStr(wh, ws, wl),
      colorError: toHslStr(dh, ds, dl),
      colorTextBase: toHslStr(fh, fs, fl),
      colorBgBase: toHslStr(bh, bs, bl),
      colorBgContainer: toHslStr(ch, cs, cl),
      colorBgElevated: toHslStr(eh, es, el),
      colorBorder: toHslStr(brh, brs, brl),
      borderRadius: 6,
      borderRadiusLG: 8,
      borderRadiusSM: 4,
      fontSize: 14,
      fontFamily: `-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, "Noto Sans", sans-serif`,
      lineHeight: 1.5715,
      wireframe: false,
    },
    components: {
      Layout: {
        siderBg: isDark ? toHslStr(bh, bs, Math.min(bl + 4, 20)) : toHslStr(bh, bs, bl),
        headerBg: toHslStr(ch, cs, cl),
        bodyBg: toHslStr(bh, bs, bl),
        triggerBg: isDark ? toHslStr(bh, bs, Math.min(bl + 6, 24)) : "rgba(0,0,0,0.02)",
      },
      Menu: {
        itemBorderRadius: 20,
        subMenuItemBg: "transparent",
      },
      Table: {
        headerBg: isDark ? toHslStr(bh, bs, Math.min(bl + 3, 18)) : toHslStr(bh, bs, Math.max(bl - 3, 93)),
      },
      Card: {
        borderRadiusLG: 16,
      },
    },
  };
}

export function AntdProvider({ children }: { children: React.ReactNode }) {
  const { mode, scheme } = useTheme();
  const isDark = mode === "dark";

  const antdThemeConfig = useMemo(() => {
    if (!mode || !scheme) return { algorithm: antTheme.defaultAlgorithm };
    const schemeObj = getScheme(scheme);
    const tokens = schemeObj.tokens[mode];
    return {
      ...tokensToAntdTheme(tokens, isDark),
      algorithm: isDark ? antTheme.darkAlgorithm : antTheme.defaultAlgorithm,
    };
  }, [mode, scheme, isDark]);

  if (!mode || !scheme) {
    return <div style={{ minHeight: "100vh" }} />;
  }

  return (
    <ConfigProvider theme={antdThemeConfig} locale={zhCN}>
      <App>{children}</App>
    </ConfigProvider>
  );
}
