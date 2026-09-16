/**
 * UI-12 对比度取证：次级文字（muted-foreground / 表头 th / eyebrow / 侧栏导航行）与
 * 「合成后的真实底色」对比度是否 ≥ 4.5:1。实色（solid，§6 v2 默认档）与玻璃（glass）两档都测。
 *
 * 为什么必须截图取样：玻璃面是 backdrop-filter 合成层，getComputedStyle 只能拿到
 * 半透明的 background-color，取不到模糊叠加后的真实底色。这里对每个候选文字元素
 * 单独截图，把 PNG 回灌到页面里用 canvas 解码，取像素众数当底色，再按 WCAG 2.1
 * 相对亮度公式算对比度。
 *
 * 前提：前端 dev server 在 3066。用法（从 frontend/ 目录运行）：
 *   node scripts/ui-verify/_verify_contrast.mjs                    # 只测默认方案（快，CI/日常用）
 *   node scripts/ui-verify/_verify_contrast.mjs --schemes=all      # 全部 8 套方案
 *   node scripts/ui-verify/_verify_contrast.mjs --schemes=antd-pro,emerald
 * 产物：shots_glass/ui12-contrast.json（逐元素测量值）
 */
import { chromium } from "playwright-core";
import { writeFileSync, mkdirSync, readFileSync } from "node:fs";

const URL = "http://localhost:3066";
const API = "http://localhost:3088/api/v1";
const OUT = "./shots_glass";
const MIN_RATIO = 4.5;
/** 字色解析不出来的样本（收尾时报出来并判红，见 measurePage 里的注释） */
const unparsed = [];

/**
 * 方案清单与默认方案从 themes.ts 读——**不在这里写死**。
 * 写死的后果：默认方案改名后门禁仍在测旧方案，全绿但测错了对象。
 * 老用户可切方案，所以「非默认方案」也允许用 --schemes= 显式点名测。
 */
const THEMES_TS = "./src/lib/themes.ts";
const DEFAULT_SCHEME_RE = /export const DEFAULT_SCHEME[^=]*=\s*"([^"]+)"/;
const SCHEME_KEYS_RE = /^ {4}key:\s*"([^"]+)",\r?\n {4}name:/gm;
function readSchemes() {
  const src = readFileSync(THEMES_TS, "utf8");
  const m = src.match(DEFAULT_SCHEME_RE);
  if (!m) throw new Error(`从 ${THEMES_TS} 读不到 DEFAULT_SCHEME`);
  const keys = [...src.matchAll(SCHEME_KEYS_RE)].map((x) => x[1]);
  if (!keys.length) throw new Error(`从 ${THEMES_TS} 读不到方案清单`);
  if (!keys.includes(m[1])) throw new Error(`DEFAULT_SCHEME=${m[1]} 不在方案清单里：${keys.join(", ")}`);
  return { defaultScheme: m[1], keys };
}

/**
 * 拿真 token：后端在跑时 401 会被 axios 拦截器重定向到 /login，
 * 假 token 会让页面在测量途中跳走（Execution context destroyed）。
 */
async function login() {
  const user = process.env.ATP_USER || "admin";
  const pwd = process.env.ATP_PWD || "admin123";
  const r = await fetch(`${API}/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username: user, password: pwd }),
  });
  if (!r.ok) throw new Error(`登录失败 ${r.status}（可设 ATP_USER / ATP_PWD 环境变量）`);
  const j = await r.json();
  const token = j.access_token || j.data?.access_token;
  if (!token) throw new Error("登录响应无 access_token");
  return token;
}

function seed(theme, material, token, scheme) {
  return (
    "(function(){try{" +
    "localStorage.setItem('atp_token','" + token + "');" +
    "localStorage.setItem('atp_user',JSON.stringify({id:1,username:'admin',nickname:'Admin',roles:[],permissions:['*']}));" +
    "localStorage.setItem('theme','" + theme + "');" +
    "localStorage.setItem('color-scheme','" + scheme + "');" +
    "localStorage.setItem('material','" + material + "');" +
    "localStorage.setItem('material-touched','1');" +
    "}catch(e){}})();"
  );
}

// ==================== WCAG 计算（Node 侧） ====================
function srgbToLinear(c) {
  const v = c / 255;
  return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
}
function luminance([r, g, b]) {
  return 0.2126 * srgbToLinear(r) + 0.7152 * srgbToLinear(g) + 0.0722 * srgbToLinear(b);
}
function contrast(a, b) {
  const la = luminance(a);
  const lb = luminance(b);
  const hi = Math.max(la, lb);
  const lo = Math.min(la, lb);
  return (hi + 0.05) / (lo + 0.05);
}
/** "rgb() / rgba()" → [r,g,b,a]；也吃 `color(srgb r g b / a)`（0~1 浮点） */
function parseColor(css) {
  const s = String(css);
  /* Chromium 把 color-mix() 的计算值序列化成 `color(srgb 0.11 0.31 0.74)` 而不是 rgb()。
     侧栏命中项的字色正是 color-mix 算出来的（§5.38，浅色压深 38% / 暗色提亮 28%），
     只认 rgb() 的话这里返回 null，下游那句 `if (!fg) continue` 会把整个样本**静默丢掉** ——
     门禁看着全绿，实际上全站唯一一处主色压主色淡底的组合从来没量过。 */
  const srgb = s.match(/color\(\s*srgb\s+([^)]+)\)/i);
  if (srgb) {
    const p = srgb[1].split(/[\s/]+/).filter(Boolean).map(Number);
    if (p.length < 3 || p.some((n) => Number.isNaN(n))) return null;
    return [
      Math.round(p[0] * 255),
      Math.round(p[1] * 255),
      Math.round(p[2] * 255),
      p.length > 3 ? p[3] : 1,
    ];
  }
  const m = s.match(/rgba?\(([^)]+)\)/);
  if (!m) return null;
  const parts = m[1].split(/[,\s/]+/).filter(Boolean).map(Number);
  return [parts[0], parts[1], parts[2], parts.length > 3 ? parts[3] : 1];
}
/** 前景带 alpha 时先与取样底色合成，再参与对比度计算 */
function composite(fg, bg) {
  const a = fg[3] ?? 1;
  if (a >= 1) return [fg[0], fg[1], fg[2]];
  return [0, 1, 2].map((i) => Math.round(fg[i] * a + bg[i] * (1 - a)));
}

/** 把 PNG base64 回灌页面，用 canvas 解码后返回像素直方图 top-N */
async function analyzePng(page, b64) {
  return page.evaluate(async (dataUrl) => {
    const img = new Image();
    await new Promise((res, rej) => {
      img.onload = res;
      img.onerror = rej;
      img.src = dataUrl;
    });
    const cv = document.createElement("canvas");
    cv.width = img.naturalWidth;
    cv.height = img.naturalHeight;
    const g = cv.getContext("2d", { willReadFrequently: true });
    g.drawImage(img, 0, 0);
    const { data, width, height } = g.getImageData(0, 0, cv.width, cv.height);
    const hist = new Map();
    let total = 0;
    for (let i = 0; i < data.length; i += 4) {
      if (data[i + 3] < 250) continue; // 忽略半透明边缘
      const key = (data[i] << 16) | (data[i + 1] << 8) | data[i + 2];
      hist.set(key, (hist.get(key) ?? 0) + 1);
      total++;
    }
    if (!total) return null;
    const top = [...hist.entries()]
      .sort((a, b) => b[1] - a[1])
      .slice(0, 24)
      .map(([k, n]) => ({ rgb: [(k >> 16) & 255, (k >> 8) & 255, k & 255], n }));
    return { size: `${width}x${height}`, total, top };
  }, `data:image/png;base64,${b64}`);
}

/**
 * 从直方图里分出「底色」与「字色」两簇。
 * 关键坑：一行长文字（如页面副标题）字形像素会超过一半，直接取众数会把字色当底色，
 * 于是算出 1:1 的假失败。所以取两个亮度分离的高频簇，再用「离规范字色更远的那簇」当底色。
 */
function splitFgBg(top, specRgb) {
  const lum = (p) => luminance(p);
  const m1 = top[0].rgb;
  const l1 = lum(m1);
  const second = top.find((c) => Math.abs(lum(c.rgb) - l1) > 0.05);
  const dist = (p) =>
    Math.abs(p[0] - specRgb[0]) + Math.abs(p[1] - specRgb[1]) + Math.abs(p[2] - specRgb[2]);
  let bg = m1;
  let bgN = top[0].n;
  if (second && dist(m1) <= dist(second.rgb)) {
    bg = second.rgb;
    bgN = second.n;
  }
  // 字形芯部 ≈ 与底色亮度差最大的像素簇（抗锯齿会让它偏向底色，故只作参考值）
  const lbg = lum(bg);
  let glyph = null;
  let maxDelta = 0;
  for (const c of top) {
    const d = Math.abs(lum(c.rgb) - lbg);
    if (d > maxDelta) {
      maxDelta = d;
      glyph = c.rgb;
    }
  }
  return { bg, bgN, textCluster: glyph };
}

/** 收集候选：玻璃面/页面上的次级文字 */
const COLLECT = () => {
  const out = [];
  const seen = new Set();
  const push = (el, kind) => {
    if (!el || seen.has(el)) return;
    const text = (el.textContent || "").trim();
    if (!text) return;
    const r = el.getBoundingClientRect();
    if (r.width < 12 || r.height < 8) return;
    if (r.top < 0 || r.bottom > innerHeight || r.left < 0 || r.right > innerWidth) return;
    const cs = getComputedStyle(el);
    if (cs.visibility === "hidden" || cs.opacity === "0") return;
    // 只测叶子文字节点，避免整块容器（背景占比会被子元素污染）
    if ([...el.children].some((c) => (c.textContent || "").trim())) return;
    seen.add(el);
    // 是否处在磨砂面内（含自身）
    let node = el;
    let onGlass = false;
    while (node && node !== document.documentElement) {
      const s = getComputedStyle(node);
      const bf = s.backdropFilter || s.webkitBackdropFilter || "none";
      if (bf !== "none" && bf.includes("blur")) {
        onGlass = true;
        break;
      }
      node = node.parentElement;
    }
    out.push({
      kind,
      onGlass,
      text: text.slice(0, 24),
      color: cs.color,
      fontSize: parseFloat(cs.fontSize),
      fontWeight: cs.fontWeight,
      selectorHint: el.tagName.toLowerCase() + "." + (el.className || "").toString().slice(0, 48),
      idx: out.length,
    });
    el.setAttribute("data-ui12-probe", String(out.length - 1));
  };

  document.querySelectorAll(".eyebrow").forEach((el) => push(el, "eyebrow"));
  document.querySelectorAll("th").forEach((el) => push(el, "th"));
  document
    .querySelectorAll("[class*='text-muted-foreground']")
    .forEach((el) => push(el, "muted-foreground"));
  document
    .querySelectorAll("[class*='text-faint-foreground']")
    .forEach((el) => push(el, "faint-foreground"));

  /* 侧栏导航行（§5.38 起纳入取样）。此前一直漏在外面：侧栏文字走的是 `[data-shell-deep]`
     那套局部变量（`sidebar-deep-muted` 等），类名里没有 `text-muted-foreground`，
     上面四条选择器一条都命中不了 —— 于是全站唯一一块深色反白的区域从来没量过。
     本轮把命中态改成「主色淡染底 + 主色文字」，蓝字压蓝底正是最容易掉到 4.5 以下的组合，
     必须进门禁。
     命中态单独算一类：`perKind` 每类只取 4 个，混在一起会被十几个未命中行挤掉。
     文字有时在行自己身上（抽屉档是直接文本节点）、有时在内层 `<span>`（图标轨/xl 档），
     两个都试着 push —— `push()` 自己会把「有带文字的子元素」的那层滤掉，不会重复计。 */
  document.querySelectorAll("[data-nav-item]").forEach((el) => {
    const kind = el.hasAttribute("data-nav-item-active") ? "nav-active" : "nav-item";
    push(el, kind);
    el.querySelectorAll("span").forEach((s) => push(s, kind));
  });
  return out;
};

const RECORDS_ROW = [
  {
    id: 1,
    name: "冒烟测试",
    target_type: "suite",
    status: "passed",
    total: 10,
    passed: 10,
    failed: 0,
    skipped: 0,
    duration_ms: 1234,
    triggered_by: "admin",
    created_at: "2026-08-04T10:00:00Z",
  },
];

async function measurePage(browser, { theme, material, path, label, perKind = 4, token, scheme }) {
  const ctx = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    colorScheme: theme === "dark" ? "dark" : "light",
  });
  await ctx.addInitScript(seed(theme, material, token, scheme));
  const tag = `${scheme}/${theme}/${material}`;
  await ctx.route("**/api/v1/execution/records*", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(RECORDS_ROW),
    }),
  );
  const page = await ctx.newPage();
  const rows = [];
  try {
    await page.goto(URL + path, { waitUntil: "domcontentloaded", timeout: 60000 });
    await page.waitForSelector("[data-app-shell]", { timeout: 60000 });
    await page.waitForTimeout(1800);
    // 断言页面真的切到了目标方案。少了这一步，「声称测 antd-pro、实际测 art-design」也会全绿。
    const applied = await page.evaluate(() =>
      document.documentElement.getAttribute("data-color-scheme"),
    );
    if (applied !== scheme) {
      throw new Error(`${tag} 方案未生效：页面 data-color-scheme=${applied}，期望 ${scheme}`);
    }

    // dev server 首次编译该路由后可能整页重载，evaluate 会撞上上下文销毁 —— 重试
    let cands = null;
    for (let i = 0; i < 4 && !cands; i++) {
      try {
        cands = await page.evaluate(COLLECT);
      } catch (e) {
        if (!/context was destroyed|Execution context/i.test(e.message)) throw e;
        await page.waitForSelector("[data-app-shell]", { timeout: 60000 });
        await page.waitForTimeout(2500);
      }
    }
    if (!cands) throw new Error(`${tag}/${label} 页面反复重载，取不到候选元素`);
    // 每类最多测 perKind 个，避免单页几十次截图
    const byKind = new Map();
    const picked = [];
    for (const c of cands) {
      const n = byKind.get(c.kind) ?? 0;
      if (n >= perKind) continue;
      byKind.set(c.kind, n + 1);
      picked.push(c);
    }

    for (const c of picked) {
      const handle = await page.$(`[data-ui12-probe="${c.idx}"]`);
      if (!handle) continue;
      let shot;
      try {
        shot = await handle.screenshot({ timeout: 8000 });
      } catch {
        continue;
      }
      const px = await analyzePng(page, shot.toString("base64"));
      if (!px) continue;
      const fg = parseColor(c.color);
      if (!fg) {
        // 认不出的字色不许静默跳过：跳过一个样本 = 少一条断言，而输出仍是全绿。
        // 记下来，收尾时连同判定一起报（上面 color(srgb …) 那条就是这么补上的）。
        unparsed.push({ page: label, scheme, theme, material, kind: c.kind, color: c.color, text: c.text });
        continue;
      }
      const { bg, bgN, textCluster } = splitFgBg(px.top, fg);
      const fgOnBg = composite(fg, bg);
      rows.push({
        page: label,
        scheme,
        theme,
        material,
        kind: c.kind,
        onGlass: c.onGlass,
        text: c.text,
        fontSize: c.fontSize,
        fontWeight: c.fontWeight,
        specColor: c.color,
        sampledBg: `rgb(${bg.join(",")})`,
        bgShare: +(bgN / px.total).toFixed(3),
        glyphPixel: textCluster ? `rgb(${textCluster.join(",")})` : null,
        // 规范值：指定字色（必要时按 alpha 与取样底色合成）对取样底色
        ratio: +contrast(fgOnBg, bg).toFixed(2),
        // 判定用的**未四舍五入**真值：拿 ratio 去比会放过 4.495（四舍五入成 4.5 就"通过"）。
        // 显示仍用 ratio，判定一律用 ratioRaw。
        ratioRaw: contrast(fgOnBg, bg),
        // 参考值：实际合成后的字形簇对取样底色（受抗锯齿影响，偏保守）
        ratioPixel: textCluster ? +contrast(textCluster, bg).toFixed(2) : null,
      });
    }
    await page.screenshot({ path: `${OUT}/ui12-${scheme}-${label}-${theme}-${material}.png` });
  } finally {
    await ctx.close();
  }
  return rows;
}

(async () => {
  mkdirSync(OUT, { recursive: true });
  const { defaultScheme, keys } = readSchemes();
  const arg = process.argv.slice(2).find((a) => a.startsWith("--schemes="));
  let schemes = [defaultScheme];
  if (arg) {
    const v = arg.slice("--schemes=".length);
    schemes = v === "all" ? keys : v.split(",").map((s) => s.trim()).filter(Boolean);
    const bad = schemes.filter((s) => !keys.includes(s));
    if (bad.length) throw new Error(`未知方案 ${bad.join(",")}；可选：${keys.join(", ")}`);
  }
  const token = await login();
  const browser = await chromium.launch();
  const all = [];
  const targets = [
    { path: "/dashboard", label: "dashboard" },
    { path: "/execution/records", label: "records" },
    { path: "/design/apis", label: "apis" },
  ];
  console.log(`方案：${schemes.join(", ")}${arg ? "" : "（默认只测默认方案，全量用 --schemes=all）"}`);
  // solid 是 §6 v2 的默认档，glass 是可切换档——两档都得过 4.5:1
  for (const scheme of schemes) {
    for (const material of ["solid", "glass"]) {
      for (const theme of ["light", "dark"]) {
        for (const t of targets) {
          all.push(...(await measurePage(browser, { ...t, theme, material, token, scheme })));
        }
      }
    }
  }
  await browser.close();

  // UI-12 只对 muted-foreground / 表头 / eyebrow 设门禁；faint 为装饰级，仅记录
  const gated = all.filter((r) => r.kind !== "faint-foreground");
  // 用未四舍五入的真值判定（见 rows.push 里 ratioRaw 的注释）
  const failed = gated.filter((r) => r.ratioRaw < MIN_RATIO);

  console.log(`\nUI-12 对比度取样（阈值 ${MIN_RATIO}:1，共 ${all.length} 个样本）`);
  for (const r of all) {
    const gate = r.kind === "faint-foreground" ? "info" : r.ratioRaw >= MIN_RATIO ? " ✓ " : " ✗ ";
    console.log(
      `${gate} ${r.scheme}/${r.theme}/${r.material}/${r.page} ${r.kind}${r.onGlass ? "@glass" : ""} ` +
        `${r.ratio}:1 (像素 ${r.ratioPixel}:1) ${r.specColor} on ${r.sampledBg} ` +
        `[${r.fontSize}px] "${r.text}"`,
    );
  }

  const report = {
    spec: "UI-12 次级文字对比度 ≥ 4.5:1，solid/glass 两档（截图取样，非 getComputedStyle）",
    threshold: MIN_RATIO,
    measuredAt: new Date().toISOString(),
    schemes,
    samples: all.length,
    gatedSamples: gated.length,
    unparsed,
    failures: failed,
    worstGated: gated.length
      ? gated.reduce((a, b) => (a.ratioRaw <= b.ratioRaw ? a : b))
      : null,
    rows: all,
  };
  writeFileSync(`${OUT}/ui12-contrast.json`, JSON.stringify(report, null, 2));
  console.log(`\n产物：${OUT}/ui12-contrast.json`);

  if (unparsed.length) {
    console.log(`\n✗ ${unparsed.length} 个样本的字色解析不出来（这些行等于没量）：`);
    for (const u of unparsed.slice(0, 8)) {
      console.log(`   ${u.scheme}/${u.theme}/${u.material}/${u.page} ${u.kind} color=${u.color} "${u.text}"`);
    }
  }

  if (!gated.length) {
    console.log("未取到可判定样本（页面是否加载成功？）");
    process.exit(1);
  }
  console.log(
    failed.length === 0
      ? `全部通过（${schemes.length} 套方案 / ${all.length} 样本），最低 ${report.worstGated.ratioRaw.toFixed(4)}:1（${report.worstGated.scheme}/${report.worstGated.theme}/${report.worstGated.material}/${report.worstGated.page} ${report.worstGated.kind}）`
      : `${failed.length} 项低于 ${MIN_RATIO}:1`,
  );
  process.exit(failed.length === 0 && unparsed.length === 0 ? 0 : 1);
})().catch((e) => {
  console.error("ERR", e.message);
  process.exit(1);
});
