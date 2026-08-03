# macOS 磨砂玻璃简白风主题 —— 设计规格

日期：2026-08-03
状态：已确认，待实现

## 目标

给平台主题系统增加 macOS 风格的磨砂玻璃材质与一套「简白」配色。材质作为独立的第三维度，任意配色都可开启玻璃。

## 决策摘要

| 决策点 | 结论 |
|---|---|
| 架构 | 材质提升为第三维度：明暗 × 色相 × 材质 |
| 玻璃强度 | 重玻璃 —— blur 40px / saturate 200%（浅色档） |
| 玻璃背后 | 极淡冷调光晕，静止不动画 |
| 选择方式 | 新增「简白」配色 + 独立材质开关，选简白时默认开玻璃 |
| 玻璃落点 | 外壳 + 浮层 + 卡片；表格行/输入框/Monaco 保持实底 |
| 深色玻璃 | 换配方（半透明黑 + 强亮边），不照搬浅色参数 |
| 降级 | `prefers-reduced-transparency` 自动退回实色 |

## 一、架构：材质作为第三维度

现有主题是二维的：明暗（`.dark` 类）× 色相（CSS 变量注入 `:root`）。材质作为第三维，用 `<html data-material>` 属性承载，取值 `solid` | `glass`，默认 `solid`。

三维互不干涉，各走各的通道：

| 维度 | 载体 | localStorage key |
|---|---|---|
| 明暗 | `html.dark` 类 | `theme` |
| 色相 | `:root` 上的 CSS 变量 | `color-scheme` |
| 材质 | `html[data-material]` 属性 | `material` |

### 材质 token 与颜色 token 分离

材质不引入新的颜色 token，而是引入一组独立的**材质 token**。业务组件的 `className` 不变——它们继续写 `bg-card` / `bg-popover`；glass 态下由更高优先级的属性选择器覆盖这些工具类的背景与边框（机制见第三节）。

```
--glass-bg          面板底色（含 alpha）
--glass-bg-strong   数据面加密档（表格外框 / 浮层）
--glass-blur        模糊半径
--glass-saturate    饱和度提升
--glass-border      边框色（亮边）
--glass-highlight   inset 顶部高光
--glass-shadow      外投影
```

浅色档与深色档给两套值，分别写在 `[data-material="glass"]` 和 `.dark[data-material="glass"]` 选择器里。

### themes.ts 类型扩展

```ts
export type Material = "solid" | "glass";

export interface ColorScheme {
  key: ColorSchemeKey;
  name: string;
  swatch: { light: string; dark: string };
  tokens: { light: ThemeTokens; dark: ThemeTokens };
  /** 选中此方案时的默认材质；未声明等于 "solid" */
  defaultMaterial?: Material;
}
```

`ColorSchemeKey` 增加 `"frost"`。新增的 `frost` 方案声明 `defaultMaterial: "glass"`，其余 5 套不声明。

切换方案时若目标方案声明了 `defaultMaterial`，顺带切材质；但用户手动改过材质后（`material-touched` 标记为 `"1"`），切色板不再覆盖材质选择。

## 二、玻璃的落点与配方

### 上玻璃的面

| 面 | 组件 | 档位 |
|---|---|---|
| 侧栏 | `Sidebar` 的 `<aside>` | 标准 52% |
| 顶栏 | `Topbar` 的 `<header>` | 标准 52% |
| 卡片 | `Card` | 标准 52% |
| 浮层 | `Modal` 面板、`ContextMenu`、Topbar 色板下拉、Topbar 用户菜单 | 加密 78% |
| 表格外框 | `Table` 最外层容器 `<div>` | 加密 78% |

### 保持实底的面（明确排除）

表格 `<tr>` / `<td>`、`Input`、`Textarea`、`Select`、`SearchInput`、Monaco 代码编辑器容器（`CodeEditor`）、`StatusBadge`、`MethodBadge`。

理由：长表格每行跑 `backdrop-filter` 会掉帧；Monaco 自带主题背景，套玻璃会打架；输入框半透明会削弱「可输入」的视觉信号。

### 浅色配方

```css
--glass-bg:        rgba(255, 255, 255, 0.52);
--glass-bg-strong: rgba(255, 255, 255, 0.78);
--glass-blur:      40px;
--glass-saturate:  200%;
--glass-border:    rgba(255, 255, 255, 0.70);
--glass-highlight: inset 0 1px 0 rgba(255, 255, 255, 0.95);
--glass-shadow:    0 8px 32px rgba(15, 23, 42, 0.10);
```

### 深色配方

深色下叠半透明白会发灰，因此底色改用**半透明黑**——让背后的光透出来而不是糊上一层白。饱和度提升降到 160%（深色下 200% 会让光斑显脏）。亮边改用低透明度白：1px 白线在深底上是「玻璃厚度」的唯一线索，比浅色档更关键。

```css
--glass-bg:        rgba(18, 24, 38, 0.58);
--glass-bg-strong: rgba(18, 24, 38, 0.80);
--glass-blur:      40px;
--glass-saturate:  160%;
--glass-border:    rgba(255, 255, 255, 0.12);
--glass-highlight: inset 0 1px 0 rgba(255, 255, 255, 0.10);
--glass-shadow:    0 8px 32px rgba(0, 0, 0, 0.36);
```

### 背景光晕

浅色档 alpha 约 0.16 / 0.13；深色档提到 0.22 / 0.18（深底上需更亮才透得出来）。两团 `radial-gradient`，色相取自当前主题的 `--primary` 与 `--accent`（形如 `hsl(var(--primary) / 0.16)`），因此换色板时光晕跟着变。

**静止，不做动画** —— 飘动的光斑在长时间使用的工作台上是干扰。

只在 `[data-material="glass"]` 下渲染；`solid` 态完全不生成此伪元素。

#### 层叠顺序（关键）

光晕挂在 `AppShell` 最外层容器的 `::before` 上，但该容器带 `bg-background`（不透明）。若给伪元素 `z-index: -1`，它会落到父元素背景之下而完全不可见。正确做法：

- 伪元素：`position: fixed; inset: 0; z-index: 0; pointer-events: none`
- `AppShell` 的直接子元素（侧栏容器、右侧列）：`position: relative; z-index: 1`

同时，glass 态下 `<main>` 必须**透明**。当前 `main` 带 `bg-background`，且 `globals.css` 给 `main` 加了一层顶光渐变 —— 两者都会遮住光晕。因此：

```css
[data-material="glass"] main {
  background-color: transparent;
  background-image: none;   /* 关掉顶光，避免与光晕叠加 */
}
```

`solid` 态下 `main` 的顶光保持现状不变。

## 三、CSS 实现机制

### 核心约束

不改动 200+ 处业务组件的 `className`。玻璃通过**属性选择器改写既有工具类的表现**实现，而非让组件切换 class。

### data-surface 约定

靠标签名（`aside` / `header`）选择过于脆弱，且 `Card` 与 `Table` 都是 `<div>`，无法区分。因此引入一个薄约定：在需要玻璃的组件上加 `data-surface` 标记。这是唯一侵入组件的改动，共 7 处：

| 组件 | 文件 | 标记 |
|---|---|---|
| `Sidebar` 的 `<aside>` | `components/layout/Sidebar.tsx` | `data-surface="shell"` |
| `Topbar` 的 `<header>` | `components/layout/Topbar.tsx` | `data-surface="shell"` |
| `Card` | `components/ui/index.tsx` | `data-surface="panel"` |
| `Table` 外框 | `components/ui/index.tsx` | `data-surface="data"` |
| `Modal` 面板 | `components/ui/index.tsx` | `data-surface="overlay"` |
| `ContextMenu` | `components/ui/ContextMenu.tsx` | `data-surface="overlay"` |
| Topbar 两个下拉 | `components/layout/Topbar.tsx` | `data-surface="overlay"` |

CSS 按 `data-surface` 值分档：`shell` / `panel` 用标准档（`--glass-bg`），`data` / `overlay` 用加密档（`--glass-bg-strong`）。

`solid` 态下这些属性完全无副作用 —— 没有任何 CSS 规则匹配它们。

### 规则形态

```css
[data-material="glass"] [data-surface="shell"],
[data-material="glass"] [data-surface="panel"] {
  background-color: var(--glass-bg);
  -webkit-backdrop-filter: blur(var(--glass-blur)) saturate(var(--glass-saturate));
  backdrop-filter: blur(var(--glass-blur)) saturate(var(--glass-saturate));
  border-color: var(--glass-border);
  box-shadow: var(--glass-highlight), var(--glass-shadow);
}

[data-material="glass"] [data-surface="data"],
[data-material="glass"] [data-surface="overlay"] {
  background-color: var(--glass-bg-strong);
  /* 同上的 filter / border / shadow */
}
```

用 `background-color`（而非 `background` 简写）以免清掉组件自带的 background-image。

### 优先级

上述选择器是「属性 + 后代」组合（0,2,0），高于 Tailwind 的单类 `bg-card`（0,1,0），因此无需 `!important` 即可覆盖。规则须写在 `@layer utilities` 之后或层外，确保不被 Tailwind 的 layer 排序压过。

### 已有 backdrop-blur 的清理

`Topbar` 的 `<header>` 当前已带 `bg-card/80 backdrop-blur-sm`，`AppShell` 的移动端 drawer 遮罩带 `backdrop-blur-sm`。前者会与新规则叠加出双层模糊 —— 实现时把 header 的 `bg-card/80 backdrop-blur-sm` 改为 `bg-card`，模糊统一交给材质层。drawer 遮罩不带 `data-surface`，保持现状。

### 为什么不用 Tailwind 的 backdrop-blur 类

要在两种材质态间切换同一元素的表现，用类名就得在每个组件里读 `useTheme()` 拼 className —— 7 处变成 7 处 hook 调用，外加 SSR 不一致风险。属性选择器是纯 CSS：零运行时、零闪烁。

### 降级

```css
@media (prefers-reduced-transparency: reduce) {
  [data-material="glass"] [data-surface] {
    background-color: hsl(var(--card));
    backdrop-filter: none;
    -webkit-backdrop-filter: none;
    box-shadow: none;
    border-color: hsl(var(--border));
  }
  [data-material="glass"]::before { display: none; }
  [data-material="glass"] main { background-color: hsl(var(--background)); }
}

@supports not ((backdrop-filter: blur(1px)) or (-webkit-backdrop-filter: blur(1px))) {
  /* 同上：老浏览器直接给实色，避免半透明糊成一片 */
}
```

降级须恢复三样东西：面板实色、光晕隐藏、`main` 的背景色（glass 态把它设成了 transparent）。

这两个降级与 `prefers-reduced-motion` 相互独立，互不影响。

## 四、状态管理与切换

### useTheme 扩展

```ts
type Material = "solid" | "glass";
const MATERIAL_KEY = "material";
const MATERIAL_TOUCHED_KEY = "material-touched";
```

读取优先级：`localStorage.material` → 当前色板的 `defaultMaterial` → `"solid"`。

`applyMaterial(m)` 只做两件事：`document.documentElement.setAttribute("data-material", m)` 与写 localStorage。材质 token 全在 CSS 里，无需 JS 注入。

### 色板与材质的联动规则

```ts
const setScheme = (sc: ColorSchemeKey) => {
  // …注入颜色 token（现有逻辑不变）…
  const touched = localStorage.getItem(MATERIAL_TOUCHED_KEY) === "1";
  if (!touched) {
    applyMaterial(getScheme(sc).defaultMaterial ?? "solid");
  }
};

const setMaterial = (m: Material) => {
  localStorage.setItem(MATERIAL_TOUCHED_KEY, "1");
  applyMaterial(m);
};
```

语义：首次选「简白」自动获得玻璃；用户一旦手动开关过材质，此后切色板不再覆盖其选择。

`useTheme` 的返回值增加 `material` 与 `setMaterial`。

### 首屏闪烁

`layout.tsx:27-40` **已有**一段内联主题脚本，它把 `SCHEMES` 序列化进页面，在 hydration 前注入 `.dark` 类与色相变量。明暗闪烁已解决，无需新建脚本。

本次只需在该脚本末尾追加材质解析：读 `localStorage.material`，缺省时回落到已解析出的色板对象的 `defaultMaterial`，再缺省 `solid`，然后 `setAttribute('data-material', …)`。

由于脚本已持有完整的 `SCHEMES`（含 `defaultMaterial` 字段），它能正确解析首次访问「选了简白但还没写过 material 键」的情形，无需额外兜底假设。

### 默认值不变

`DEFAULT_SCHEME` 保持 `corporate`，`globals.css` 的 `:root` 兜底值保持现状。本次是「增加」一套方案与一个维度，不改变新用户的默认观感。

### UI 入口

Topbar 色板下拉的配色列表下方，加一条分隔线与一个材质切换项：

```
配色方案
  ● 活力蓝紫
  ● 清新青绿
  ● 暖阳珊瑚
  ● 静谧墨色
  ● 企业雪白
  ● 简白          ← 新增第 6 项
─────────────
  ▢ 磨砂玻璃      ← 材质开关
```

材质开关是勾选式（`Check` 图标表示开启），点击调用 `setMaterial`。

## 五、简白配色方案（frost）

设计意图：比 `corporate` 更轻、更中性。底色去掉企业蓝的方向感，主色从 mid-navy 提亮成清透天青蓝，边框更淡。**在 `solid` 态下也要成立** —— 用户可能关掉玻璃只留这套配色。

### 浅色档

```
background:            210 30% 99%
foreground:            215 25% 15%
card:                  0 0% 100%
card-foreground:       215 25% 15%
popover:               0 0% 100%
popover-foreground:    215 25% 15%
elevated:              0 0% 100%
elevated-foreground:   215 25% 15%
muted:                 210 24% 97%
muted-foreground:      215 12% 42%
faint-foreground:      215 10% 60%
primary:               212 92% 45%
primary-foreground:    0 0% 100%
vermilion:             28 85% 52%
vermilion-foreground:  0 0% 100%
accent:                199 89% 48%
accent-foreground:     0 0% 100%
destructive:           0 75% 55%
destructive-foreground:0 0% 100%
success:               152 60% 40%
warning:               38 88% 50%
border:                214 20% 92%
input:                 214 20% 90%
ring:                  212 92% 45%
```

### 深色档

```
background:            215 28% 12%
foreground:            210 22% 93%
card:                  215 25% 15%
card-foreground:       210 22% 93%
popover:               215 24% 17%
popover-foreground:    210 22% 93%
elevated:              215 24% 17%
elevated-foreground:   210 22% 93%
muted:                 215 22% 19%
muted-foreground:      210 15% 67%
faint-foreground:      210 12% 53%
primary:               205 90% 62%
primary-foreground:    215 28% 10%
vermilion:             32 88% 60%
vermilion-foreground:  215 28% 10%
accent:                193 85% 58%
accent-foreground:     215 28% 10%
destructive:           0 72% 62%
destructive-foreground:0 0% 100%
success:               152 58% 52%
warning:               38 86% 58%
border:                215 18% 25%
input:                 215 18% 26%
ring:                  205 90% 62%
```

### Swatch 预览

色板选择器的圆形色块目前是 `primary → background` 渐变。简白项的色块叠一层半透明白，视觉上暗示它是玻璃方案。

## 六、验证

1. `npx tsc --noEmit` 与 `npm run build` 通过
2. **截图矩阵**（复用项目已有的 `shoot.mjs` / `_shoot_full.mjs`）：`frost` × 明/暗 × glass/solid = 4 组，覆盖仪表盘（指标卡 + 表格）、用例编辑器（Monaco）、系统用户页（长表格）
3. **正交性验证**：给 `indigo` 开玻璃，确认第三维度真正独立，而非只有简白可用
4. **降级验证**：开启 `prefers-reduced-transparency` 后确认退回实色、光晕消失

### 对比度硬约束

重玻璃 52% 底色下，`muted-foreground` 这类次级文字压在光晕上可能掉到 4.5:1 以下。实测玻璃面上的次级文字对比度，不达标就提高 `--glass-bg` 的 alpha —— **宁可玻璃薄一点，不牺牲可读性**。若实测 52% 不达标，提到 60% 左右并在实现时告知。

## 七、不做的事（YAGNI）

- 壁纸 / 自定义背景图及配套的用户选图机制
- 光晕动画
- 每组件独立的玻璃强度调节
- 为其他 5 套配色单独调玻璃参数（共用一套材质 token）

## 改动文件清单

| 文件 | 改动 |
|---|---|
| `frontend/src/lib/themes.ts` | 加 `Material` 类型、`defaultMaterial` 字段、`frost` 方案 |
| `frontend/src/lib/useTheme.ts` | 加材质维度与联动规则 |
| `frontend/src/app/globals.css` | 材质 token、`data-surface` 规则、光晕、降级 |
| `frontend/src/app/layout.tsx` | 已有内联主题脚本末尾追加材质解析 |
| `frontend/src/components/layout/AppShell.tsx` | 光晕伪元素的挂载点 + 子元素层叠 `z-index` |
| `frontend/src/components/layout/Sidebar.tsx` | `data-surface="shell"` |
| `frontend/src/components/layout/Topbar.tsx` | `data-surface`（3 处）+ 材质开关 UI + 去掉既有 `backdrop-blur-sm` |
| `frontend/src/components/ui/index.tsx` | `data-surface`（Card / Table / Modal） |
| `frontend/src/components/ui/ContextMenu.tsx` | `data-surface="overlay"` |

