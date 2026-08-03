# macOS 磨砂玻璃简白风主题 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 给主题系统增加「材质」第三维度（实色/磨砂玻璃）与一套「简白」配色，任意配色均可开启玻璃。

**Architecture:** 材质走 `<html data-material>` 属性，与既有的明暗（`.dark` 类）、色相（`:root` CSS 变量）三维正交。玻璃通过属性选择器 `[data-material="glass"] [data-surface="…"]` 覆盖 Tailwind 工具类的背景与边框，组件只加一个 `data-surface` 标记，`className` 不变。材质 token（透明度/模糊/亮边）全部在 CSS 里，不进 JS。

**Tech Stack:** Next.js 14.2 (App Router) · React 18.3 · TypeScript 5.4 · Tailwind 3.4 · Vitest（本计划新增）· playwright-core（已有，截图验证）

**Spec:** `docs/superpowers/specs/2026-08-03-macos-frosted-glass-theme-design.md`

## Global Constraints

- 工作目录一律为 `frontend/`。所有 `npm` 命令在该目录下执行。
- 项目**不是 git 仓库**（`F:\new_ai` 下无 `.git`）。**跳过所有 commit 步骤**；每个任务以「类型检查 + 构建/测试通过」作为完成标志。
- `DEFAULT_SCHEME` 保持 `"corporate"` 不变。本次是纯增量，新用户默认观感不得改变。
- 材质默认值为 `"solid"`。只有 `frost` 方案声明 `defaultMaterial: "glass"`。
- 组件的 `className` 不得为了玻璃而改动（唯一例外：Topbar 的 `<header>` 需去掉既有 `bg-card/80 backdrop-blur-sm`）。
- CSS 一律用 `background-color`，不用 `background` 简写（后者会清掉 background-image）。
- `backdrop-filter` 必须同时写 `-webkit-backdrop-filter`，且 `-webkit-` 前缀版在前。
- 浅色玻璃配方：`bg .52 / bg-strong .78 / blur 40px / saturate 200%`。
- 深色玻璃配方：`bg rgba(18,24,38,.58) / bg-strong rgba(18,24,38,.80) / blur 40px / saturate 160%`。
- 背景光晕静止，不加动画。
- 排除玻璃的元素（不得加 `data-surface`）：表格 `<tr>`/`<td>`、`Input`、`Textarea`、`Select`、`SearchInput`、`CodeEditor`、`StatusBadge`、`MethodBadge`、Modal 遮罩、drawer 遮罩。

---

### Task 1: 搭测试环境 + themes.ts 加 Material 类型与 frost 方案

项目当前没有测试框架（`package.json` 里只有 `playwright-core`，供 ad-hoc 截图脚本用）。材质的解析优先级与联动规则是真正有分支的逻辑，值得测；CSS 观感靠后续任务的截图验证。本任务把 Vitest 装好并写第一个测试。

**Files:**
- Modify: `frontend/package.json`（加 devDeps 与 test 脚本）
- Create: `frontend/vitest.config.ts`
- Modify: `frontend/src/lib/themes.ts`（加 `Material` 类型、`defaultMaterial` 字段、`frost` 方案、`resolveMaterial` 函数）
- Test: `frontend/src/lib/themes.test.ts`

**Interfaces:**
- Consumes: 无（首个任务）
- Produces:
  - `export type Material = "solid" | "glass"`
  - `ColorSchemeKey` 增加 `"frost"` 成员
  - `ColorScheme` 增加可选字段 `defaultMaterial?: Material`
  - `export function resolveMaterial(stored: string | null, schemeKey: ColorSchemeKey): Material`
  - `SCHEMES` 数组新增第 6 项，`key: "frost"`，`name: "简白"`，`defaultMaterial: "glass"`

- [ ] **Step 1: 安装 Vitest**

在 `frontend/` 下运行：

```bash
npm install -D vitest@^1.6.0
```

- [ ] **Step 2: 创建 vitest 配置**

创建 `frontend/vitest.config.ts`：

```ts
import { defineConfig } from "vitest/config";
import { resolve } from "path";

export default defineConfig({
  test: {
    environment: "node",
    include: ["src/**/*.test.ts"],
  },
  resolve: {
    alias: { "@": resolve(__dirname, "./src") },
  },
});
```

- [ ] **Step 3: 加 test 脚本**

在 `frontend/package.json` 的 `scripts` 里加一行（放在 `type-check` 之后）：

```json
"test": "vitest run"
```

- [ ] **Step 4: 写失败的测试**

创建 `frontend/src/lib/themes.test.ts`：

```ts
import { describe, it, expect } from "vitest";
import { SCHEMES, getScheme, resolveMaterial } from "./themes";

describe("frost 方案", () => {
  it("存在且默认材质为 glass", () => {
    const frost = SCHEMES.find((s) => s.key === "frost");
    expect(frost).toBeDefined();
    expect(frost!.name).toBe("简白");
    expect(frost!.defaultMaterial).toBe("glass");
  });

  it("明暗两档的 token 键集合与其他方案一致", () => {
    const frost = getScheme("frost");
    const indigoKeys = Object.keys(getScheme("indigo").tokens.light).sort();
    expect(Object.keys(frost.tokens.light).sort()).toEqual(indigoKeys);
    expect(Object.keys(frost.tokens.dark).sort()).toEqual(indigoKeys);
  });

  it("每个 token 都是合法的 HSL 三元组字符串", () => {
    const re = /^\d+(\.\d+)?\s+\d+(\.\d+)?%\s+\d+(\.\d+)?%$/;
    const frost = getScheme("frost");
    for (const mode of ["light", "dark"] as const) {
      const tokens = frost.tokens[mode];
      for (const [k, v] of Object.entries(tokens)) {
        expect(re.test(v), `${mode}.${k} = "${v}"`).toBe(true);
      }
    }
  });
});

describe("其他方案不受影响", () => {
  it("既有 5 套方案都不声明 defaultMaterial", () => {
    for (const key of ["indigo", "emerald", "coral", "ink", "corporate"] as const) {
      expect(getScheme(key).defaultMaterial).toBeUndefined();
    }
  });
});

describe("resolveMaterial", () => {
  it("localStorage 有值时优先用它", () => {
    expect(resolveMaterial("glass", "corporate")).toBe("glass");
    expect(resolveMaterial("solid", "frost")).toBe("solid");
  });

  it("localStorage 为空时回落到色板的 defaultMaterial", () => {
    expect(resolveMaterial(null, "frost")).toBe("glass");
    expect(resolveMaterial(null, "corporate")).toBe("solid");
  });

  it("localStorage 是非法值时视同为空", () => {
    expect(resolveMaterial("bogus", "frost")).toBe("glass");
    expect(resolveMaterial("", "corporate")).toBe("solid");
  });
});
```

- [ ] **Step 5: 运行测试确认失败**

```bash
npm test
```

预期：FAIL —— `resolveMaterial` 未导出，且 `getScheme("frost")` 因 `"frost"` 不在 `ColorSchemeKey` 里而类型报错。

- [ ] **Step 6: 改 themes.ts —— 类型扩展**

在 `frontend/src/lib/themes.ts` 顶部，把 `ColorSchemeKey` 改为：

```ts
export type ColorSchemeKey =
  | "indigo"
  | "emerald"
  | "coral"
  | "ink"
  | "corporate"
  | "frost";

/** 面板材质：实色 / macOS 磨砂玻璃。与明暗、色相三维正交。 */
export type Material = "solid" | "glass";
```

在 `ColorScheme` 接口里加一个字段（放在 `tokens` 之后）：

```ts
export interface ColorScheme {
  key: ColorSchemeKey;
  name: string;
  swatch: { light: string; dark: string };
  tokens: { light: ThemeTokens; dark: ThemeTokens };
  /** 选中此方案时的默认材质；未声明等于 "solid"。用户手动改过材质后不再生效。 */
  defaultMaterial?: Material;
}
```

- [ ] **Step 7: 改 themes.ts —— 追加 frost 方案**

在 `SCHEMES` 数组末尾（`corporate` 那一项之后、数组的 `];` 之前）插入：

```ts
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
        "muted-foreground": "215 12% 42%",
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
```

注意：`white` 是文件顶部已有的常量（`const white = "0 0% 100%"`），直接复用。

- [ ] **Step 8: 改 themes.ts —— 加 resolveMaterial**

在文件末尾（`getScheme` 函数之后）追加：

```ts
export const DEFAULT_MATERIAL: Material = "solid";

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
```

- [ ] **Step 9: 运行测试确认通过**

```bash
npm test
```

预期：PASS，7 个测试全绿。

- [ ] **Step 10: 类型检查**

```bash
npm run type-check
```

预期：无错误。若 `Topbar.tsx` 报 `ColorSchemeKey` 相关错误，说明有地方硬编码了方案列表——记下位置，在 Task 5 处理。

### Task 2: useTheme 加材质维度与联动规则

**Files:**
- Modify: `frontend/src/lib/useTheme.ts`
- Create: `frontend/src/lib/material.ts`（联动规则的纯函数，便于测试）
- Test: `frontend/src/lib/material.test.ts`

把「切色板时该不该跟着切材质」这条规则抽成纯函数放 `material.ts`，因为它是本次唯一有分支的业务逻辑，而 `useTheme` 是 React hook（测它要装 jsdom + testing-library，不值得）。

**Interfaces:**
- Consumes: `Material`、`ColorSchemeKey`、`resolveMaterial`、`getScheme`（Task 1）
- Produces:
  - `frontend/src/lib/material.ts`：
    - `export const MATERIAL_KEY = "material"`
    - `export const MATERIAL_TOUCHED_KEY = "material-touched"`
    - `export function materialOnSchemeChange(opts: { touched: boolean; current: Material; nextScheme: ColorSchemeKey }): Material`
  - `useTheme()` 返回值增加 `material: Material | undefined` 与 `setMaterial: (m: Material) => void`

- [ ] **Step 1: 写失败的测试**

创建 `frontend/src/lib/material.test.ts`：

```ts
import { describe, it, expect } from "vitest";
import { materialOnSchemeChange } from "./material";

describe("materialOnSchemeChange", () => {
  it("用户未手动改过材质时，跟随目标色板的 defaultMaterial", () => {
    expect(
      materialOnSchemeChange({ touched: false, current: "solid", nextScheme: "frost" }),
    ).toBe("glass");
    expect(
      materialOnSchemeChange({ touched: false, current: "glass", nextScheme: "corporate" }),
    ).toBe("solid");
  });

  it("用户手动改过材质时，保持当前材质不被覆盖", () => {
    expect(
      materialOnSchemeChange({ touched: true, current: "solid", nextScheme: "frost" }),
    ).toBe("solid");
    expect(
      materialOnSchemeChange({ touched: true, current: "glass", nextScheme: "corporate" }),
    ).toBe("glass");
  });

  it("未声明 defaultMaterial 的色板一律回落 solid", () => {
    for (const key of ["indigo", "emerald", "coral", "ink"] as const) {
      expect(
        materialOnSchemeChange({ touched: false, current: "glass", nextScheme: key }),
      ).toBe("solid");
    }
  });
});
```

- [ ] **Step 2: 运行测试确认失败**

```bash
npm test
```

预期：FAIL —— 找不到模块 `./material`。

- [ ] **Step 3: 创建 material.ts**

创建 `frontend/src/lib/material.ts`：

```ts
import { getScheme, DEFAULT_MATERIAL, type ColorSchemeKey, type Material } from "./themes";

export const MATERIAL_KEY = "material";
/** 用户是否手动开关过材质。置位后，切色板不再覆盖其材质选择。 */
export const MATERIAL_TOUCHED_KEY = "material-touched";

/**
 * 切换色板时应生效的材质。
 * 用户手动改过材质 → 保持不动；否则跟随目标色板声明的 defaultMaterial。
 */
export function materialOnSchemeChange({
  touched,
  current,
  nextScheme,
}: {
  touched: boolean;
  current: Material;
  nextScheme: ColorSchemeKey;
}): Material {
  if (touched) return current;
  return getScheme(nextScheme).defaultMaterial ?? DEFAULT_MATERIAL;
}
```

- [ ] **Step 4: 运行测试确认通过**

```bash
npm test
```

预期：PASS，Task 1 的 7 个 + 本任务的 3 个共 10 个测试全绿。

- [ ] **Step 5: 改 useTheme.ts —— 导入与常量**

把 `frontend/src/lib/useTheme.ts` 顶部的 import 改为：

```ts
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
```

- [ ] **Step 6: 改 useTheme.ts —— 加 applyMaterial 与 readMaterial**

在现有的 `readScheme()` 函数之后插入：

```ts
/** 材质只是 html 上的一个属性——材质 token 全在 CSS 里，无需 JS 注入。 */
function applyMaterial(m: Material) {
  document.documentElement.setAttribute("data-material", m);
  localStorage.setItem(MATERIAL_KEY, m);
}

function readMaterial(scheme: ColorSchemeKey): Material {
  return resolveMaterial(localStorage.getItem(MATERIAL_KEY), scheme);
}
```

- [ ] **Step 7: 改 useTheme.ts —— state 与挂载同步**

在 `const [scheme, setSchemeState] = useState<ColorSchemeKey | undefined>(undefined);` 之后加一行 state：

```ts
  const [material, setMaterialState] = useState<Material | undefined>(undefined);
```

把挂载的 `useEffect` 整体替换为：

```ts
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
```

- [ ] **Step 8: 改 useTheme.ts —— setScheme 加联动**

把现有的 `setScheme` 整体替换为：

```ts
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
```

- [ ] **Step 9: 改 useTheme.ts —— 加 setMaterial 并扩展返回值**

在 `toggle` 之前插入：

```ts
  const setMaterial = useCallback((m: Material) => {
    localStorage.setItem(MATERIAL_TOUCHED_KEY, "1");
    applyMaterial(m);
    setMaterialState(m);
  }, []);
```

把 return 块替换为：

```ts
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
```

- [ ] **Step 10: 类型检查 + 测试**

```bash
npm run type-check && npm test
```

预期：均无错误。

### Task 3: 内联脚本追加材质解析（消除首屏闪烁）

`layout.tsx:27-40` 已有内联主题脚本，且已把 `SCHEMES` 序列化进页面。本任务只在其末尾追加材质解析——脚本已持有含 `defaultMaterial` 的完整方案表，能正确处理「首访选了简白但还没写过 material 键」的情形。

**Files:**
- Modify: `frontend/src/app/layout.tsx:27-40`

**Interfaces:**
- Consumes: `SCHEMES`（已含 `defaultMaterial` 字段，Task 1）
- Produces: hydration 前 `<html>` 上已有 `data-material` 属性

- [ ] **Step 1: 在内联脚本末尾追加材质解析**

`themeScript` 模板字符串里，把最后两行——

```js
  if(s){var t=s.tokens[mode];for(var k in t){document.documentElement.style.setProperty('--'+k,t[k]);}}
}catch(e){}})();`;
```

——替换为：

```js
  if(s){var t=s.tokens[mode];for(var k in t){document.documentElement.style.setProperty('--'+k,t[k]);}}
  var mat=localStorage.getItem('material');
  if(mat!=='solid'&&mat!=='glass'){mat=(s&&s.defaultMaterial)||'solid';}
  document.documentElement.setAttribute('data-material',mat);
}catch(e){}})();`;
```

解析优先级与 `resolveMaterial` 一致：持久值 → 色板的 `defaultMaterial` → `solid`。

- [ ] **Step 2: 构建验证**

```bash
npm run build
```

预期：构建成功。

- [ ] **Step 3: 人工验证属性已注入**

启动 dev server：

```bash
npm run dev
```

浏览器打开 `http://localhost:3066/dashboard`，DevTools 检查 `<html>` 标签，应能看到 `data-material="solid"`（默认 corporate）。

在 Console 执行以下语句后刷新：

```js
localStorage.setItem('color-scheme','frost'); localStorage.removeItem('material');
```

刷新后 `<html>` 应为 `data-material="glass"`（frost 的 defaultMaterial 生效）。此时还没有玻璃 CSS，观感不变——只验证属性正确。

验证完清理：

```js
localStorage.removeItem('color-scheme'); localStorage.removeItem('material');
```

### Task 4: 给 7 处面加 data-surface 标记

纯标记任务，不加任何 CSS，因此**改完观感应完全不变**——这是它可以独立验收的原因。

**Files:**
- Modify: `frontend/src/components/layout/Sidebar.tsx:40`
- Modify: `frontend/src/components/layout/Topbar.tsx:66`（含去掉既有 backdrop-blur）、`:114`、`:179`
- Modify: `frontend/src/components/ui/index.tsx:178`(Card)、`:355`(Table)、`:429`(Modal 面板)
- Modify: `frontend/src/components/ui/ContextMenu.tsx:114`

**Interfaces:**
- Consumes: 无
- Produces: DOM 上出现 `data-surface` 属性，取值 `"shell"` | `"panel"` | `"data"` | `"overlay"`

- [ ] **Step 1: Sidebar —— shell**

`Sidebar.tsx` 第 40 行，把：

```tsx
    <aside className="flex h-full w-64 flex-col border-r border-border bg-card">
```

改为：

```tsx
    <aside data-surface="shell" className="flex h-full w-64 flex-col border-r border-border bg-card">
```

- [ ] **Step 2: Topbar header —— shell，并去掉既有的 backdrop-blur**

`Topbar.tsx` 第 66 行，把：

```tsx
    <header className="relative z-50 flex h-16 shrink-0 items-center gap-3 border-b border-border bg-card/80 px-4 backdrop-blur-sm sm:gap-4 sm:px-6">
```

改为：

```tsx
    <header
      data-surface="shell"
      className="relative z-50 flex h-16 shrink-0 items-center gap-3 border-b border-border bg-card px-4 sm:gap-4 sm:px-6"
    >
```

`bg-card/80 backdrop-blur-sm` → `bg-card`：模糊统一交给材质层，否则 glass 态下会叠成双层模糊。solid 态下这是从半透明变实色的**有意改动**（原本的 80% 半透明没有实际意义，因为它背后只有实色背景）。

- [ ] **Step 3: Topbar 色板下拉 —— overlay**

`Topbar.tsx` 第 114 行，把：

```tsx
          <div className="absolute right-0 top-full z-50 mt-2 w-56 overflow-hidden rounded-lg border border-border bg-popover py-1.5 shadow">
```

改为：

```tsx
          <div
            data-surface="overlay"
            className="absolute right-0 top-full z-50 mt-2 w-56 overflow-hidden rounded-lg border border-border bg-popover py-1.5 shadow"
          >
```

- [ ] **Step 4: Topbar 用户菜单 —— overlay**

`Topbar.tsx` 第 179 行，把：

```tsx
          <div className="absolute right-0 top-full z-50 mt-2 w-52 overflow-hidden rounded-lg border border-border bg-popover py-1 shadow">
```

改为：

```tsx
          <div
            data-surface="overlay"
            className="absolute right-0 top-full z-50 mt-2 w-52 overflow-hidden rounded-lg border border-border bg-popover py-1 shadow"
          >
```

- [ ] **Step 5: Card —— panel**

`ui/index.tsx` 的 `Card` 组件（约 178 行），把：

```tsx
    <div
      className={cn(
        "rounded-lg border border-border bg-card text-card-foreground",
        className
      )}
      {...props}
    >
```

改为：

```tsx
    <div
      data-surface="panel"
      className={cn(
        "rounded-lg border border-border bg-card text-card-foreground",
        className
      )}
      {...props}
    >
```

注意 `data-surface` 放在 `{...props}` **之前**，这样调用方若显式传了 `data-surface` 可以覆盖它。

- [ ] **Step 6: Table 外框 —— data**

`ui/index.tsx` 的 `Table` 组件（约 355 行），把：

```tsx
    <div className="overflow-x-auto rounded-lg border border-border bg-card">
```

改为：

```tsx
    <div data-surface="data" className="overflow-x-auto rounded-lg border border-border bg-card">
```

只改这个最外层 `<div>`。`<tr>` / `<td>` 一律不加标记。

- [ ] **Step 7: Modal 面板 —— overlay**

`ui/index.tsx` 的 `Modal`（约 429 行），把：

```tsx
      <div
        className={cn(
          "relative z-10 w-full rounded-t-lg border border-border bg-popover p-0 text-popover-foreground shadow sm:rounded-lg",
          width
        )}
      >
```

改为：

```tsx
      <div
        data-surface="overlay"
        className={cn(
          "relative z-10 w-full rounded-t-lg border border-border bg-popover p-0 text-popover-foreground shadow sm:rounded-lg",
          width
        )}
      >
```

上方那个 `bg-foreground/30 backdrop-blur-sm` 遮罩 `<div>` **不加标记**——它是遮罩，不是玻璃面。

- [ ] **Step 8: ContextMenu —— overlay**

`ContextMenu.tsx` 第 114 行，把：

```tsx
      className="fixed z-50 min-w-[168px] rounded-md border border-border bg-popover py-1 text-popover-foreground shadow outline-none"
```

改为（在同一元素上加属性，具体写法依该元素现有的 JSX 结构，把 `data-surface="overlay"` 加在 `className` 之前）：

```tsx
      data-surface="overlay"
      className="fixed z-50 min-w-[168px] rounded-md border border-border bg-popover py-1 text-popover-foreground shadow outline-none"
```

- [ ] **Step 9: 类型检查 + 构建**

```bash
npm run type-check && npm run build
```

预期：均通过。

- [ ] **Step 10: 确认观感未变**

启动 dev server，打开 `/dashboard` 与 `/system/users`。除 Topbar 从半透明变为实色（Step 2 的有意改动）外，观感应与改动前一致。此时没有任何玻璃 CSS，`data-surface` 是惰性的。

### Task 5: globals.css —— 材质 token、玻璃规则、光晕、降级

本任务是玻璃真正出现的地方。所有 CSS 写在 `globals.css` **文件末尾、任何 `@layer` 之外**。理由：Tailwind v3 把 `@tailwind utilities` 展开成普通 CSS 规则输出在文件靠前位置，我们的规则在其后 → 层叠中更晚，加上选择器特异度 (0,2,0) 高于 `bg-card` 的 (0,1,0)，双重保证覆盖，无需 `!important`。

**Files:**
- Modify: `frontend/src/app/globals.css`（末尾追加；另改 `main` 的顶光规则）
- Modify: `frontend/src/components/layout/AppShell.tsx`（光晕挂载点 + 子元素层叠）

**Interfaces:**
- Consumes: `data-material` 属性（Task 2、3）、`data-surface` 属性（Task 4）
- Produces:
  - CSS 自定义属性 `--glass-bg` / `--glass-bg-strong` / `--glass-blur` / `--glass-saturate` / `--glass-border` / `--glass-highlight` / `--glass-shadow`
  - `AppShell` 最外层 div 带 `data-app-shell` 属性（供光晕选择器锚定）

- [ ] **Step 1: AppShell 加锚点属性与子元素层叠**

`AppShell.tsx` 第 12 行，把：

```tsx
    <div className="flex h-screen overflow-hidden bg-background">
```

改为：

```tsx
    <div data-app-shell className="flex h-screen overflow-hidden bg-background">
```

第 14 行的桌面侧栏包裹层，把：

```tsx
      <div className="hidden lg:flex">
```

改为：

```tsx
      <div className="relative z-[1] hidden lg:flex">
```

第 31 行的右侧列，把：

```tsx
      <div className="flex flex-1 flex-col overflow-hidden">
```

改为：

```tsx
      <div className="relative z-[1] flex flex-1 flex-col overflow-hidden">
```

`z-[1]` 是必需的：光晕伪元素用 `z-index: 0`，若子元素不提到 `1`，它们会与光晕同层按文档顺序叠放，光晕（`::before` 在所有子元素之前生成但 z-index 相同）会被后面的子元素覆盖。

- [ ] **Step 2: 追加材质 token（浅色档 + 深色档）**

在 `globals.css` **文件末尾**追加：

```css
/* ============================================================
   材质 —— 第三维度：solid（默认，无规则）/ glass（macOS 磨砂）
   token 只描述"材质"，不描述颜色；颜色仍由 themes.ts 注入的 HSL 变量负责。
   写在所有 @layer 之外：输出位置靠后 + 特异度 (0,2,0)，稳定覆盖 Tailwind 工具类。
   ============================================================ */
[data-material="glass"] {
  --glass-bg: rgba(255, 255, 255, 0.52);
  --glass-bg-strong: rgba(255, 255, 255, 0.78);
  --glass-blur: 40px;
  --glass-saturate: 200%;
  --glass-border: rgba(255, 255, 255, 0.7);
  --glass-highlight: inset 0 1px 0 rgba(255, 255, 255, 0.95);
  --glass-shadow: 0 8px 32px rgba(15, 23, 42, 0.1);
}

/* 深色玻璃换配方：深底上叠半透明白会发灰,改用半透明黑让背后的光透出来;
   saturate 降到 160%（200% 会让光斑显脏）;亮边是深底上"玻璃厚度"的唯一线索。 */
.dark[data-material="glass"] {
  --glass-bg: rgba(18, 24, 38, 0.58);
  --glass-bg-strong: rgba(18, 24, 38, 0.8);
  --glass-blur: 40px;
  --glass-saturate: 160%;
  --glass-border: rgba(255, 255, 255, 0.12);
  --glass-highlight: inset 0 1px 0 rgba(255, 255, 255, 0.1);
  --glass-shadow: 0 8px 32px rgba(0, 0, 0, 0.36);
}
```

- [ ] **Step 3: 追加玻璃面规则（两档）**

继续在末尾追加：

```css
/* —— 标准档：外壳与卡片 —— */
[data-material="glass"] [data-surface="shell"],
[data-material="glass"] [data-surface="panel"] {
  background-color: var(--glass-bg);
  -webkit-backdrop-filter: blur(var(--glass-blur)) saturate(var(--glass-saturate));
  backdrop-filter: blur(var(--glass-blur)) saturate(var(--glass-saturate));
  border-color: var(--glass-border);
  box-shadow: var(--glass-highlight), var(--glass-shadow);
}

/* —— 加密档：浮层要压住背后内容，数据面要保住表格可读性 —— */
[data-material="glass"] [data-surface="overlay"],
[data-material="glass"] [data-surface="data"] {
  background-color: var(--glass-bg-strong);
  -webkit-backdrop-filter: blur(var(--glass-blur)) saturate(var(--glass-saturate));
  backdrop-filter: blur(var(--glass-blur)) saturate(var(--glass-saturate));
  border-color: var(--glass-border);
  box-shadow: var(--glass-highlight), var(--glass-shadow);
}
```

一律用 `background-color`，不用 `background` 简写——后者会清掉组件可能自带的 background-image。

- [ ] **Step 4: 让 main 透明并关掉顶光**

`globals.css` 末尾的 `main { background-image: radial-gradient(...) }` 规则**保留不动**（solid 态仍需要它），在其后追加：

```css
/* —— glass 态下 main 必须透明：它的 bg-background 与顶光渐变都会遮住光晕 —— */
[data-material="glass"] main {
  background-color: transparent;
  background-image: none;
}
```

- [ ] **Step 5: 追加背景光晕**

继续追加：

```css
/* —— 背景光晕 —— 极淡冷调,静止不动画;色相取自当前主题,换色板时跟着变。
   玻璃需要背后有东西可模糊,否则磨砂退化成灰白实色。 —— */
[data-material="glass"] [data-app-shell]::before {
  content: "";
  position: fixed;
  inset: 0;
  z-index: 0;
  pointer-events: none;
  background-image:
    radial-gradient(46% 38% at 14% 6%, hsl(var(--primary) / 0.16), transparent 64%),
    radial-gradient(42% 34% at 86% 78%, hsl(var(--accent) / 0.13), transparent 64%);
}

/* 深色下需更亮才透得出来 */
.dark[data-material="glass"] [data-app-shell]::before {
  background-image:
    radial-gradient(46% 38% at 14% 6%, hsl(var(--primary) / 0.22), transparent 64%),
    radial-gradient(42% 34% at 86% 78%, hsl(var(--accent) / 0.18), transparent 64%);
}
```

- [ ] **Step 6: 修掉过场动画与 backdrop-filter 的冲突**

`main [data-content]` 当前跑 `fadeInUp`，该动画含 `transform: translateY(...)`。祖先元素上的 `transform` 会新建 backdrop root，导致其内部所有 `backdrop-filter` 在动画期间（0.32s）看不到页面背景——每次切页面卡片都会闪一下空白玻璃。

解决：glass 态下把过场动画换成只动 opacity。继续追加：

```css
/* —— 祖先上的 transform 会新建 backdrop root,使内部 backdrop-filter 失效。
   glass 态下过场只做淡入,不做位移。 —— */
@keyframes fadeInOnly {
  from { opacity: 0; }
  to { opacity: 1; }
}

[data-material="glass"] main [data-content],
[data-material="glass"] .anim-fade-in-up {
  animation: fadeInOnly 0.32s cubic-bezier(0.22, 1, 0.36, 1);
}
```

- [ ] **Step 7: 追加降级**

继续追加：

```css
/* ============================================================
   降级 —— 用户偏好降低透明度 / 浏览器不支持 backdrop-filter
   需恢复三样：面板实色、光晕隐藏、main 的背景色（glass 态设成了 transparent）
   与 prefers-reduced-motion 相互独立，互不影响。
   ============================================================ */
@media (prefers-reduced-transparency: reduce) {
  [data-material="glass"] [data-surface] {
    background-color: hsl(var(--card));
    -webkit-backdrop-filter: none;
    backdrop-filter: none;
    border-color: hsl(var(--border));
    box-shadow: none;
  }
  [data-material="glass"] [data-app-shell]::before,
  .dark[data-material="glass"] [data-app-shell]::before {
    display: none;
  }
  [data-material="glass"] main {
    background-color: hsl(var(--background));
  }
}

@supports not ((backdrop-filter: blur(1px)) or (-webkit-backdrop-filter: blur(1px))) {
  [data-material="glass"] [data-surface] {
    background-color: hsl(var(--card));
    border-color: hsl(var(--border));
    box-shadow: none;
  }
  [data-material="glass"] [data-app-shell]::before {
    display: none;
  }
  [data-material="glass"] main {
    background-color: hsl(var(--background));
  }
}
```

- [ ] **Step 8: 构建验证**

```bash
npm run type-check && npm run build
```

预期：均通过。

- [ ] **Step 9: 人工验证玻璃生效**

启动 `npm run dev`，浏览器 Console 执行：

```js
localStorage.setItem('color-scheme','frost'); localStorage.removeItem('material'); location.reload();
```

打开 `/dashboard`，应看到：侧栏与顶栏半透明并透出背后光晕、指标卡有磨砂与顶部亮边、表格区明显更实（78% vs 52%）、左上与右下有极淡的蓝色光晕。

切深色（点顶栏月亮图标），应看到深色玻璃**不发灰**——面板是半透明黑而非蒙白。

切回 `corporate`（色板下拉）应完全恢复实色，且顶光渐变回来。

清理：

```js
localStorage.removeItem('color-scheme'); localStorage.removeItem('material'); localStorage.removeItem('material-touched');
```

- [ ] **Step 10: 验证 ContextMenu（portal 渲染）也拿到玻璃**

`ContextMenu` 走 `createPortal` 渲染进 `document.body`，不在 `AppShell` 内。但 `data-material` 挂在 `<html>` 上，后代选择器仍然匹配 `<body>` 下的任何节点，因此规则生效。

验证：frost + glass 态下打开 `/system/users`，在表格任意一行上右键，弹出的菜单应有磨砂效果（加密档 78%）。

### Task 6: Topbar 加材质开关 UI + 简白 swatch

**Files:**
- Modify: `frontend/src/components/layout/Topbar.tsx`（第 5 行 import、第 43 行解构、色板下拉内追加开关）

**Interfaces:**
- Consumes: `useTheme()` 的 `material`、`setMaterial`、`isGlass`（Task 2）；`Material` 类型（Task 1）
- Produces: 无（终端 UI）

- [ ] **Step 1: 引入图标**

`Topbar.tsx` 第 5 行的 lucide 导入，把 `Palette, Check` 那段改为包含 `Sparkles`：

```tsx
import { Bell, Search, LogOut, ChevronDown, UserCircle, Menu, Sun, Moon, Palette, Check, Sparkles } from "lucide-react";
```

- [ ] **Step 2: 解构出材质**

第 43 行，把：

```tsx
  const { mode, scheme, toggle, setScheme, schemes, isDark } = useTheme();
```

改为：

```tsx
  const { mode, scheme, toggle, setScheme, setMaterial, schemes, isDark, isGlass } = useTheme();
```

- [ ] **Step 3: 简白 swatch 叠半透明白**

色板列表里的圆形色块（约第 132-137 行），把：

```tsx
                  <span
                    className="h-5 w-5 shrink-0 rounded-full border border-black/10"
                    style={{
                      background: `linear-gradient(135deg, hsl(${isDark ? s.swatch.dark : s.swatch.light}), hsl(${isDark ? s.swatch.dark : s.swatch.light}) 50%, hsl(${isDark ? s.tokens.dark.background : s.tokens.light.background}))`,
                    }}
                  />
```

改为：

```tsx
                  <span
                    className="relative h-5 w-5 shrink-0 overflow-hidden rounded-full border border-black/10"
                    style={{
                      background: `linear-gradient(135deg, hsl(${isDark ? s.swatch.dark : s.swatch.light}), hsl(${isDark ? s.swatch.dark : s.swatch.light}) 50%, hsl(${isDark ? s.tokens.dark.background : s.tokens.light.background}))`,
                    }}
                  >
                    {/* 玻璃方案：叠一层半透明白，暗示材质 */}
                    {s.defaultMaterial === "glass" && (
                      <span className="absolute inset-x-0 bottom-0 top-1/2 bg-white/55 backdrop-blur-[1px]" />
                    )}
                  </span>
```

- [ ] **Step 4: 色板列表下方加分隔线与材质开关**

在 `{schemes.map(...)}` 那个表达式的**闭合花括号之后**、色板下拉容器 `</div>` 之前，插入：

```tsx
            <div className="my-1.5 h-px bg-border" />
            <button
              onClick={() => setMaterial(isGlass ? "solid" : "glass")}
              className={cn(
                "flex w-full items-center gap-3 px-3 py-2 text-small transition-colors hover:bg-muted",
                isGlass ? "text-foreground" : "text-muted-foreground",
              )}
            >
              <Sparkles className="h-5 w-5 shrink-0" />
              <span className="flex-1 text-left">磨砂玻璃</span>
              {isGlass && <Check className="h-4 w-4 text-primary" />}
            </button>
```

材质开关**不关闭下拉**（不调 `setPaletteOpen(false)`）——用户往往想开着玻璃再试几套配色，立刻关掉会打断这个动作。

- [ ] **Step 5: 类型检查 + 构建**

```bash
npm run type-check && npm run build
```

预期：均通过。

- [ ] **Step 6: 人工验证开关与联动**

启动 `npm run dev`，`/dashboard` 打开色板下拉，应看到 6 个配色 + 分隔线 + 「磨砂玻璃」开关，「简白」的色块下半部有一层半透明白。

依次验证：

1. 点「简白」→ 玻璃自动开启（`defaultMaterial` 生效），开关显示勾。
2. 点「磨砂玻璃」关掉 → 变实色，「简白」配色仍在。此时 `material-touched` 已置位。
3. 切到「企业雪白」→ 材质**保持 solid 不被覆盖**（因为已 touched）。
4. 点「磨砂玻璃」开启 → corporate 也能上玻璃（**正交性验证**）。
5. 刷新页面 → 材质与配色都保持，**无首屏闪烁**。

清理：

```js
localStorage.removeItem('color-scheme'); localStorage.removeItem('material'); localStorage.removeItem('material-touched'); location.reload();
```

### Task 7: 截图矩阵与对比度实测

**Files:**
- Create: `frontend/_shoot_glass.mjs`
- Modify: `frontend/src/app/globals.css`（仅当对比度实测不达标时，调 `--glass-bg` 的 alpha）

**Interfaces:**
- Consumes: 前六个任务的全部成果
- Produces: 截图证据 + 对比度结论

- [ ] **Step 1: 写截图脚本**

创建 `frontend/_shoot_glass.mjs`（仿照已有的 `shoot.mjs`，注意端口是 3066）：

```js
import { chromium } from "playwright-core";

const URL = "http://localhost:3066";
const OUT = "C:/Users/LH/AppData/Local/Temp/shots_glass";

const PAGES = [
  ["dashboard", "/dashboard"],
  ["users", "/system/users"],
  ["cases", "/design/cases"],
];

(async () => {
  const browser = await chromium.launch();

  for (const mode of ["light", "dark"]) {
    for (const material of ["glass", "solid"]) {
      const ctx = await browser.newContext({
        viewport: { width: 1440, height: 900 },
        deviceScaleFactor: 1,
      });
      await ctx.addInitScript(
        ({ m, mat }) => {
          try {
            localStorage.setItem("theme", m);
            localStorage.setItem("color-scheme", "frost");
            localStorage.setItem("material", mat);
            localStorage.setItem("material-touched", "1");
            localStorage.setItem("token", "fake-dev-token");
            localStorage.setItem("user", JSON.stringify({ username: "admin", nickname: "Admin" }));
          } catch (e) {}
        },
        { m: mode, mat: material },
      );

      for (const [name, path] of PAGES) {
        const page = await ctx.newPage();
        await page.goto(`${URL}${path}`, { waitUntil: "domcontentloaded", timeout: 30000 });
        await page.waitForTimeout(1600);
        await page.screenshot({ path: `${OUT}/${name}-${mode}-${material}.png` });
        console.log("shot:", `${name}-${mode}-${material}`);
        await page.close();
      }
      await ctx.close();
    }
  }

  // 正交性：indigo + glass
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  await ctx.addInitScript(() => {
    try {
      localStorage.setItem("theme", "light");
      localStorage.setItem("color-scheme", "indigo");
      localStorage.setItem("material", "glass");
      localStorage.setItem("material-touched", "1");
      localStorage.setItem("token", "fake-dev-token");
      localStorage.setItem("user", JSON.stringify({ username: "admin", nickname: "Admin" }));
    } catch (e) {}
  });
  const p = await ctx.newPage();
  await p.goto(`${URL}/dashboard`, { waitUntil: "domcontentloaded", timeout: 30000 });
  await p.waitForTimeout(1600);
  await p.screenshot({ path: `${OUT}/orthogonal-indigo-glass.png` });
  console.log("shot: orthogonal-indigo-glass");

  await browser.close();
})();
```

- [ ] **Step 2: 跑截图**

先起 dev server（另开一个终端）：

```bash
npm run dev
```

然后：

```bash
node _shoot_glass.mjs
```

预期：`C:/Users/LH/AppData/Local/Temp/shots_glass` 下生成 13 张图（3 页 × 2 明暗 × 2 材质 + 1 张正交性）。

- [ ] **Step 3: 逐张看图**

用 Read 工具打开每张图检查：

- `dashboard-light-glass`：侧栏/顶栏/指标卡有磨砂与亮边，光晕可见，表格区明显更实
- `dashboard-dark-glass`：**深色玻璃不发灰**（半透明黑而非蒙白），亮边清晰可辨
- `users-*-glass`：长表格的表头与行文字锐利，行本身无模糊（只有外框是玻璃）
- `cases-*-glass`：Monaco 编辑器区域**完全不受影响**，无半透明
- `*-solid`：与改动前一致，顶光渐变在，无任何玻璃
- `orthogonal-indigo-glass`：indigo 配色也能上玻璃，光晕是紫色调（证明光晕取自 `--primary`）

- [ ] **Step 4: 实测玻璃面上的次级文字对比度**

玻璃是合成层，`getComputedStyle` 拿不到合成后的实际背景色，因此**以截图取样为准**，不写取色脚本。

用 Read 工具打开 `dashboard-light-glass.png` 与 `dashboard-dark-glass.png`，重点看玻璃卡片上的两类次级文字：

- `.eyebrow`（灰色小标签，`muted-foreground` 色 + 极宽字距）
- 指标卡下方的说明文字

判定标准：文字边缘清晰、不发虚、不与背后光晕混色。若任一处发灰难辨，即判定不达标，走 Step 5。

同时看 `users-light-glass.png` 的表格表头（`caption` 级、`muted-foreground` 色）——它在加密档 78% 上，若这里都不清晰，说明 alpha 需要整体上调。

- [ ] **Step 5: 不达标则加密玻璃**

若 Step 4 判定次级文字不够清晰，把 `globals.css` 里的：

```css
  --glass-bg: rgba(255, 255, 255, 0.52);
```

改为：

```css
  --glass-bg: rgba(255, 255, 255, 0.6);
```

深色档同理，`rgba(18, 24, 38, 0.58)` → `rgba(18, 24, 38, 0.66)`。

改完重跑 Step 2 与 Step 3，确认可读性改善且玻璃感仍在。**宁可玻璃薄一点，不牺牲可读性。**

若调整了 alpha，把最终值同步回规格文档 `docs/superpowers/specs/2026-08-03-macos-frosted-glass-theme-design.md` 的「浅色配方 / 深色配方」两节，并在本计划此处记一行说明。

- [ ] **Step 6: 验证降级**

Chrome DevTools → 三点菜单 → More tools → Rendering → 勾选 `prefers-reduced-transparency: reduce`。

frost + glass 态下刷新 `/dashboard`，应看到：全部面板退回实色、光晕消失、`main` 背景色恢复、无任何模糊。

- [ ] **Step 7: 全量验证**

```bash
npm run type-check && npm test && npm run build
```

预期：三项全通过。

`_shoot_glass.mjs` 保留——它与已有的 `shoot.mjs` / `_shoot_full.mjs` 同类，是后续回归的工具。

## Self-Review 记录

写完后对照规格核查，发现并已在计划中处理的问题：

1. **规格说要新建内联脚本，实际已存在** —— `layout.tsx:27-40` 已有主题脚本且已序列化 `SCHEMES`。规格已更正，Task 3 改为在其末尾追加而非新建。
2. **规格未提过场动画冲突** —— `main [data-content]` 的 `fadeInUp` 含 `transform`，祖先 transform 会新建 backdrop root，使内部 `backdrop-filter` 在动画期间失效。Task 5 Step 6 增加了 glass 态下改用纯 opacity 动画的规则。
3. **规格未提 ContextMenu 走 portal** —— 它 `createPortal` 到 `document.body`，不在 `AppShell` 内。因 `data-material` 挂在 `<html>`，后代选择器仍匹配，规则生效。Task 5 Step 10 增加了针对性验证。
4. **规格未提 Topbar 已有 backdrop-blur** —— 已在 Task 4 Step 2 处理（`bg-card/80 backdrop-blur-sm` → `bg-card`）。
5. **项目无测试框架** —— Task 1 装 Vitest，只测真正有分支的逻辑（材质解析与联动规则）；CSS 观感靠 Task 7 的截图矩阵验证。
6. **项目非 git 仓库** —— 已在 Global Constraints 声明跳过所有 commit 步骤。

