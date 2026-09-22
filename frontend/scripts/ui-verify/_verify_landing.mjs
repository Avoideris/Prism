/**
 * 门面页（`/login`）门禁。
 *
 * 取代 `_verify_login_stage.mjs`（那支验的是已删除的 three.js 立方体：六面 pytest 用法、
 * WebGL / CSS 3D 两档降级、8 套配色两两不同帧）。这一版的门面是**一块固定的浅色板 +
 * 全屏背景视频**，判据整个换了一套，尤其是第 ③ 节 —— 那才是这个设计真正的风险点。
 *
 * ## ③ 为什么要量真实像素
 * 字压在一段循环播放的视频上。视频某一帧亮、某一帧暗，字的对比度**随时间变化**，
 * 靠看一张截图完全验不出来。所以这里：
 *   1. 把 `video.currentTime` 定到若干个时刻；
 *   2. 每个时刻用 playwright 截 hero 那块；
 *   3. 把截图当 **data: URL** 塞回页面里 `drawImage` + `getImageData` 量亮度。
 * 走截图这一步不是绕路：要量的是「视频帧 + 遮罩 + 文字」**合成之后**的那些像素，
 * 直接 `drawImage(video)` 拿到的是合成前的裸视频帧，量它证明不了字读不读得出。
 * （素材本地化之前还多一层理由：跨域 `<video>` 会污染 canvas 让 `getImageData` 抛
 * SecurityError。视频现在同源，那层理由没了，但上面那条仍然成立。）
 * 于是量到的是**浏览器真的画出来的那些像素**，不是我把 CSS 渐变公式在 Node 里重算一遍
 * （那种"自己算自己"的断言证明不了任何事）。
 *
 * ## ⑨ 为什么 ③ 的 `videoReady` 不够
 * ③ 断 readyState≥2，本来就会在"视频没画面"时红——但它**红的时机取决于跑门禁那天的
 * 网络**。素材原先挂在 CloudFront 外链上：8/22 那天连得上，绿；此后浏览器直连恒
 * `ERR_CONNECTION_CLOSED`，门面右侧长期空白，而没人再跑这支门禁，于是"绿过"成了
 * 唯一留下的记录。⑨ 换成不取决于网络的判据：**abort 掉所有非 localhost 请求**，
 * 视频仍必须解码。素材在 `public/` 里就恒绿，改回任何外链当场红。
 *
 * ## ⑤ 两条方向相反的断言
 * 老门禁要的是"8 套配色画出 8 张不同的帧"（证明颜色来自 token 没写死）。这一版分成两半：
 *   - **配色（8 套）与材质（solid/glass）轴：必须画出完全相同的一帧。** 门面不吃这两维，
 *     这条钉住的是"别有人好心把 `bg-background` 之类的 token 摸回这一页"。
 *   - **明暗轴：必须画出不同的帧。** 门面吃这一维（导航上那个开关是真的），
 *     这条钉住的是"开关不许是装饰"——两档画面一样就说明 `dark:` 变体没生效。
 * 两条一起才有意义：只留前一条会把真做出来的深色档当成偏移，只留后一条会漏掉 token 回流。
 *
 * ## ⑧ 开关按下去真的换档
 * ⑤ 是从 `localStorage` 种子进去的两档；⑧ 验的是**点击**那条路径：点一下 → `html.dark`
 * 翻面 + 画面变 + `localStorage.theme` 落库 + 刷新后仍是新档（不落库的开关刷一下就回去了）。
 *
 * 先起 `npm run dev`（3066），再 `node _verify_landing.mjs`。
 */
import { chromium } from "playwright-core";
import { seedScript } from "./_auth.mjs";

const URL = "http://localhost:3066/login";
const SCHEMES = ["art-design", "antd-pro", "indigo", "emerald", "coral", "ink", "corporate", "frost"];

/** 本仓自己的次级文字阈值，与 `_verify_contrast.mjs` 的 `MIN_RATIO` 同一个数。 */
const MIN_RATIO = 4.5;

/** 视频采样时刻（秒）。第 0 秒 + 几个散点，覆盖亮暗不同的帧。 */
const SAMPLE_TIMES = [0, 1.5, 3.2, 5.7, 8.4];

/**
 * 每档明暗下必须钉住的色号。
 *
 * 浅色档：参照稿原色号 → 本仓实际用的色号。左边那两个蓝/灰在 `#f0f0ee` 上分别只有
 * 2.22 / 3.22:1（白字压 blue-500 是 3.68:1），全部低于 4.5。
 * 蓝字落在 **blue-700**（5.87:1）而不是刚过线的 blue-600（4.53:1，只剩 0.03 余量）：
 * 徽标条是 11.5px、全页最小的字，余量该更宽不该更窄。曾试过加厚遮罩来给 blue-600
 * 挣余量 —— 第 ③ 节量出来三个数字一点没变，因为 hero 那块背景已经等于纯底色了，
 * 4.53 是色号自己的上限。
 *
 * 深色档：参照稿压根没有深色档（那份稿子只有浅色），所以右边这一列不是"偏离"而是
 * 新算的：压 `#101011` 底，gray-400 **7.49:1**、blue-400 **7.48:1**、gray-50 **18.2:1**。
 * 这一列同样是"别改回去"——把深色档的正文摸成 gray-500 就掉到 3.9:1。
 */
const PALETTE = {
  light: [
    { sel: "[data-landing-subtext]", name: "副文案", note: "参照稿 gray-400 只有 2.22:1", want: "rgb(75, 85, 99)" },
    { sel: "[data-landing-badge]", name: "徽标条", note: "参照稿 blue-500 只有 3.22:1", want: "rgb(29, 78, 216)" },
    { sel: "[data-landing-headline]", name: "标题", note: "参照稿 gray-900", want: "rgb(17, 24, 39)" },
    { sel: "[data-landing-cta]", name: "CTA 文字", note: "填充态 bg-blue-600 上白字 5.17:1（参照稿 rgba(0,132,255,0.8) 只有 3.68:1）", want: "rgb(255, 255, 255)" },
  ],
  dark: [
    { sel: "[data-landing-subtext]", name: "副文案", note: "gray-400 压 #101011 = 7.49:1", want: "rgb(156, 163, 175)" },
    { sel: "[data-landing-badge]", name: "徽标条", note: "blue-400 压 #101011 = 7.48:1", want: "rgb(96, 165, 250)" },
    { sel: "[data-landing-headline]", name: "标题", note: "gray-50 压 #101011 = 18.2:1", want: "rgb(249, 250, 251)" },
    { sel: "[data-landing-cta]", name: "CTA 文字", note: "填充态 bg-blue-600 上白字 5.17:1", want: "rgb(255, 255, 255)" },
  ],
};

/** hero 里必须逐条量对比度的文字块。 */
const TEXT_BLOCKS = [
  { sel: "[data-landing-headline]", name: "标题" },
  { sel: "[data-landing-subtext]", name: "副文案" },
  { sel: "[data-landing-badge]", name: "徽标条" },
];

/** 登录盒子里必须逐条量对比度的文字块（11.5px 那两条是盒子里最小的字）。 */
const BOX_TEXT_BLOCKS = [
  { sel: "[data-landing-box-title]", name: "标题" },
  { sel: "[data-landing-box-hint]", name: "说明" },
  { sel: "[data-landing-box-label]", name: "字段标签" },
];

let failed = 0;
const ok = (m) => console.log("  ✓ " + m);
const bad = (m) => {
  console.log("  ✗ " + m);
  failed += 1;
};

/** WCAG 相对亮度 / 对比度。与 `_verify_contrast.mjs` 同一套公式。 */
function lum([r, g, b]) {
  const f = (v) => {
    v /= 255;
    return v <= 0.04045 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
  };
  return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
}
function contrast(a, b) {
  const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p);
  return (x + 0.05) / (y + 0.05);
}
const rgb = (s) => (s.match(/\d+/g) ?? []).slice(0, 3).map(Number);

async function open(browser, { scheme = "art-design", theme = "light", material = "solid", reduced = true, viewport, seedTheme = true } = {}) {
  const ctx = await browser.newContext({
    viewport: viewport ?? { width: 1440, height: 900 },
    colorScheme: theme === "dark" ? "dark" : "light",
    ...(reduced ? { reducedMotion: "reduce" } : {}),
  });
  // 登录页必须匿名：localStorage 里有 token 就会自己 replace 到 /dashboard
  //
  // `seedTheme: false` 是给 ⑧ 用的：`addInitScript` 在**每次导航**（含 reload）前都会跑，
  // 种子里写着 theme 的话，刷新时它会把 localStorage 又按回种子那一档 —— 于是"刷新后
  // 还是深色档吗"这条量的是我自己的种子脚本，不是页面的持久化。不种 theme 时初始档由
  // 上面 `colorScheme` 给的系统偏好决定，点击写进去的值才是唯一的持久化来源。
  await ctx.addInitScript(seedScript({ anonymous: true, theme: seedTheme ? theme : undefined, material, scheme }));
  const page = await ctx.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message.slice(0, 200)));
  page.on("console", (m) => {
    if (m.type() === "error") errors.push(m.text().slice(0, 200));
  });
  await page.goto(URL, { waitUntil: "domcontentloaded", timeout: 60000 });
  await page.waitForSelector("[data-landing-cta]", { timeout: 60000 });
  return { ctx, page, errors };
}

/** 视频真的解码出画面了没有。没有的话第 ③ 节就是空验，得说出来而不是当通过。 */
async function videoReady(page) {
  return page.evaluate(async () => {
    const v = document.querySelector("[data-landing-video]");
    if (!v) return { found: false };
    // 等到有帧可画（HAVE_CURRENT_DATA），最多 15s
    const t0 = Date.now();
    while (v.readyState < 2 && Date.now() - t0 < 15000) {
      await new Promise((r) => setTimeout(r, 200));
    }
    return { found: true, readyState: v.readyState, w: v.videoWidth, duration: v.duration };
  });
}

/**
 * 跨负载比帧（④⑤）之前的落稳等待。videoReady 只保证"有帧可画"，不保证这一拍画上去的
 * 是视频第 0 帧还是 poster，也不保证 Fustat/Inter 两个异步字体已经到齐 —— 这三个来源
 * 在同一次加载里 1.5s 后必然收敛（④ 的 a==b 验的是这个），但 ⑤ 拿**不同加载**的字节比，
 * 早一拍截图就吃到海报/缺字体的中间态：玻璃档红过一次，重跑又绿，根因就是这个窗口。
 * 等到 fonts.ready + 固定一拍再截，把窗口关死。不断言页面行为，只是量之前等它落稳。
 */
async function settle(page) {
  await page.evaluate(() => document.fonts.ready);
  await page.waitForTimeout(500);
}

/** 把视频定到某个时刻，等 seek 落地。 */
async function seek(page, t) {
  await page.evaluate(async (time) => {
    const v = document.querySelector("[data-landing-video]");
    if (!v || !Number.isFinite(v.duration)) return;
    await new Promise((res) => {
      const done = () => res();
      v.addEventListener("seeked", done, { once: true });
      v.currentTime = Math.min(time, Math.max(0, v.duration - 0.1));
      setTimeout(done, 2000);
    });
  }, t);
  await page.waitForTimeout(120); // 让合成器把新帧刷上去
}

/**
 * 量一个元素矩形内**真实渲染像素**的亮度分布。
 * 截图 → data: URL → 页面内 canvas 解码（绕开跨域视频对 canvas 的污染）。
 * 返回分位数：文字在这个矩形里总是少数派，所以背景在浅色档落在高分位（p75）、
 * 在深色档落在低分位（p25）—— 取哪一个由调用方按明暗档决定。
 */
async function pixels(page, selector) {
  const buf = await page.locator(selector).screenshot();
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
    return { n: lums.length, p10: q(0.1), p25: q(0.25), p50: q(0.5), p75: q(0.75), p95: q(0.95) };
  }, url);
}

(async () => {
  const browser = await chromium.launch();

  // ============ ① 结构：参照稿的那几件东西都在 ============
  console.log("\n① 结构与文案");
  {
    const { ctx, page, errors } = await open(browser);
    const s = await page.evaluate(() => {
      const q = (x) => document.querySelector(x);
      const hero = q("[data-landing-hero]");
      return {
        video: !!q("[data-landing-video]"),
        videoAttrs: (() => {
          const v = q("[data-landing-video]");
          return v ? { autoplay: v.autoplay, muted: v.muted, loop: v.loop, playsInline: v.playsInline } : null;
        })(),
        scrim: !!q("[data-landing-scrim]"),
        navLinks: [...document.querySelectorAll("[data-landing-nav] a")].map((a) => a.textContent.trim()),
        // 只数品牌标记自己的 path：导航里现在还有明暗开关那两个 lucide 图标
        // （各由好几条 path/circle/line 拼成），按 `[data-landing-nav] svg path` 数会得到 10
        logoPaths: document.querySelectorAll("[data-landing-mark] svg path").length,
        badge: q("[data-landing-badge]")?.textContent.trim() ?? "",
        headline: q("[data-landing-headline]")?.textContent.trim() ?? "",
        subtext: q("[data-landing-subtext]")?.textContent.trim() ?? "",
        cta: q("[data-landing-cta]")?.textContent.trim() ?? "",
        heroWidth: hero ? Math.round(hero.getBoundingClientRect().width) : 0,
        // 明暗开关：这一版**要有**（上一版没有，因为那时整页是写死的浅色板，
        // 开关点下去什么都不会变，那种开关本身就是假的）。§⑧ 会点它验真。
        themeToggle: document.querySelectorAll("[data-landing-theme-toggle]").length,
        toggleLabel: document.querySelector("[data-landing-theme-toggle]")?.getAttribute("aria-label") ?? "",
        // 盒子默认关着：参照稿的静止版式不该被表单撑变形
        boxAtRest: document.querySelectorAll("[data-landing-box]").length,
        scrollX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
        scrollY: document.documentElement.scrollHeight - document.documentElement.clientHeight,
      };
    });

    if (s.video && s.scrim) ok("背景视频 + 浅色遮罩都在位");
    else bad(`缺件：video=${s.video} scrim=${s.scrim}`);
    const va = s.videoAttrs ?? {};
    if (va.autoplay && va.muted && va.loop && va.playsInline) ok("视频 autoplay/muted/loop/playsInline 四项齐");
    else bad(`视频属性不全：${JSON.stringify(va)}`);
    if (s.navLinks.length === 4) ok(`导航四条：${s.navLinks.join(" / ")}`);
    else bad(`导航 ${s.navLinks.length} 条，期望 4：${s.navLinks.join(" / ")}`);
    if (s.logoPaths === 1) ok("品牌标记是单路径 SVG");
    else bad(`品牌标记 path ${s.logoPaths} 条，期望 1`);
    // hero 固定 max-w-xl = 576px
    if (s.heroWidth === 576) ok("hero 列宽 576px（max-w-xl）");
    else bad(`hero 列宽 ${s.heroWidth}px，期望 576`);
    if (s.themeToggle === 1 && s.toggleLabel.includes("明暗")) ok(`明暗开关在位（aria-label：${s.toggleLabel}）`);
    else bad(`明暗开关 ${s.themeToggle} 个 / aria-label "${s.toggleLabel}"，期望 1 个且标签说明是切明暗`);
    if (s.boxAtRest === 0) ok("登录盒子默认关着（静止版式与参照稿一致）");
    else bad("登录盒子一进来就是开的，静止版式被撑变形了");
    if (s.scrollX === 0 && s.scrollY === 0) ok("不滚动（min-h-screen + overflow-hidden）");
    else bad(`出现滚动：x=${s.scrollX} y=${s.scrollY}`);

    // 文案：说的必须是执行链路里真有的事，且不许有口号
    const copy = [s.badge, s.headline, s.subtext, s.cta].join(" ");
    if (copy.includes("pytest 测试项")) ok("标题写明用例编译成 pytest 测试项");
    else bad(`文案里没有「pytest 测试项」：${copy.slice(0, 160)}`);
    if (copy.includes("Allure")) ok("副文案写明报告归档为 Allure");
    else bad("文案里没提 Allure");
    const BANNED = ["测试即代码", "断言即契约", "夹具", "-n auto", "xdist", "conftest", "fixture", "一站式"];
    const hit = BANNED.filter((w) => copy.includes(w));
    if (!hit.length) ok("没有口号 / 平台没有的 pytest 用法");
    else bad(`出现了不该有的措辞：${hit.join(", ")}`);
    // 徽标条上两个数字必须是真数字（防有人手写成 "20+"）
    const nums = s.badge.match(/\d+\+?/g) ?? [];
    if (nums.length === 2 && nums.every((n) => /^\d+$/.test(n))) ok(`徽标条两个数字有出处：${nums.join(" / ")}`);
    else bad(`徽标条数字不对（约数没有出处）：${s.badge}`);
    if (!errors.length) ok("控制台无错误");
    else bad(`控制台有错误：${errors.join(" | ")}`);
    await ctx.close();
  }

  // ============ ② 色号：明暗两档各自那几个决定还在 ============
  console.log("\n② 色号（浅色档：参照稿三个色号低于 4.5:1，各往深一档；深色档：另算一套）");
  for (const theme of ["light", "dark"]) {
    const { ctx, page } = await open(browser, { theme });
    for (const p of PALETTE[theme]) {
      const got = await page.evaluate(
        (sel) => getComputedStyle(document.querySelector(sel)).color,
        p.sel,
      );
      if (got.replace(/\s+/g, " ") === p.want) ok(`${theme} ${p.name} = ${p.want}（${p.note}）`);
      else bad(`${theme} ${p.name} 期望 ${p.want}，实际 ${got}（${p.note}，改回去会掉到 4.5 以下）`);
    }
    await ctx.close();
  }

  // ============ ③ 真实像素对比度：视频任意一帧下、明暗两档字都读得出 ============
  console.log(`\n③ 对比度 ≥ ${MIN_RATIO}:1（明暗 × 视频 ${SAMPLE_TIMES.length} 个时刻，量真实渲染像素）`);
  for (const theme of ["light", "dark"]) {
    const { ctx, page } = await open(browser, { theme, reduced: true });
    const vr = await videoReady(page);
    if (!vr.found) bad("找不到 video 元素");
    else if (vr.readyState < 2) {
      bad(`${theme} 档视频没解码出画面（readyState=${vr.readyState}）——这一节等于空验，不算通过。素材在 public/landing/ 下，先看 ⑨ 那两个文件取不取得到`);
    } else {
      ok(`${theme} 档视频已解码（${vr.w}px 宽，时长 ${vr.duration?.toFixed(1)}s）`);
      const fg = {};
      for (const b of TEXT_BLOCKS) {
        fg[b.sel] = rgb(
          await page.evaluate((sel) => getComputedStyle(document.querySelector(sel)).color, b.sel),
        );
      }
      const worst = {};
      /**
       * seek 到底生效了没有 —— 用**整页**截图比，不能用 hero 那块比。
       *
       * 第一版拿 hero 裁图的 base64 前缀比，报"5 个采样点只有 2 种画面"。那是我这条检查
       * 写错了，不是 seek 坏了：hero 那块的遮罩事实上已经不透明，视频换帧本来就不该让它
       * 变——而"hero 不随视频变"恰恰是这个设计想要的结果，拿它当失败判据是把极性搞反了。
       * 视频真正露出来的地方在右上方，所以改比整页。
       */
      const seen = new Map();
      for (const t of SAMPLE_TIMES) {
        await seek(page, t);
        seen.set(t, (await page.screenshot()).toString("base64"));
        for (const b of TEXT_BLOCKS) {
          const px = await pixels(page, b.sel);
          /**
           * 背景亮度取哪个分位数**要跟着明暗档换**：浅色档里文字是深色少数派，
           * 背景落在 p75；深色档反过来，文字是亮的少数派，背景落在 p25。
           * 两档都取 p75 的话，深色档量到的"背景"其实是文字本身，比值恒等于 1 附近
           * —— 那会把一个真实的对比度问题读成"没过阈值"，或者更糟：读成通过。
           */
          const bgLum = theme === "dark" ? px.p25 : px.p75;
          const fgLum = lum(fg[b.sel]);
          const [hi, lo] = [bgLum, fgLum].sort((a, c) => c - a);
          const ratio = (hi + 0.05) / (lo + 0.05);
          const prev = worst[b.name];
          if (!prev || ratio < prev.ratio) worst[b.name] = { ratio, t, bgLum };
        }
      }
      const distinct = new Set(seen.values()).size;
      if (distinct === SAMPLE_TIMES.length) ok(`${theme} 档 ${distinct} 个采样点整页画面两两不同（seek 真的生效了）`);
      else bad(`${theme} 档 ${SAMPLE_TIMES.length} 个采样点只画出 ${distinct} 种整页画面 —— seek 静默失效，这一节等于只量了一帧`);

      for (const [name, w] of Object.entries(worst)) {
        const r = w.ratio.toFixed(2);
        if (w.ratio >= MIN_RATIO) ok(`${theme} 档 ${name} 最差帧 ${r}:1（t=${w.t}s）`);
        else bad(`${theme} 档 ${name} 最差帧只有 ${r}:1（t=${w.t}s）—— 遮罩不够厚，字压在视频亮/暗帧上读不出`);
      }
    }
    await ctx.close();
  }

  // ============ ④ reduced-motion：视频停在第一帧 ============
  console.log("\n④ reduced-motion 视频静止");
  const frames = new Map();
  for (const theme of ["light", "dark"]) {
    const { ctx, page } = await open(browser, { theme, reduced: true });
    await videoReady(page);
    await settle(page);
    const a = await page.screenshot();
    await page.waitForTimeout(1500);
    const b = await page.screenshot();
    if (Buffer.compare(a, b) === 0) ok(`${theme} 档间隔 1.5s 两帧逐字节相同 —— 视频真的暂停了`);
    else bad(`${theme} 档画面仍在变化，reduced-motion 下视频没暂停`);
    const paused = await page.evaluate(() => {
      const v = document.querySelector("[data-landing-video]");
      return { paused: v?.paused, t: v?.currentTime };
    });
    if (paused.paused && paused.t === 0) ok(`${theme} 档 video.paused=true 且停在第 0 帧`);
    else bad(`${theme} 档视频状态 paused=${paused.paused} currentTime=${paused.t}`);
    frames.set(`art-design/${theme}`, a);
    await ctx.close();
  }

  // ============ ⑤ 配色/材质轴必须同帧，明暗轴必须不同帧 ============
  console.log("\n⑤ 门面吃明暗、不吃配色与材质");
  {
    const base = frames.get("art-design/light");
    const darkBase = frames.get("art-design/dark");
    const diff = [];
    for (const scheme of SCHEMES) {
      const { ctx, page } = await open(browser, { scheme, theme: "light" });
      await videoReady(page);
      await settle(page);
      const shot = await page.screenshot();
      if (Buffer.compare(shot, base) !== 0) diff.push(scheme);
      await ctx.close();
    }
    /**
     * **材质**这一档是补进来的：`_shoot_glass.mjs` 拍的 `login-*-glass.png` 与
     * `login-*-solid.png` 字节不同，一眼看着像"玻璃漏进门面了"。实际是那支脚本不锁
     * reduced-motion、视频还在放，两张截的是不同帧（锁住动效后两档逐字节相同，
     * 且页面上没有任何元素带 backdrop-filter）。既然这个歧义出现过一次，就把材质轴
     * 纳进来钉住——原先 ⑤ 只变 scheme 与 theme，material 一直写死 solid。
     *
     * 注意 glass 档要和**同一个明暗档**的基准比，不能都跟浅色基准比：明暗现在是真的
     * 会变画面的一维了。
     */
    for (const [theme, material] of [
      ["light", "glass"],
      ["dark", "glass"],
    ]) {
      const { ctx, page } = await open(browser, { scheme: "art-design", theme, material });
      await videoReady(page);
      await settle(page);
      const shot = await page.screenshot();
      if (Buffer.compare(shot, theme === "dark" ? darkBase : base) !== 0) {
        diff.push(`art-design/${theme}/${material}`);
      }
      await ctx.close();
    }
    if (!diff.length) ok(`${SCHEMES.length} 套配色 + 玻璃档画面全部一致（没有主题 token 漏进这一页）`);
    else bad(`这些档画出了不同的帧（有主题 token 漏进门面？）：${diff.join(", ")}`);

    // 反过来：明暗两档必须不同帧，否则那个开关是装饰
    if (Buffer.compare(base, darkBase) !== 0) ok("明暗两档画出不同的帧（开关不是装饰）");
    else bad("明暗两档画出同一帧 —— dark: 变体没生效，导航上那个开关是假的");
  }

  // ============ ⑥ 登录盒子：唤出、模态语义、关得掉 ============
  console.log("\n⑥ 登录盒子");
  {
    const { ctx, page, errors } = await open(browser, { reduced: true });
    await page.click("[data-landing-cta]");
    await page.waitForSelector("[data-landing-box]", { timeout: 5000 });
    const st = await page.evaluate(() => {
      const box = document.querySelector("[data-landing-box]");
      const r = box.getBoundingClientRect();
      const titleId = box.getAttribute("aria-labelledby");
      return {
        inputs: document.querySelectorAll("[data-landing-form] input").length,
        labels: document.querySelectorAll("[data-landing-form] label[for]").length,
        focused: document.activeElement?.id ?? null,
        role: box.getAttribute("role"),
        modal: box.getAttribute("aria-modal"),
        // aria-labelledby 必须真的指到一个存在的节点，指空了等于没标题
        titled: !!titleId && !!document.getElementById(titleId)?.textContent?.trim(),
        backdrop: !!document.querySelector("[data-landing-box-backdrop]"),
        // 居中：盒子中心与视口中心相差不超过 1px
        offCenterX: Math.abs((r.left + r.right) / 2 - window.innerWidth / 2),
        offCenterY: Math.abs((r.top + r.bottom) / 2 - window.innerHeight / 2),
        // 盒子压在 hero 之上（hero 那层是 z-10）
        boxZ: Number(getComputedStyle(document.querySelector("[data-landing-box-backdrop]")).zIndex),
        // 盒子必须是不透明实色，不靠遮罩也读得出（且这一页禁玻璃）
        boxBg: getComputedStyle(box).backgroundColor,
        blur: [...document.querySelectorAll("[data-landing-box] *, [data-landing-box]")].filter(
          (el) => (getComputedStyle(el).backdropFilter ?? "none") !== "none",
        ).length,
      };
    });
    if (st.inputs === 2) ok("CTA 唤出盒子，用户名 + 密码两个输入框");
    else bad(`盒子里有 ${st.inputs} 个输入框，期望 2`);
    if (st.labels === 2) ok("两个输入框各有 label[for]（不靠 placeholder 当标签）");
    else bad(`只有 ${st.labels} 个 label[for]，期望 2`);
    if (st.focused === "landing-username") ok("焦点自动落在用户名框（点完不用再点一次）");
    else bad(`焦点在 ${st.focused ?? "(body)"}，期望 landing-username`);
    if (st.role === "dialog" && st.modal === "true" && st.titled) ok("模态语义齐（role=dialog / aria-modal / aria-labelledby 指到真标题）");
    else bad(`模态语义不全：role=${st.role} aria-modal=${st.modal} 标题可达=${st.titled}`);
    if (st.backdrop && st.boxZ >= 20) ok(`盒子浮在版式之上（遮罩 z-index=${st.boxZ}）`);
    else bad(`盒子没浮起来：backdrop=${st.backdrop} z-index=${st.boxZ}`);
    if (st.offCenterX <= 1 && st.offCenterY <= 1) ok("盒子居中（偏移 ≤1px）");
    else bad(`盒子没居中：横偏 ${st.offCenterX.toFixed(1)}px 纵偏 ${st.offCenterY.toFixed(1)}px`);
    if (st.blur === 0 && /^rgb\(/.test(st.boxBg)) ok(`盒子是不透明实色 ${st.boxBg}（这一页禁玻璃）`);
    else bad(`盒子不是实色或带磨砂：bg=${st.boxBg} backdrop-filter 元素 ${st.blur} 个`);

    // Esc 关掉，且焦点还给 CTA（键盘用户不该掉回 body）
    await page.keyboard.press("Escape");
    await page.waitForTimeout(120);
    const afterEsc = await page.evaluate(() => ({
      box: document.querySelectorAll("[data-landing-box]").length,
      focused: document.activeElement?.getAttribute("data-landing-cta") !== null,
    }));
    if (afterEsc.box === 0) ok("Esc 关掉盒子");
    else bad("Esc 没关掉盒子");
    if (afterEsc.focused) ok("关闭后焦点回到 CTA");
    else bad("关闭后焦点没回到 CTA");

    // 点遮罩也要能关
    await page.click("[data-landing-cta]");
    await page.waitForSelector("[data-landing-box]");
    await page.mouse.click(page.viewportSize().width - 12, 12); // 右上角，肯定在遮罩上
    await page.waitForTimeout(120);
    if ((await page.locator("[data-landing-box]").count()) === 0) ok("点遮罩关掉盒子");
    else bad("点遮罩没关掉盒子");

    // 导航链接也要能唤出盒子，并把落点记下（落点在 state 里，这里只验盒子出来了）
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.waitForSelector("[data-landing-cta]");
    await page.click("[data-landing-nav] a:first-child");
    const viaNav = await page.locator("[data-landing-form]").count();
    if (viaNav === 1) ok("点导航链接同样唤出盒子（不是跳走再被守卫弹回）");
    else bad("点导航链接没唤出盒子");
    const url = page.url();
    if (url.endsWith("/login")) ok("仍停在 /login（链接被 preventDefault 接住）");
    else bad(`导航链接把页面跳走了：${url}`);
    await ctx.close();
    if (errors.length) bad(`控制台有错误：${errors[0]}`);

    /**
     * 盒子里的字也逐档量真实像素。盒子底是不透明实色（不压视频），理论值算得出来，
     * 但这里仍走 `pixels()`：算出来的数只能证明我的算术，量出来的才证明浏览器画成了什么。
     * 11.5px 的标签与说明是盒子里最小的字，两档都必须过 4.5:1。
     */
    for (const theme of ["light", "dark"]) {
      const { ctx: c2, page: p2 } = await open(browser, { theme, reduced: true });
      await p2.click("[data-landing-cta]");
      await p2.waitForSelector("[data-landing-box]");
      for (const b of BOX_TEXT_BLOCKS) {
        const color = rgb(
          await p2.evaluate((sel) => getComputedStyle(document.querySelector(sel)).color, b.sel),
        );
        const px = await pixels(p2, b.sel);
        const bg = theme === "dark" ? px.p25 : px.p75;
        const ratio = (Math.max(bg, lum(color)) + 0.05) / (Math.min(bg, lum(color)) + 0.05);
        if (ratio >= MIN_RATIO) ok(`盒子 ${theme} 档 ${b.name} ${ratio.toFixed(2)}:1`);
        else bad(`盒子 ${theme} 档 ${b.name} 只有 ${ratio.toFixed(2)}:1`);
      }
      await c2.close();
    }
  }

  // ============ ⑦ 窄屏：胶囊导航、hero、登录盒子都不溢出，且字仍读得出 ============
  console.log("\n⑦ 窄屏 390×844");
  {
    const { ctx, page } = await open(browser, { viewport: { width: 390, height: 844 } });
    const s = await page.evaluate(() => {
      const nav = document.querySelector("[data-landing-nav] > div:nth-child(2)");
      const hero = document.querySelector("[data-landing-hero]");
      const r = (el) => el.getBoundingClientRect();
      return {
        navRight: Math.round(r(nav).right),
        navLeft: Math.round(r(nav).left),
        heroRight: Math.round(r(hero).right),
        vw: window.innerWidth,
        overflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
      };
    });
    if (s.overflowX === 0) ok("没有横向溢出");
    else bad(`横向溢出 ${s.overflowX}px`);
    // 量胶囊本身而不是 <nav>：nav 是块级的，右缘天然等于视口宽，那个数验不出东西
    if (s.navRight <= s.vw && s.navLeft >= 0 && s.heroRight <= s.vw)
      ok(`导航胶囊与 hero 都在视口内（胶囊 ${s.navLeft}~${s.navRight} / hero 右缘 ${s.heroRight} ≤ ${s.vw}）`);
    else bad(`超出视口：胶囊 ${s.navLeft}~${s.navRight}, hero 右缘 ${s.heroRight}, 视口 ${s.vw}`);

    // 登录盒子在窄屏也得装得下：max-w-sm(384) > 390-32，靠 w-full 收窄，不能横向溢出
    await page.click("[data-landing-cta]");
    await page.waitForSelector("[data-landing-box]");
    const box = await page.evaluate(() => {
      const r = document.querySelector("[data-landing-box]").getBoundingClientRect();
      return {
        left: Math.round(r.left),
        right: Math.round(r.right),
        top: Math.round(r.top),
        bottom: Math.round(r.bottom),
        vw: window.innerWidth,
        vh: window.innerHeight,
        overflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
      };
    });
    if (box.left >= 0 && box.right <= box.vw && box.top >= 0 && box.bottom <= box.vh && box.overflowX === 0)
      ok(`登录盒子完整落在窄屏视口内（${box.left}~${box.right} × ${box.top}~${box.bottom}）`);
    else bad(`窄屏盒子越界：${box.left}~${box.right} × ${box.top}~${box.bottom}，视口 ${box.vw}×${box.vh}，溢出 ${box.overflowX}px`);
    await page.keyboard.press("Escape");
    await ctx.close();

    /**
     * 窄屏也要量对比度：遮罩是**按视口百分比**铺的，390 宽下左侧那道渐变只覆盖 242px，
     * 而 hero 仍占 320px —— 几何变了，字底下压的视频内容也变了，1440 那次量的不算这一档。
     * 明暗两档分别量：深色档多压了一层满幅遮罩，几何不一样。
     */
    for (const theme of ["light", "dark"]) {
      const { ctx: c2, page: p2 } = await open(browser, { theme, viewport: { width: 390, height: 844 } });
      const vr = await videoReady(p2);
      if (vr.readyState >= 2) {
        await seek(p2, 4);
        for (const b of TEXT_BLOCKS) {
          const color = rgb(
            await p2.evaluate((sel) => getComputedStyle(document.querySelector(sel)).color, b.sel),
          );
          const px = await pixels(p2, b.sel);
          const bg = theme === "dark" ? px.p25 : px.p75;
          const ratio = (Math.max(bg, lum(color)) + 0.05) / (Math.min(bg, lum(color)) + 0.05);
          if (ratio >= MIN_RATIO) ok(`窄屏 ${theme} 档 ${b.name} ${ratio.toFixed(2)}:1`);
          else bad(`窄屏 ${theme} 档 ${b.name} 只有 ${ratio.toFixed(2)}:1 —— 遮罩按百分比铺，窄屏下没盖住 hero`);
        }
      } else {
        bad(`窄屏 ${theme} 档视频没解码（readyState=${vr.readyState}），对比度没量到`);
      }
      await c2.close();
    }
  }

  // ============ ⑧ 明暗开关：点下去真的换档，且记得住 ============
  console.log("\n⑧ 明暗开关按下去真的生效");
  {
    // 初始浅色档由系统偏好给（不种 localStorage.theme，见 open() 里的说明）
    const { ctx, page, errors } = await open(browser, { theme: "light", seedTheme: false, reduced: true });
    await videoReady(page);
    const before = await page.screenshot();
    const wasDark = await page.evaluate(() => document.documentElement.classList.contains("dark"));

    await page.click("[data-landing-theme-toggle]");
    // 遮罩两层是 opacity 交叉淡入（duration-300），别在过渡中间态上截图
    await page.waitForTimeout(600);
    const st = await page.evaluate(() => ({
      dark: document.documentElement.classList.contains("dark"),
      stored: localStorage.getItem("theme"),
      // 开关吃的是全站那一个键，不是本页私有 state —— 登录后 Topbar 读的就是这个
      bodyBg: getComputedStyle(document.querySelector("[data-landing]")).backgroundColor,
    }));
    const after = await page.screenshot();

    if (!wasDark && st.dark) ok("点一下 html.dark 从无到有");
    else bad(`html.dark 没翻面：点前 dark=${wasDark}，点后 dark=${st.dark}`);
    if (st.stored === "dark") ok("落到 localStorage.theme=dark（全站同一个键，登录后继续生效）");
    else bad(`localStorage.theme=${st.stored}，期望 dark —— 不落库的开关刷新就回去了`);
    if (st.bodyBg === "rgb(16, 16, 17)") ok("底色换成 #101011");
    else bad(`底色 ${st.bodyBg}，期望 rgb(16, 16, 17)`);
    if (Buffer.compare(before, after) !== 0) ok("整页画面真的变了（不只是改了个 class）");
    else bad("画面逐字节相同 —— class 翻了但 dark: 变体没接上");

    // 刷新后仍是深色档：证明持久化那一步真的被读回来了
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.waitForSelector("[data-landing-cta]");
    const persisted = await page.evaluate(() => document.documentElement.classList.contains("dark"));
    if (persisted) ok("刷新后仍是深色档");
    else bad("刷新后回到浅色档，持久化没生效");
    await ctx.close();
    if (errors.length) bad(`控制台有错误：${errors[0]}`);
  }

  // ============ ⑨ 背景素材同源：断掉一切外部网络，视频照样出画面 ============
  console.log("\n⑨ 背景素材随仓库发布（切断外网后仍解码）");
  {
    /**
     * 这一节是**报障「首页 3d 怎么没有了」的直接产物**。
     *
     * 原先 `VIDEO_SRC` 是 `d8j0ntlcm91z4.cloudfront.net/...mp4`，源码注释把
     * 「取不到时退化成纯底色」当成降级路径 —— 而在这台机器上浏览器直连 CloudFront 恒
     * `net::ERR_CONNECTION_CLOSED`，那条"降级"是**日常状态**：门面右侧两栏长期空白。
     *
     * 第 ③ 节的 `videoReady` 本来就会红（它断的是 readyState≥2），但它红的时机取决于
     * **跑门禁那天的网络**：8/22 那天 CDN 通，于是绿；此后网络一变就没人再跑。
     * 所以这里再加一条**不取决于网络**的判据：把除 localhost 以外的请求全部 abort，
     * 视频仍必须解码出画面。素材在 `public/` 里这条就恒绿，一旦有人把 src 改回任何
     * 外链，它当场红——与"今天能不能连上那个 CDN"无关。
     */
    const { ctx, page, errors } = await open(browser, { theme: "light", reduced: true });
    // 本文件顶部的 `const URL = "http://localhost:3066/login"` 把全局 `URL` 遮住了，
    // 在这里直接 `new URL(...)` 会报 "URL is not a constructor"。显式取全局那个。
    const Url = globalThis.URL;
    const blocked = [];
    await page.route("**/*", (route) => {
      const u = new Url(route.request().url());
      if (u.hostname === "localhost" || u.hostname === "127.0.0.1") return route.continue();
      blocked.push(u.host);
      return route.abort();
    });
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.waitForSelector("[data-landing-video]");
    const vr = await videoReady(page);

    if (vr.found && vr.readyState >= 2 && vr.w > 0) {
      ok(`外网全断下视频仍解码（readyState=${vr.readyState}，${vr.w}px 宽）`);
    } else {
      bad(
        `外网全断后视频没画面（readyState=${vr.readyState} w=${vr.w}）—— 背景素材还在依赖外链` +
          (blocked.length ? `，被拦到的外部主机：${[...new Set(blocked)].join(", ")}` : ""),
      );
    }

    // src 与 poster 都必须解析到本站。currentSrc 是浏览器解析后的绝对地址，比读 attribute 准。
    const media = await page.evaluate(() => {
      const v = document.querySelector("[data-landing-video]");
      return {
        currentSrc: v?.currentSrc ?? "",
        poster: v?.poster ?? "",
        pageOrigin: location.origin,
      };
    });
    const sameOrigin = (u) => {
      try {
        return new Url(u, media.pageOrigin).origin === media.pageOrigin;
      } catch {
        return false;
      }
    };
    if (media.currentSrc && sameOrigin(media.currentSrc)) ok(`视频同源：${new Url(media.currentSrc).pathname}`);
    else bad(`视频不是同源资源：${media.currentSrc || "(空)"}`);
    if (media.poster && sameOrigin(media.poster)) ok(`poster 同源：${new Url(media.poster).pathname}`);
    else bad(`poster 缺失或不同源：${media.poster || "(空)"} —— 视频解码前/编码不支持时没有兜底画面`);

    // 两个文件真的取得到（`public/` 下的东西被误删/改名时这条会红，而不是让页面静默空白）
    for (const [label, url] of [
      ["视频", media.currentSrc],
      ["poster", media.poster],
    ]) {
      if (!url || !sameOrigin(url)) continue;
      const r = await page.request.get(url);
      const ct = r.headers()["content-type"] ?? "";
      const len = Number(r.headers()["content-length"] ?? 0);
      if (r.status() === 200 && len > 0) ok(`${label} 取得到：200 ${ct} ${len} bytes`);
      else bad(`${label} 取不到：${r.status()} ${ct} ${len} bytes`);
    }

    await ctx.close();
    if (errors.length) bad(`控制台有错误：${errors[0]}`);
  }

  await browser.close();
  console.log(failed ? `\n${failed} 项未通过\n` : "\n全部通过\n");
  if (failed) process.exit(1);
})().catch((e) => {
  console.error("ERR", e);
  process.exit(1);
});
