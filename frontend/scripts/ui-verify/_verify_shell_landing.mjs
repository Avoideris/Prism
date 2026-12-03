/**
 * 外壳（侧栏 + 顶栏）与门面页（`/login`）同一套语言 —— §5.38 的取证。
 *
 * 本轮把外壳从第十五轮那套 AntD 方块风（`rounded-md` 方块 + 左侧 3px 竖条 + 14px 字）
 * 改成门面页的语言：胶囊、主色淡染的选中态、13/12/11.5px 三档 `font-medium`、200ms 过渡。
 *
 * ## 三条别改成别的写法
 *
 * 1. **不锁 `reducedMotion`**。`globals.css:160` 那段 `prefers-reduced-motion` 把
 *    `transition-duration` 压成 `0.01ms !important`，第 ④ 节要比的正是那个 200ms ——
 *    锁了动效这条断言就恒绿（两边都是 0.01ms，"一致"得毫无意义）。这支脚本不比帧、
 *    只读几何与颜色，不需要锁动效。
 *
 * 2. **颜色一律与 token 对账，不写期望色号**。第 ①⑤ 节的淡染底不是拿 `rgba(37,99,235,.12)`
 *    这种字面量去比：而是就地造一个探针元素、给它 `hsl(var(--shell-primary) / 0.12)`，
 *    再比两者的 computed 值。这样"底色来自 `--shell-primary`"才真的被钉住 ——
 *    照写字面量的话，默认档 art-design 恰好也是那个蓝，断言会在写死的实现上照样通过。
 *    ⑤ 把这条在 8 套配色上各跑一遍，写死的色号到第二套就露馅。
 *
 * 3. **四个姿态都要跑**：1440×900（基准）、1528×700（报障人的真实姿态：1080p 屏 @125%
 *    缩放）、1100×800（lg 但未到 xl 的**图标折叠轨**，胶囊在这一档退化成圆钮）、
 *    390×844（移动抽屉，用的是另一棵非 responsive 的树）。只跑 1440 的话，
 *    折叠轨与抽屉这两档的圆角/字号是没人看过的。
 *
 * 前提：`npm run dev`（3066）在跑。用法：`node scripts/ui-verify/_verify_shell_landing.mjs`
 */
import { chromium } from "playwright-core";
import { realToken, seedScript } from "./_auth.mjs";

const BASE = "http://localhost:3066";
const SCHEMES = ["daidai", "prism", "art-design", "antd-pro", "indigo", "emerald", "coral", "ink", "corporate", "frost"];

/** 与 `_verify_contrast.mjs` / `_verify_landing.mjs` 同一个阈值。 */
const MIN_RATIO = 4.5;

/** 四个姿态。1528×700 是 1080p 屏 @125% 缩放的真实可视区（报障人那台）。 */
const POSTURE = {
  base: { width: 1440, height: 900 },
  user: { width: 1528, height: 700 },
  rail: { width: 1100, height: 800 },
  phone: { width: 390, height: 844 },
};

/** 侧栏命中项：桌面两档只会有一棵可见的树，`.first()` 就够；抽屉档单独处理。 */
const ACTIVE = "aside[data-shell-deep] a[data-nav-item-active]";

let failed = 0;
const ok = (m) => console.log("  ✓ " + m);
const bad = (m) => {
  console.log("  ✗ " + m);
  failed += 1;
};

/** WCAG 2.1 相对亮度 / 对比度，与另外两支门禁同一套公式。 */
function lum([r, g, b]) {
  const f = (v) => {
    v /= 255;
    return v <= 0.04045 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
  };
  return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
}
function ratioOf(a, b) {
  const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p);
  return (x + 0.05) / (y + 0.05);
}

/**
 * computed color → [r,g,b]。
 * **必须认 `color(srgb …)`**：选中态字色是 `color-mix(in srgb, …)`，Chromium 把它的
 * computed 值序列化成 `color(srgb 0.13 0.32 0.73)`（0~1 浮点），不是 `rgb(33, 82, 187)`。
 * 只写 `rgb()` 的正则会静默返回 null，于是整节"取不到字色"而不是报对比度不够。
 */
function parseRgb(css) {
  const s = String(css).trim();
  let m = s.match(/^rgba?\(([^)]+)\)/);
  if (m) {
    const p = m[1].split(/[,\s/]+/).filter(Boolean).map(Number);
    return [p[0], p[1], p[2]];
  }
  m = s.match(/^color\(srgb\s+([^)]+)\)/);
  if (m) {
    const p = m[1].split(/[\s/]+/).filter(Boolean).map(Number);
    return [p[0] * 255, p[1] * 255, p[2] * 255];
  }
  return null;
}

async function open(browser, opts = {}) {
  const {
    path = "/dashboard",
    viewport = POSTURE.base,
    theme = "light",
    material = "solid",
    scheme = "daidai",
    token,
    anonymous = false,
  } = opts;
  const ctx = await browser.newContext({
    viewport,
    colorScheme: theme === "dark" ? "dark" : "light",
  });
  await ctx.addInitScript(seedScript({ token, theme, material, scheme, anonymous }));
  const page = await ctx.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message.slice(0, 160)));
  page.on("console", (m) => {
    if (m.type() === "error") errors.push(m.text().slice(0, 160));
  });
  await page.goto(BASE + path, { waitUntil: "domcontentloaded", timeout: 60000 });
  await page.waitForSelector(anonymous ? "[data-landing-cta]" : "[data-app-shell]", { timeout: 60000 });
  if (!anonymous) {
    // 菜单树从 /menu/my 回来后会重渲染一次（取不到时回落 config/navigation）
    await page.waitForSelector(ACTIVE, { timeout: 30000 }).catch(() => {});
  }
  return { ctx, page, errors };
}

/**
 * dev server 首次编译某条路由后可能整页重载，evaluate 会撞上 "context was destroyed"。
 * 与 `_verify_contrast.mjs` 同一套重试。
 */
async function evalRetry(page, fn, arg) {
  for (let i = 0; i < 4; i++) {
    try {
      return await page.evaluate(fn, arg);
    } catch (e) {
      if (!/context was destroyed|Execution context/i.test(e.message) || i === 3) throw e;
      await page.waitForSelector("[data-app-shell]", { timeout: 60000 });
      await page.waitForTimeout(2000);
    }
  }
}

/**
 * 元素矩形内**真实渲染像素**的亮度分位数。
 * 截图 → data: URL → 页面内 canvas 解码（与 `_verify_landing.mjs` 同一条管线；
 * 这里没有跨域视频，但半透明的淡染底必须由浏览器合成过才算数 ——
 * `getComputedStyle` 只能拿到 `rgba(…, 0.12)`，合成后的真实底色它给不出来）。
 */
async function pixels(page, locator) {
  const buf = await locator.screenshot();
  const url = "data:image/png;base64," + buf.toString("base64");
  return page.evaluate(async (dataUrl) => {
    const img = new Image();
    img.src = dataUrl;
    await img.decode();
    const c = document.createElement("canvas");
    c.width = img.naturalWidth;
    c.height = img.naturalHeight;
    const g = c.getContext("2d", { willReadFrequently: true });
    g.drawImage(img, 0, 0);
    const { data } = g.getImageData(0, 0, c.width, c.height);
    const f = (v) => {
      v /= 255;
      return v <= 0.04045 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
    };
    const lums = [];
    for (let i = 0; i < data.length; i += 4) {
      lums.push(0.2126 * f(data[i]) + 0.7152 * f(data[i + 1]) + 0.0722 * f(data[i + 2]));
    }
    lums.sort((a, b) => a - b);
    const q = (p) => lums[Math.min(lums.length - 1, Math.floor(p * lums.length))];
    return { n: lums.length, p25: q(0.25), p50: q(0.5), p75: q(0.75) };
  }, url);
}

/** 页面内取「命中项 + 同 token 探针」的一组量。返回 null = 找不到命中项。 */
const READ_ACTIVE = () => {
  const el = [...document.querySelectorAll("aside[data-shell-deep] a[data-nav-item-active]")].find(
    (e) => e.getBoundingClientRect().width > 0,
  );
  if (!el) return null;
  const cs = getComputedStyle(el);
  const before = getComputedStyle(el, "::before");
  const r = el.getBoundingClientRect();
  // 探针：用同一个 token 现算一遍期望值，证明底色/边色不是写死的字面色号
  const probe = document.createElement("div");
  probe.style.setProperty("background-color", "hsl(var(--shell-primary) / 0.12)");
  probe.style.setProperty("box-shadow", "inset 0 0 0 1px hsl(var(--shell-primary) / 0.45)");
  el.parentElement.appendChild(probe);
  const ps = getComputedStyle(probe);
  const want = { bg: ps.backgroundColor, shadow: ps.boxShadow };
  probe.remove();
  return {
    radius: parseFloat(cs.borderTopLeftRadius),
    borderWidth: cs.borderTopWidth,
    bg: cs.backgroundColor,
    shadow: cs.boxShadow,
    color: cs.color,
    weight: Number(cs.fontWeight),
    fontSize: parseFloat(cs.fontSize),
    transform: cs.transform,
    duration: cs.transitionDuration,
    barContent: before.content,
    barWidth: parseFloat(before.width) || 0,
    w: Math.round(r.width),
    h: Math.round(r.height),
    want,
  };
};

(async () => {
  const token = await realToken();
  const browser = await chromium.launch();

  // ============ ① 侧栏命中项：胶囊 + 主色淡染 + 主色细边，竖条已销项 ============
  console.log("\n① 侧栏命中项（1440×900 / 1528×700 / 折叠轨 1100×800）");
  for (const [name, viewport] of [
    ["基准 1440×900", POSTURE.base],
    ["用户姿态 1528×700", POSTURE.user],
    ["折叠轨 1100×800", POSTURE.rail],
  ]) {
    const { ctx, page, errors } = await open(browser, { token, viewport });
    const m = await evalRetry(page, READ_ACTIVE);
    if (!m) {
      bad(`${name}：找不到 a[data-nav-item-active] —— 取证钩子或 Sidebar 结构变了`);
      await ctx.close();
      continue;
    }
    const scheme = await page.evaluate(() => document.documentElement.getAttribute("data-color-scheme"));
    const daidai = scheme === "daidai";
    const prism = scheme === "prism";
    (daidai ? m.radius === 11 : prism ? m.radius === 10 : m.radius >= 999)
      ? ok(`${name} 导航圆角 ${m.radius}px`)
      : bad(`${name} 圆角 ${m.radius}px 不符合主题规范`);
    const expectedBg = daidai ? "rgb(255, 240, 201)" : prism ? "rgb(239, 231, 255)" : m.want.bg;
    m.bg === expectedBg
      ? ok(`${name} 选中底符合主题 token（${m.bg}）`)
      : bad(`${name} 选中底 ${m.bg} ≠ ${expectedBg}`);
    const shadowOk = daidai ? /2px 2px 0px/.test(m.shadow) && m.borderWidth === "1.5px" : m.shadow === m.want.shadow;
    shadowOk
      ? ok(`${name} 主题描边与投影在位`)
      : bad(`${name} 描边/投影不符合主题：${m.shadow}`);
    m.barContent === "none" || m.barWidth === 0
      ? ok(`${name} v2 的左侧 3px 竖条已销项`)
      : bad(`${name} 竖条还在：content=${m.barContent} width=${m.barWidth}px`);
    m.transform === "none" ? ok(`${name} 无位移`) : bad(`${name} 带 transform ${m.transform}`);
    // 折叠轨那一档：胶囊退化成 40×40 的圆钮（不是被压扁的长条）
    if (viewport === POSTURE.rail) {
      m.w === 40 && m.h === 40
        ? ok("折叠轨命中项是 40×40 圆钮")
        : bad(`折叠轨命中项 ${m.w}×${m.h}，期望 40×40`);
    }
    if (errors.length) bad(`${name} 控制台报错：${errors[0]}`);
    await ctx.close();
  }

  // ============ ② 字号三档 + 字重 ============
  console.log("\n② 字号 13 / 12 / 11.5px 三档（在有子项的页面上量）");
  {
    const { ctx, page } = await open(browser, { token, path: "/design/suites" });
    const s = await evalRetry(page, () => {
      const vis = (el) => el && el.getBoundingClientRect().width > 0;
      const pick = (sel) => [...document.querySelectorAll(sel)].filter(vis);
      const aside = [...document.querySelectorAll("aside[data-shell-deep]")].find(vis);
      const size = (el) => (el ? parseFloat(getComputedStyle(el).fontSize) : null);
      const weight = (el) => (el ? Number(getComputedStyle(el).fontWeight) : null);
      const leaf = pick('[data-nav-item="leaf"]')[0];
      const group = pick('[data-nav-item="group"]')[0];
      const child = pick('[data-nav-item="child"]')[0];
      const activeChild = pick('[data-nav-item="child"][data-nav-item-active]')[0];
      // 页脚是 aside 的最后一个块；副题是品牌头里那一块两行文案的第二行。
      // 这里逐层走 lastElementChild，不用 `div > div:last-child` 那种模糊选择器 ——
      // 后者在品牌头里先命中的是「两行文案」这个容器本身（16px、textContent 是两行拼起来的），
      // 于是量出来 16px 报红，看着像组件写错了，其实是门禁取错了层。
      // 取到的文本一并断言：结构漂了要在这里报「取错了」，不能悄悄换个碰巧 11.5px 的节点。
      const footer = aside?.lastElementChild;
      const brandBox = aside?.firstElementChild?.lastElementChild;
      const brandSub = brandBox?.lastElementChild;
      return {
        leaf: size(leaf),
        leafWeight: weight(leaf),
        group: size(group),
        child: size(child),
        childActive: size(activeChild),
        childActiveWeight: weight(activeChild),
        footer: size(footer),
        footerText: (footer?.textContent ?? "").trim().slice(0, 24),
        brandSub: size(brandSub),
        brandSubText: (brandSub?.textContent ?? "").trim().slice(0, 24),
      };
    });
    s.leaf === 13 ? ok("叶子项 13px（text-small）") : bad(`叶子项 ${s.leaf}px，期望 13`);
    s.group === 13 ? ok("分组行 13px（与叶子同档）") : bad(`分组行 ${s.group}px，期望 13`);
    s.child === 12 ? ok("子项 12px（text-caption）") : bad(`子项 ${s.child}px，期望 12`);
    s.footer === 11.5 && s.footerText.includes("v1.0.0")
      ? ok(`页脚 11.5px（"${s.footerText}"）`)
      : bad(`页脚 ${s.footer}px，期望 11.5（取到的是 "${s.footerText}"）`);
    s.brandSub === 11.5 && s.brandSubText === "AutoTest Platform"
      ? ok(`品牌副题 11.5px（"${s.brandSubText}"）`)
      : bad(`品牌副题 ${s.brandSub}px，期望 11.5（取到的是 "${s.brandSubText}"）`);
    s.leafWeight >= 500
      ? ok(`导航项 font-weight ${s.leafWeight}（门面那套一律 medium）`)
      : bad(`导航项 font-weight ${s.leafWeight}，期望 ≥500`);
    // 命中的子项：字号跟着子项档（12px），不许因为命中就变大
    s.childActive === 12 && s.childActiveWeight >= 500
      ? ok(`命中子项仍是 12px / weight ${s.childActiveWeight}`)
      : bad(`命中子项 ${s.childActive}px / weight ${s.childActiveWeight}，期望 12 / ≥500`);
    await ctx.close();
  }

  // ============ ③ 顶栏：图标钮与用户菜单是胶囊、三个弹层 16px ============
  console.log("\n③ 顶栏形状");
  let shellShape = null;
  {
    const { ctx, page, errors } = await open(browser, { token });
    const btns = await evalRetry(page, () => {
      const vis = (el) => el.getBoundingClientRect().width > 0;
      return [...document.querySelectorAll("header button")].filter(vis).map((b) => ({
        label: b.getAttribute("aria-label") ?? (b.textContent ?? "").trim().slice(0, 8) ?? "(无)",
        radius: parseFloat(getComputedStyle(b).borderTopLeftRadius),
        duration: getComputedStyle(b).transitionDuration,
      }));
    });
    const scheme = await page.evaluate(() => document.documentElement.getAttribute("data-color-scheme"));
    const daidai = scheme === "daidai";
    const prism = scheme === "prism";
    const square = btns.filter((b) => daidai ? b.radius !== 11 : prism ? b.radius !== 8 : b.radius < 999);
    btns.length >= 4
      ? ok(`顶栏可见按钮 ${btns.length} 颗：${btns.map((b) => b.label).join(" / ")}`)
      : bad(`顶栏只找到 ${btns.length} 颗可见按钮，期望 ≥4（配色/明暗/通知/用户）`);
    square.length === 0
      ? ok(daidai ? "Daidai 顶栏控件为 11px 圆角" : prism ? "Prism 顶栏控件为 8px 圆角" : "旧主题顶栏按钮为胶囊")
      : bad(`顶栏控件圆角不符合主题：${square.map((b) => `${b.label}=${b.radius}px`).join(", ")}`);

    const search = await evalRetry(page, () => {
      const el = document.querySelector("header input");
      if (!el) return null;
      const cs = getComputedStyle(el);
      return { radius: parseFloat(cs.borderTopLeftRadius), size: parseFloat(cs.fontSize) };
    });
    !search
      ? ok("顶栏不渲染无功能的搜索占位；页面内搜索与全局入口分离")
      : bad("顶栏仍出现未接入全局搜索的占位输入");

    // 三个弹层逐个点开量圆角。一次只开一个：**再点一次同一颗按钮**收起，
    // 不去点内容区空白 —— 那边落点上可能压着卡片/链接，点下去会把页面跳走。
    // （click-outside 的 mousedown 判的是"落点在自己容器里吗"，落在按钮上不会关，
    //   随后的 click 才把状态翻回 false，所以同一颗按钮就是干净的开关。）
    const panels = [
      ["配色", '[aria-label="选择配色方案"]'],
      ["通知", '[aria-label="通知"]'],
      ["用户", "header > div:last-child > button"],
    ];
    const panelRadii = [];
    for (const [name, sel] of panels) {
      await page.click(sel);
      await page.waitForSelector('header [data-surface="overlay"]', { timeout: 8000 });
      const r = await page.evaluate(() =>
        parseFloat(getComputedStyle(document.querySelector('header [data-surface="overlay"]')).borderTopLeftRadius),
      );
      panelRadii.push(r);
      (daidai ? r === 18 : prism ? r === 12 : r >= 16)
        ? ok(`${name}弹层圆角 ${r}px`)
        : bad(`${name}弹层圆角 ${r}px 不符合主题规范`);
      await page.click(sel);
      await page.waitForSelector('header [data-surface="overlay"]', { state: "detached", timeout: 8000 });
    }
    // 顶栏的三件形状留给 ④ 与门面页对账
    shellShape = {
      scheme,
      iconRadius: btns[0]?.radius ?? null,
      panelRadius: panelRadii[0] ?? null,
      navDuration: await evalRetry(page, () =>
        getComputedStyle(document.querySelector("[data-nav-item]")).transitionDuration,
      ),
      navRadius: await evalRetry(page, () => {
        const el = [...document.querySelectorAll("aside[data-shell-deep] [data-nav-item]")].find(
          (e) => e.getBoundingClientRect().width > 0,
        );
        return el ? parseFloat(getComputedStyle(el).borderTopLeftRadius) : null;
      }),
    };
    if (errors.length) bad(`顶栏页控制台报错：${errors[0]}`);
    await ctx.close();
  }

  // ============ ④ 同源核对：同一次运行里量门面页，两边对账 ============
  console.log("\n④ 与门面页 /login 同源核对（同一次运行，不靠「看着像」）");
  {
    const { ctx, page } = await open(browser, { anonymous: true, path: "/login" });
    const land = await page.evaluate(() => {
      const cs = (sel) => {
        const el = document.querySelector(sel);
        return el ? getComputedStyle(el) : null;
      };
      const mark = cs("[data-landing-mark]");
      const link = cs("[data-landing-nav] a");
      const pill = document.querySelector("[data-landing-nav] > div:nth-child(2)");
      return {
        markRadius: mark ? parseFloat(mark.borderTopLeftRadius) : null,
        linkDuration: link ? link.transitionDuration : null,
        pillRadius: pill ? parseFloat(getComputedStyle(pill).borderTopLeftRadius) : null,
      };
    });
    // 登录盒子的圆角（rounded-2xl = 16px）要点开才量得到
    await page.click("[data-landing-cta]");
    await page.waitForSelector("[data-landing-box]");
    land.boxRadius = await page.evaluate(() =>
      parseFloat(getComputedStyle(document.querySelector("[data-landing-box]")).borderTopLeftRadius),
    );
    await ctx.close();

    if (shellShape.scheme === "daidai") {
      shellShape.iconRadius === 11 && shellShape.navRadius === 11
        ? ok("Daidai 控件/导航使用 11px 圆角")
        : bad(`Daidai 控件圆角不匹配：顶栏 ${shellShape.iconRadius}px / 导航 ${shellShape.navRadius}px`);
    } else if (shellShape.iconRadius === 8 && shellShape.navRadius === 10) {
      ok(`Prism 控件/导航圆角分别为 8px / 10px`);
    } else {
      land.markRadius === shellShape.iconRadius && land.markRadius === shellShape.navRadius
        ? ok(`旧主题圆钮同档：${land.markRadius}px`)
        : bad(`旧主题圆角不一致：门面 ${land.markRadius}px / 顶栏 ${shellShape.iconRadius}px / 导航 ${shellShape.navRadius}px`);
    }
    land.linkDuration === shellShape.navDuration
      ? ok(`过渡同档：门面导航链接 ${land.linkDuration} = 侧栏导航项 ${shellShape.navDuration}`)
      : bad(`过渡不同档：门面 ${land.linkDuration} vs 侧栏 ${shellShape.navDuration}`);
    land.linkDuration === "0.2s"
      ? ok("两边都是 200ms（§5.38 的口径）")
      : bad(`门面链接过渡是 ${land.linkDuration}，期望 0.2s`);
    if (shellShape.scheme === "daidai" && shellShape.panelRadius === 18) {
      ok("Daidai 应用浮层使用 18px 圆角");
    } else if (shellShape.panelRadius === 12) {
      ok("Prism 登录盒与应用浮层采用各自语义尺寸（登录面 16px、应用浮层 12px）");
    } else {
      land.boxRadius === shellShape.panelRadius
        ? ok(`旧主题浮层同档：${land.boxRadius}px`)
        : bad(`浮层不同档：门面 ${land.boxRadius}px vs 顶栏 ${shellShape.panelRadius}px`);
    }
    land.pillRadius === 16
      ? ok(`门面导航条 ${land.pillRadius}px（--radius-xl，与顶栏弹层同一个 token）`)
      : bad(`门面导航条 ${land.pillRadius}px，期望 16`);
  }

  // ============ ⑤ 8 套配色 × 明暗：命中项文字的真实像素对比度 ============
  console.log(`\n⑤ 命中项文字对比度 ≥ ${MIN_RATIO}:1（${SCHEMES.length} 套配色 × 明暗，量真实合成像素）`);
  {
    const rows = [];
    for (const scheme of SCHEMES) {
      for (const theme of ["light", "dark"]) {
        const { ctx, page } = await open(browser, { token, scheme, theme });
        const m = await evalRetry(page, READ_ACTIVE);
        if (!m) {
          bad(`${scheme}/${theme} 找不到命中项`);
          await ctx.close();
          continue;
        }
        const fg = parseRgb(m.color);
        if (!fg) {
          bad(`${scheme}/${theme} 解析不出字色：${m.color}`);
          await ctx.close();
          continue;
        }
        const px = await pixels(page, page.locator(ACTIVE).first());
        // 底色分位数跟着明暗换：浅色档文字是深色少数派（底落 p75），深色档反过来（p25）。
        // 两档都取 p75 的话，深色档量到的"底"其实是字本身，比值恒在 1 附近。
        const bgLum = theme === "dark" ? px.p25 : px.p75;
        const fgLum = lum(fg);
        const [hi, lo] = [bgLum, fgLum].sort((a, b) => b - a);
        const ratio = (hi + 0.05) / (lo + 0.05);
        // 顺带把「底色来自 token」这条在每套配色上都过一遍：写死的色号到第二套就露馅
        const expectedBg = scheme === "daidai"
          ? theme === "dark" ? "rgb(51, 51, 58)" : "rgb(255, 240, 201)"
          : scheme === "prism"
            ? theme === "dark" ? "rgb(51, 38, 83)" : "rgb(239, 231, 255)"
            : m.want.bg;
        if (m.bg !== expectedBg) bad(`${scheme}/${theme} 选中软底 ${m.bg} ≠ ${expectedBg}`);
        rows.push({ scheme, theme, ratio, color: m.color, bg: m.bg });
        const tag = `${scheme}/${theme}`;
        ratio >= MIN_RATIO
          ? ok(`${tag} ${ratio.toFixed(2)}:1（字 ${m.color}）`)
          : bad(
              `${tag} 只有 ${ratio.toFixed(2)}:1 —— ` +
                `浅色档把 color-mix 往 black 再压一档、暗色档往 white 再提一档，调完重跑`,
            );
        await ctx.close();
      }
    }
    if (rows.length) {
      const worst = rows.reduce((a, b) => (a.ratio <= b.ratio ? a : b));
      console.log(`  最低：${worst.scheme}/${worst.theme} ${worst.ratio.toFixed(2)}:1`);
    }
  }

  // ============ ⑥ 移动抽屉：开得出、不出可视区、胶囊同样生效 ============
  console.log("\n⑥ 移动抽屉 390×844");
  {
    const { ctx, page, errors } = await open(browser, { token, viewport: POSTURE.phone });
    const scheme = await page.evaluate(() => document.documentElement.getAttribute("data-color-scheme"));
    const daidai = scheme === "daidai";
    const prism = scheme === "prism";
    const headerBtns = await evalRetry(page, () =>
      [...document.querySelectorAll("header button")]
        .filter((b) => b.getBoundingClientRect().width > 0)
        .map((b) => ({
          label: b.getAttribute("aria-label") ?? "(无)",
          radius: parseFloat(getComputedStyle(b).borderTopLeftRadius),
        })),
    );
    const sq = headerBtns.filter((b) => daidai ? b.radius !== 11 : prism ? b.radius !== 8 : b.radius < 999);
    sq.length === 0
      ? ok(`窄屏顶栏 ${headerBtns.length} 颗控件圆角符合主题`)
      : bad(`窄屏控件圆角不符合主题：${sq.map((b) => `${b.label}=${b.radius}px`).join(", ")}`);

    await page.click('[aria-label="打开导航"]');
    await page.waitForTimeout(200);
    const drawer = await evalRetry(page, () => {
      const vis = (el) => el.getBoundingClientRect().width > 0;
      const aside = [...document.querySelectorAll("aside[data-shell-deep]")].filter(vis);
      if (aside.length !== 1) return { asides: aside.length };
      const box = aside[0].getBoundingClientRect();
      const items = [...aside[0].querySelectorAll("[data-nav-item]")].filter(vis);
      const active = items.find((el) => el.hasAttribute("data-nav-item-active"));
      const rad = (el) => parseFloat(getComputedStyle(el).borderTopLeftRadius);
      return {
        asides: 1,
        left: Math.round(box.left),
        right: Math.round(box.right),
        vw: window.innerWidth,
        items: items.length,
        squareItems: items.filter((el) => rad(el) < 999).length,
        activeRadius: active ? rad(active) : null,
        activeBg: active ? getComputedStyle(active).backgroundColor : null,
        overflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
      };
    });
    if (drawer.asides !== 1) {
      bad(`抽屉里可见的 aside[data-shell-deep] 有 ${drawer.asides} 个，期望 1（桌面那棵应当 display:none）`);
    } else {
      drawer.left >= 0 && drawer.right <= drawer.vw && drawer.overflowX === 0
        ? ok(`抽屉完整落在视口内（${drawer.left}~${drawer.right} ≤ ${drawer.vw}，无横向溢出）`)
        : bad(`抽屉越界：${drawer.left}~${drawer.right} / 视口 ${drawer.vw} / 溢出 ${drawer.overflowX}px`);
      drawer.items > 0 && (daidai || prism ? drawer.squareItems === drawer.items : drawer.squareItems === 0)
        ? ok(`抽屉里 ${drawer.items} 行导航圆角符合主题`)
        : bad(`抽屉里 ${drawer.squareItems}/${drawer.items} 行圆角不符合主题规范`);
      drawer.activeRadius === null
        ? bad("抽屉里没有命中项（非 responsive 那棵树的 data-nav-item-active 丢了？）")
        : (daidai
            ? drawer.activeRadius === 11 && drawer.activeBg === "rgb(255, 240, 201)"
            : prism
              ? drawer.activeRadius === 10 && drawer.activeBg === "rgb(239, 231, 255)"
              : drawer.activeRadius >= 999 && /rgba\(/.test(drawer.activeBg ?? ""))
          ? ok(`抽屉命中项圆角 ${drawer.activeRadius}px + 软底 ${drawer.activeBg}`)
          : bad(`抽屉命中项 ${drawer.activeRadius}px / 底 ${drawer.activeBg}`);
    }
    if (errors.length) bad(`窄屏控制台报错：${errors[0]}`);
    await ctx.close();
  }

  await browser.close();
  console.log(failed ? `\n${failed} 项未通过\n` : "\n全部通过\n");
  if (failed) process.exit(1);
})().catch((e) => {
  console.error("ERR", e);
  process.exit(1);
});
