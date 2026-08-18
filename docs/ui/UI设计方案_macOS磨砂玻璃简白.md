# Prism UI 设计方案 v2.0 —— macOS 磨砂玻璃 · 简白风

> 版本 v2.0 | 立项日期 2026-08-04 | 适用范围：`frontend/` 全站
> 与 [`UI设计文档.md`](./UI设计文档.md)（v1.0，科技蓝 + AntD Pro 三栏）的关系：**布局骨架完全保留，视觉材质层整体升级**。
> 与 [`../superpowers/specs/2026-08-03-macos-frosted-glass-theme-design.md`](../superpowers/specs/2026-08-03-macos-frosted-glass-theme-design.md)（玻璃材质作为**可选项**）的关系：本方案把玻璃从可选升为**默认**，并在其上补齐圆角、3D 纵深与 macOS 控件三层。

---

## 1. 风格定位

| 维度 | 定位 |
|------|------|
| 主基调 | macOS 磨砂玻璃 + 简白（浅色为主），深色为对等的第二档而非附属 |
| 布局 | Ant Design Pro 式「左侧栏 + 顶栏」企业后台骨架 + 卡片网格内容区 + 总览页数据大屏感 |
| 材质语言 | 毛玻璃（backdrop-blur）+ 较大圆角 + 3D 立体（浮起阴影、顶光、纵深） |
| 整体气质 | 简白克制、玻璃通透、有层次纵深；**不是**「科技感大屏」式重彩 |

**五条气质准则**（有冲突时按序裁决）：

1. **可读性 > 玻璃感**。次级文字在任何玻璃面上都必须清晰；不达标就加密玻璃，宁可玻璃薄。
2. **纵深靠光影，不靠颜色**。层级用阴影阶梯 + 顶光亮边表达，不靠加深背景色或加边框粗细。
3. **克制的通透**。玻璃只用在「面」上（外壳/卡片/浮层/数据框），绝不用在文本控件、代码编辑器、表格行上。
4. **静止的空气感**。背景光晕、顶光一律静止；动效只做淡入与阴影过渡，不做位移漂浮。
5. **默认即最佳观感**。新用户首次打开就是简白 + 玻璃，无需任何设置。

---

## 2. 现状对接点（已具备，本方案复用）

| 能力 | 落点 | 状态 |
|------|------|------|
| 明暗 / 色相 / 材质 三维正交 | `lib/themes.ts` + `lib/useTheme.ts` + `lib/material.ts` | ✅ 已落地 |
| 简白配色 `frost`（`defaultMaterial: "glass"`） | `themes.ts` SCHEMES 第 6 项 | ✅ 已落地 |
| 玻璃材质 CSS 体系（两档浓度 + 深浅两套配方） | `app/globals.css` `[data-material="glass"]` 段 | ✅ 已落地 |
| `data-surface` 标记（shell/panel/data/overlay） | Sidebar / Topbar / Card / Table / Modal / ContextMenu | ✅ 已落地 |
| 首屏防闪内联脚本（含材质解析） | `app/layout.tsx:28-44` | ✅ 已落地 |
| 三通道降级（reduced-transparency / @supports / reduced-motion） | `globals.css` 末尾 | ✅ 已落地 |
| 圆角与阴影按 `面 / 控件` 天然分层 | 面用 `rounded-lg`，控件用 `rounded-md` | ✅ 已落地（本方案的关键前提） |

**关键结论**：本次升级**不改任何组件的 `className`**，只改 token 定义与 CSS 层——与玻璃材质层当初的做法保持同一条架构原则。

---

## 3. Token 层变更

### 3.1 默认主题：corporate/solid → frost/glass

| 项 | 现值 | 新值 |
|----|------|------|
| `DEFAULT_SCHEME`（`themes.ts:426`） | `"corporate"` | `"frost"` |
| 新用户默认材质 | `solid` | `glass`（由 `frost.defaultMaterial` 自然导出，无需改解析逻辑） |
| `layout.tsx` 内联脚本 | 读 `DEFAULT_SCHEME` 常量 | 无需改动，随常量自动跟随 |
| `viewport.themeColor` | `#fcfdfe` / `#131722` | 改为 frost 底色 `#fbfdfe` / `#151a24` |

**对老用户的影响**：`localStorage.color-scheme` 已有值者不受影响（`readScheme` 与内联脚本都优先持久值）。这是有意的——不推翻已选配色。

**企业雪白（corporate）保留**为可选配色，不删除；只是不再是默认。

### 3.2 圆角刻度放大（面放大，控件不动）

现状 `--radius: 0.625rem`（10px）单变量驱动三档，直接调大会把 36px 高的输入框也变成药丸。改为**面与控件解耦**的四档刻度：

```css
:root {
  --radius-xs:  0.375rem;  /*  6px — Badge / Tag / 状态点          */
  --radius-sm:  0.5rem;    /*  8px — 紧凑控件、下拉项              */
  --radius-md:  0.625rem;  /* 10px — Button / Input / Select（不变）*/
  --radius-lg:  1rem;      /* 16px — Card / Table 外框 / Panel     */
  --radius-xl:  1.25rem;   /* 20px — Modal / Drawer / Sheet        */
  --radius:     var(--radius-lg);  /* 兼容别名 */
}
```

`tailwind.config.ts` 的 `borderRadius` 相应改为直接映射（不再用 `calc(var(--radius) - Npx)`）：

```ts
borderRadius: {
  DEFAULT: "var(--radius-xs)",
  sm: "var(--radius-sm)",
  md: "var(--radius-md)",
  lg: "var(--radius-lg)",
  xl: "var(--radius-xl)",
}
```

效果：`rounded-lg` 的面（Card / Table / Modal / EmptyState）自动从 10px → 16px；`rounded-md` 的控件（Button / Input / Textarea / Select / SearchInput）保持 10px 不变。**零组件改动**。

### 3.3 3D 纵深：五级阴影阶梯 + 顶光

现状 `boxShadow` 只有 `subtle` 与 `DEFAULT` 两档发丝级阴影，撑不起「浮起」。新增以海拔命名的阶梯（写进 `tailwind.config.ts`，值取自 CSS 变量以便深浅分档）：

```css
:root {
  /* 顶光：面顶部 1px 高光，是「厚度」的主要线索 */
  --lift-top: inset 0 1px 0 rgba(255, 255, 255, 0.9);

  --e1: 0 1px 2px rgba(15, 23, 42, 0.04);                                   /* 贴地：分隔用 */
  --e2: 0 2px 4px -1px rgba(15, 23, 42, 0.05), 0 8px 16px -6px rgba(15, 23, 42, 0.08);   /* 卡片静止 */
  --e3: 0 4px 8px -2px rgba(15, 23, 42, 0.07), 0 16px 32px -12px rgba(15, 23, 42, 0.12); /* 卡片 hover */
  --e4: 0 8px 16px -4px rgba(15, 23, 42, 0.10), 0 32px 64px -20px rgba(15, 23, 42, 0.20);/* 浮层 / Modal */
}
.dark {
  --lift-top: inset 0 1px 0 rgba(255, 255, 255, 0.08);
  --e1: 0 1px 2px rgba(0, 0, 0, 0.24);
  --e2: 0 2px 4px -1px rgba(0, 0, 0, 0.28), 0 8px 16px -6px rgba(0, 0, 0, 0.36);
  --e3: 0 4px 8px -2px rgba(0, 0, 0, 0.32), 0 16px 32px -12px rgba(0, 0, 0, 0.44);
  --e4: 0 8px 16px -4px rgba(0, 0, 0, 0.40), 0 32px 64px -20px rgba(0, 0, 0, 0.56);
}
```

海拔分配：

| 元素 | 静止 | hover / active |
|------|------|----------------|
| Sidebar / Topbar（shell） | `--lift-top, --e1` | — |
| Card / Stat / 图表容器（panel） | `--lift-top, --e2` | `--lift-top, --e3`（**opt-in**，见下） |
| Table 外框（data） | `--lift-top, --e2` | — |
| Modal / Popover / ContextMenu（overlay） | `--lift-top, --e4` | — |
| Button（primary） | `--e1` | `--e2` |

**hover 浮起是 opt-in 的**（实现期定案）：`[data-surface="panel"]` 只有同时带 `data-lift` 属性时才在 hover 升到 `--e3`（玻璃态另加 `--glass-bg-hover` 浓度 +0.06）。开关暴露为 `<Card lift>`。

> 为什么不无条件生效：本产品的 panel 绝大多数是表单卡、设置卡、筛选卡——它们不可点击，鼠标划过时集体浮动只会变成视觉噪音，且与「简白克制」的定位相悖。浮起应当是**可点击性的信号**，因此只给卡片网格里那些点了会跳转/展开的卡加 `lift`。

### 3.4 玻璃配方微调

现有两档浓度保留（标准 .52 / 加密 .78）。新增两项：

- **边缘光（rim light）**：浅色下面板底缘补 `inset 0 -1px 0 rgba(15,23,42,.04)`，让玻璃有「下沿厚度」，与顶光对称。
- **嵌套玻璃禁令**：玻璃面内部的子面（如 Card 内的 Stat 小块）不得再叠 `backdrop-filter`——两层 blur 会互相取消并使文字发虚。子面改用 `--glass-inner: rgba(255,255,255,.42)` 纯半透明实色，不带 blur。

---

## 4. 硬约束（实现时不可违反）

1. **玻璃面及其任何祖先不得使用 `transform`**。祖先或自身的 `transform` 会新建 backdrop root，使 `backdrop-filter` 采样到空背景，表现为「闪一下空白玻璃」。
   → 因此 3D 浮起**不用 `translateY`**，改用阴影阶梯 `--e2 → --e3` + 玻璃浓度 `+0.06` 的过渡来表达「抬起」。过场动画在 glass 态下已改为纯 opacity（`globals.css` 已实现），本方案沿用该规则并扩展到卡片 hover。
2. **不得给表格行/单元格、`Input`、`Textarea`、`Select`、`SearchInput`、`CodeEditor`(Monaco)、`StatusBadge`、`MethodBadge`、Modal/Drawer 遮罩加 `data-surface`**（沿用既有排除清单）。
3. **每屏 `backdrop-filter` 元素数 ≤ 12**。超出则合并面：把多张并列小卡合成一张玻璃大卡内嵌 `--glass-inner` 子块。
4. **blur 半径固定 40px，不参与任何动画/过渡**（blur 动画是最贵的合成开销）。
5. **一律用 `background-color`，不用 `background` 简写**；`-webkit-backdrop-filter` 必须在标准属性之前。

---

## 5. 布局骨架（保留 v1.0 三区，材质升级）

```
┌─ Topbar  shell · 玻璃 · --e1 · 64px ────────────────────────────┐
│ Logo | 项目 ▾ | 环境 ▾ |  🔍胶囊搜索  | 材质开关 ☀/🌙 | 用户 ▾   │
├────────────┬────────────────────────────────────────────────────┤
│ Sidebar    │  main（glass 态透明，露出背景光晕）                  │
│ shell      │  ┌ PageHeader：面包屑 + 标题 + 操作栏 ─────────────┐│
│ 玻璃 · 256 │  │ 卡片网格：Card = panel · 16px 圆角 · --e2       ││
│ 选中态胶囊  │  │ 表格：Table 外框 = data（加密档 .78）           ││
│            │  └────────────────────────────────────────────────┘│
└────────────┴────────────────────────────────────────────────────┘
背景光晕：[data-app-shell]::before，主色 + accent 两团 radial，静止
```

**侧栏 macOS 化**（本方案新增）：

- 一级分组标题：`.eyebrow` 样式（已有），字距 0.2em，muted 色。
- 菜单项选中态：从「整条方块高亮」改为 **药丸胶囊**（`rounded-full`，`bg-primary/12`，左侧 3px 主色竖条取消），高度 34px，左右内缩 8px。选中项图标同时染主色。
- hover：`bg-foreground/4`，无位移。
- 子菜单层级：原「左侧竖线 + 缩进」中的竖线取消，改为纯缩进（`ml-5`）。胶囊的全圆角贴不上直竖线，两者并存会在每个子项左侧露出月牙形缝隙。子项高度 32px，比一级项低一档。
- 折叠态（<1280px）：仅图标，胶囊变圆形。

---

## 6. macOS 控件补齐清单

以下为 `components/ui/` 需新增或升级的控件，均在现有 token 体系内实现：

| # | 控件 | 类型 | 规格要点 | 优先级 |
|---|------|------|----------|--------|
| C1 | `Segmented` 分段控件 | 新增 | 胶囊容器 `rounded-full` + `bg-muted`，选中滑块白面 + `--e1`，滑块位移用 `left` 过渡而非 transform | P0 |
| C2 | `Switch` 开关 | 新增 | **44×26** 胶囊（非原生 51×31，见下注），圆钮 22px 白 + `--e1`，开态 `bg-primary`、关态 `bg-muted-foreground/30`，钮位移用 `left` 过渡 | P0 |
| C3 | `SearchInput` 胶囊化 | 升级 | `rounded-full`，聚焦时宽度 256→288，图标左置 | P0 |
| C4 | `Modal` → Sheet | 升级 | 圆角 `--radius-xl`，`overlay` 加密玻璃，遮罩 `bg-foreground/25` 不带 blur（避免双层模糊），入场纯 opacity | P0 |
| C5 | `Popover` 带箭头浮层 | 新增 | 加密玻璃 + `--e4`，8px 箭头由 `clip-path` 绘制（不用 transform 旋转） | P1 |
| C6 | `Tooltip` | 新增 | 小玻璃片，`--radius-sm`，延迟 400ms | P1 |
| C7 | 悬浮滚动条 | 升级 | 默认 6px 半透明，容器 hover 时 10px；替换现有常显发丝条 | P1 |
| C8 | `ButtonGroup` 工具条连体按钮 | 新增 | 首尾外圆角、中间直角，1px 分隔线 | P1 |
| C9 | `StatusBadge` 药丸化 | 升级 | `rounded-full` + 状态色圆点 + 低饱和底，替代现有方形 tag | P1 |
| C10 | `Slider` | 新增 | 性能测试并发数/时长用；轨道 4px，圆钮 20px + `--e2` | P2 |

**通用交互规则**：hover 阴影 160ms `ease-out`；active 用 `filter: brightness(.97)` 而非 `scale`（scale 是 transform，会破坏玻璃）。

**实现期定案（偏离原稿）**：

- **Switch 尺寸 44×26，非 macOS 原生的 51×31**。原生尺寸是为触摸屏定的；本产品行高 36px、表单密集，51px 宽的开关会比同行的输入框还抢眼。开态色用 `primary` 而非 `success`——「开/关」不是「成功/失败」，语义色不该借用。
- **`Switch` 只用于单一布尔属性**（如「设为默认模型」「用户侧栏可见」），无论它是立即生效还是随表单提交。多选列表（聊天页知识库/Skills 多选、执行页用例多选、性能页接口多选）仍用 `checkbox`——开关表达「一个东西的开/关」，复选框表达「从集合里挑若干」，混用会让用户以为每一项都各自独立生效。
- **`Segmented` 只用于 2–4 个互斥项**。超过 4 项仍用 `Select`：分段控件靠等宽平分容器，项数一多每格文字就会挤到看不清。

---

## 7. 数据大屏感（总览页）

仅总览页 `dashboard` 强化，其余页面保持后台克制：

- **指标区**：4 列玻璃卡网格（<1280px 降 2 列）。每卡：`.eyebrow` 标签 + 超大 `tabular-nums` 数值（32px/600）+ 同比箭头 + 底部 40px 迷你 sparkline（面积图，主色 12% 填充）。
- **卡片纵深**：`--lift-top, --e2`，hover 升 `--e3` + 玻璃浓度 +0.06。
- **图表区**：容器为 `panel`，图表本身背景透明，坐标轴/网格线用 `--border`，系列色取 `--primary` / `--accent` / `--vermilion` / `--success`。
- **禁止**：霓虹辉光、深色渐变大屏底、动态数字滚动、粒子背景——与「简白克制」冲突。

---

## 8. 深色模式

深色不是浅色的反相，而是**同一套结构的第二档配方**：

- 玻璃底改半透明黑 `rgba(18,24,38,.58)`（叠白会发灰），`saturate` 降至 160%。
- 顶光是深底上「玻璃厚度」的唯一线索，`rgba(255,255,255,.08)` 不可省略。
- 阴影加重（见 §3.3 `.dark` 档），因为深底上淡阴影不可见。
- 背景光晕透明度上调（.22 / .18），否则透不出来。

---

## 9. 可访问性与降级

| 通道 | 触发 | 表现 |
|------|------|------|
| `prefers-reduced-transparency: reduce` | 系统偏好 | 全部面退实色、光晕隐藏、`main` 背景恢复、阴影降至 `--e1` |
| `@supports not (backdrop-filter)` | 老浏览器 | 同上（不含阴影降级） |
| `prefers-reduced-motion: reduce` | 系统偏好 | 动画时长 0.01ms（已实现），与上两条互相独立 |

**对比度要求**：玻璃面上的 `muted-foreground` 次级文字与实际合成背景对比度 ≥ 4.5:1。玻璃是合成层，`getComputedStyle` 取不到合成后颜色，**以截图取样为准**——不达标则整体上调玻璃 alpha（标准档 .52→.60，加密档 .78→.84），而非单点打补丁。

**焦点可见**：`:focus-visible` 保持 `ring-2 ring-ring/30`；玻璃面上焦点环需提到 `ring-ring/50` 才够可辨。

---

## 10. 性能预算

| 指标 | 预算 |
|------|------|
| 每屏 `backdrop-filter` 元素数 | ≤ 12 |
| blur 半径 | 固定 40px，不动画 |
| 首屏无闪烁 | 内联脚本在 hydration 前写好 `data-material`（已实现） |
| 长表格（1000 行）滚动 | 表格行不带玻璃，仅外框一层；滚动帧率 ≥ 50fps |
| Monaco 编辑器 | 完全不受材质层影响（无 `data-surface`） |

---

## 11. 实施分期

| 期 | 内容 | 验收方式 |
|----|------|----------|
| **P0** | §3.1 默认主题切换、§3.2 圆角刻度、§3.3 阴影阶梯、§5 侧栏胶囊、C1–C4 控件 | 截图矩阵 + `npm run type-check && npm test && npm run build` |
| **P1** | C5–C9 控件、§7 总览页大屏感、§3.4 嵌套玻璃治理 | 截图矩阵 + 对比度实测 |
| **P2** | C10 Slider、性能实测（长表格帧率）、降级三通道复测 | DevTools Rendering 面板逐通道验证 |

**截图矩阵**（仿照现有 `frontend/_shoot_full.mjs` / `shoot.mjs` 新建 `frontend/_shoot_glass.mjs`，端口 3066）：6 个代表页（dashboard / 用例管理 / 接口管理 / 执行记录 / 性能测试 / 系统用户）× 明暗 2 档 × glass/solid 2 档 = 24 张，另加 1 张正交性验证（indigo + glass）。

---

## 12. 明确不做

- 不推翻 AntD Pro 三区骨架，不改导航信息架构。
- 不删除既有 5 套配色，不移除「材质开关」（玻璃仍可关）。
- 不引入新的 UI 框架或图标库。
- 不做 3D 变换（透视、旋转、视差）——「3D 立体感」在本方案中特指**光影纵深**，不是几何变换。
- 不做科技感大屏（霓虹、粒子、深色渐变底）。
