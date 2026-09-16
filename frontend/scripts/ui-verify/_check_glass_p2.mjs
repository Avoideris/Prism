/**
 * P2 acceptance probes (UI-11 / UI-13 / UI-16).
 * Prereq: npm run dev on :3066 then: node _check_glass_p2.mjs
 *
 * 登录态走 `_auth.mjs`：假 token 遇上在跑的后端会被 401 拦截器踢回 `/login`，
 * 而登录页同样带 `data-app-shell`，于是 `[data-surface="panel"]` 取空、UI-11 判假失败。
 */
import { chromium } from "playwright-core";
import { writeFileSync, mkdirSync } from "node:fs";
import { realToken, seedScript } from "./_auth.mjs";

const URL = "http://localhost:3066";
const OUT = "./shots_glass";

let TOKEN = null;

function seed(opts) {
  return seedScript({
    token: TOKEN,
    theme: opts.theme || "dark",
    material: opts.material || "glass",
    scheme: opts.scheme || "frost",
  });
}

async function openDash(browser, opts) {
  opts = opts || {};
  const ctx = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    colorScheme: opts.theme === "dark" ? "dark" : "light",
  });
  await ctx.addInitScript(seed(opts));
  const page = await ctx.newPage();
  await page.goto(URL + "/dashboard", { waitUntil: "domcontentloaded", timeout: 60000 });
  await page.waitForSelector("[data-app-shell]", { timeout: 60000 });
  await page.waitForTimeout(1500);
  return { ctx, page };
}

async function countBlur(page) {
  return page.evaluate(() => {
    const all = [...document.querySelectorAll("*")];
    const frosted = all.filter((el) => {
      const s = getComputedStyle(el);
      const bf = s.backdropFilter || s.webkitBackdropFilter || "none";
      return bf !== "none" && bf.includes("blur");
    });
    return {
      count: frosted.length,
      samples: frosted.slice(0, 16).map((el) => ({
        tag: el.tagName.toLowerCase(),
        surface: el.getAttribute("data-surface"),
        blur: (getComputedStyle(el).backdropFilter || getComputedStyle(el).webkitBackdropFilter || "").slice(0, 80),
      })),
    };
  });
}

async function main() {
  mkdirSync(OUT, { recursive: true });
  TOKEN = await realToken();
  const browser = await chromium.launch();
  const report = { ok: true, checks: [] };

  {
    const { ctx, page } = await openDash(browser, { theme: "dark", material: "glass" });
    const blur = await countBlur(page);
    const passBlur = blur.count <= 12;
    report.checks.push({ id: "UI-16-blur-budget", pass: passBlur, detail: blur });
    if (!passBlur) report.ok = false;

    const darkTokens = await page.evaluate(() => {
      const panel = document.querySelector('[data-surface="panel"]');
      if (!panel) return null;
      const s = getComputedStyle(panel);
      const shell = document.querySelector("[data-app-shell]");
      const before = shell ? getComputedStyle(shell, "::before") : null;
      return {
        bg: s.backgroundColor,
        shadow: s.boxShadow.slice(0, 160),
        backdrop: s.backdropFilter || s.webkitBackdropFilter,
        haloBg: before ? before.backgroundImage.slice(0, 220) : "",
        htmlMaterial: document.documentElement.getAttribute("data-material"),
        isDark: document.documentElement.classList.contains("dark"),
      };
    });
    const ui11 =
      !!darkTokens &&
      darkTokens.isDark &&
      darkTokens.htmlMaterial === "glass" &&
      /blur\(40px\)/.test(darkTokens.backdrop || "") &&
      !!darkTokens.haloBg &&
      darkTokens.haloBg !== "none";
    report.checks.push({ id: "UI-11-dark-glass", pass: ui11, detail: darkTokens });
    if (!ui11) report.ok = false;
    await page.screenshot({ path: OUT + "/p2-dashboard-dark-glass.png", fullPage: false });
    await ctx.close();
  }

  {
    const { ctx, page } = await openDash(browser, { theme: "light", material: "glass" });
    await page.evaluate(() => {
      document.documentElement.setAttribute("data-reduce-transparency", "1");
    });
    await page.waitForTimeout(400);
    const deg = await page.evaluate(() => {
      const panel = document.querySelector('[data-surface="panel"]');
      const shell = document.querySelector("[data-app-shell]");
      const s = panel ? getComputedStyle(panel) : null;
      const before = shell ? getComputedStyle(shell, "::before") : null;
      const bf = s ? s.backdropFilter || s.webkitBackdropFilter || "none" : "n/a";
      return {
        backdrop: bf,
        bg: s ? s.backgroundColor : null,
        haloDisplay: before ? before.display : null,
      };
    });
    const pass = deg.backdrop === "none" && (deg.haloDisplay === "none" || !deg.haloDisplay);
    report.checks.push({ id: "UI-13-reduced-transparency", pass: pass, detail: deg });
    if (!pass) report.ok = false;
    await page.screenshot({ path: OUT + "/p2-degrade-reduced-transparency.png", fullPage: false });
    await ctx.close();
  }

  {
    const { ctx, page } = await openDash(browser, { theme: "light", material: "glass" });
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.waitForTimeout(300);
    const motion = await page.evaluate(() => {
      const panel = document.querySelector('[data-surface="panel"]');
      const s = panel ? getComputedStyle(panel) : null;
      const bf = s ? s.backdropFilter || s.webkitBackdropFilter || "none" : "n/a";
      return { backdrop: bf, stillGlass: bf !== "none" && bf.includes("blur") };
    });
    report.checks.push({
      id: "UI-13-reduced-motion-keeps-glass",
      pass: motion.stillGlass,
      detail: motion,
    });
    if (!motion.stillGlass) report.ok = false;
    await ctx.close();
  }

  {
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    await ctx.addInitScript(seed({ theme: "light", material: "glass" }));
    const page = await ctx.newPage();
    await page.goto(URL + "/dashboard", { waitUntil: "domcontentloaded", timeout: 60000 });
    await page.waitForSelector("[data-app-shell]", { timeout: 60000 });
    // 这里量的是**稳态**滚动开销，所以必须等总览页安顿：4 个 recharts 图表的入场动画
    // 约 1.5s，动画期间主线程被占满，量出来只有 ~27fps —— 那是首屏成本不是滚动成本。
    // （原先 800ms 够用，是因为假 token 把页面 401 踢去了登录页，压根没有图表要跑。）
    await page.waitForTimeout(2500);

    const fpsInfo = await page.evaluate(async () => {
      const WINDOW_MS = 1000;
      const WINDOWS = 3;

      // ---- 被测对象：1000 行长表格，宿主是玻璃档的 [data-surface="data"] ----
      const host = document.createElement("div");
      host.setAttribute("data-surface", "data");
      host.style.cssText =
        "height:420px;overflow:auto;margin:16px;border:1px solid hsl(var(--border));border-radius:16px";
      host.innerHTML =
        '<table style="width:100%"><thead><tr><th>id</th><th>name</th><th>status</th></tr></thead><tbody></tbody></table>';
      const tb = host.querySelector("tbody");
      const frag = document.createDocumentFragment();
      for (let i = 0; i < 1000; i++) {
        const tr = document.createElement("tr");
        tr.innerHTML =
          '<td style="padding:10px 16px">#' + i +
          '</td><td style="padding:10px 16px">row-' + i +
          '</td><td style="padding:10px 16px">ok</td>';
        frag.appendChild(tr);
      }
      tb.appendChild(frag);
      (document.querySelector("main") || document.body).appendChild(host);

      // ---- 对照组：纯 rAF 空跑（几乎零工作量）----
      // 它量的是"这台机器此刻能供多少帧"。没有它，「产品慢」与「机器忙」分不出来：
      // 一个 1 秒窗口的 fps 只是 `帧数 / 墙钟`，帧数被 vsync 封在 ~60，
      // 所以读到 44 意味着那一秒里有 >0.2s 的停顿（60 帧用了 1.31s），而不是稳定 44fps。
      const ctl = document.createElement("div");
      ctl.style.cssText = "height:420px;overflow:hidden;margin:16px";
      (document.querySelector("main") || document.body).appendChild(ctl);

      // 只取 tbody 的行：CSS 契约是 `[data-surface="data"] tbody tr`，
      // 把 thead 的表头行算进来会立刻误报（表头本来就不该被 content-visibility 跳过）。
      const rows = [...host.querySelectorAll("tbody tr")];
      const rowBlur = rows.filter((tr) => {
        const bf =
          getComputedStyle(tr).backdropFilter || getComputedStyle(tr).webkitBackdropFilter || "none";
        return bf !== "none";
      }).length;
      // 结构性判据：长表格的离屏行必须**真的**被 content-visibility 跳过。
      // 为什么必须有这一条（2026-09-15 实测）：把 `content-visibility: auto` 去掉、
      // 甚至给 1000 行每行都加 `backdrop-filter: blur(8px)`，rAF 帧率都还是 ~60
      // （vsync 封顶 + 这台机器余量大）——**fps 判据对这两件事都不敏感**。
      // 真正挡住 UI-16 违规的是结构性判据：本行 + `glassCss.test.ts` 的 CSS 契约。
      // 而且 CSS 契约只证明"源码里写了"，计算样式才证明"运行时没被更高优先级的规则盖掉"。
      const rowWithoutCv = rows.filter(
        (tr) => (getComputedStyle(tr).contentVisibility || "visible") !== "auto",
      ).length;

      /** 跑一个 WINDOW_MS 的 rAF 循环；scroll=true 时每帧滚动被测宿主。 */
      function runWindow(scroll) {
        return new Promise((resolve) => {
          let frames = 0;
          let maxGap = 0;
          let prev = 0;
          const start = performance.now();
          const tick = (t) => {
            if (prev) maxGap = Math.max(maxGap, t - prev);
            prev = t;
            frames += 1;
            if (scroll) {
              const max = Math.max(1, host.scrollHeight - host.clientHeight);
              host.scrollTop = (host.scrollTop + 48) % max;
            }
            if (t - start < WINDOW_MS) requestAnimationFrame(tick);
            else {
              const elapsed = (performance.now() - start) / 1000;
              resolve({ fps: frames / elapsed, frames, elapsed, maxGapMs: maxGap });
            }
          };
          requestAnimationFrame(tick);
        });
      }

      // 多窗取"最好的一窗"当能力值：单窗偶发一次停顿不代表产品跑不动。
      const windows = [];
      for (let i = 0; i < WINDOWS; i++) windows.push(await runWindow(true));
      const control = await runWindow(false);
      const best = windows.reduce((a, b) => (a.fps >= b.fps ? a : b));
      const worst = windows.reduce((a, b) => (a.fps <= b.fps ? a : b));

      return {
        fps: best.fps,                                  // 能力值：最好的一窗
        fpsWorst: worst.fps,                            // 最差的一窗（抖动可见）
        windows: windows.map((w) => +w.fps.toFixed(2)),
        maxGapMs: +Math.max(...windows.map((w) => w.maxGapMs)).toFixed(1),
        frames: best.frames,
        elapsed: best.elapsed,
        controlFps: control.fps,                        // 环境上限
        rowBlur: rowBlur,
        rowWithoutCv: rowWithoutCv,
        hostBlur: (getComputedStyle(host).backdropFilter || "").slice(0, 60),
      };
    });

    // 判定四条：
    //  ① 结构性：行上不许有 backdrop-filter。
    //  ② 结构性：行必须真的被 content-visibility 跳过。
    //     ①②与机器负载无关，是 UI-16 最硬的判据（fps 对这两件事不敏感，见上面注释）。
    //  ③ 绝对：最好的一窗 ≥ 50fps（挡主线程级灾难退化，如每行跑重 JS）。
    //  ④ 兜底：**只在环境本身供不上 50fps 时**才启用，要求产品不比"纯 rAF 空跑"差 10% 以上。
    //     没有 ④，机器一忙门禁就红、而红的原因不是产品；只有 ④ 没有 ③，
    //     机器一慢又能把真正的性能退化盖过去。
    const envCanDo50 = fpsInfo.controlFps >= 50;
    const relativeOk = fpsInfo.fps >= 0.9 * fpsInfo.controlFps;
    const structuralOk = fpsInfo.rowBlur === 0 && fpsInfo.rowWithoutCv === 0;
    const pass = structuralOk && (fpsInfo.fps >= 50 || (!envCanDo50 && relativeOk));
    report.checks.push({
      id: "UI-16-long-table-fps",
      pass: pass,
      detail: Object.assign({}, fpsInfo, {
        envCanDo50: envCanDo50,
        relativeOk: relativeOk,
        structuralOk: structuralOk,
      }),
    });
    if (!pass) report.ok = false;
    await page.screenshot({ path: OUT + "/p2-long-table-scroll.png", fullPage: false });
    await ctx.close();
  }

  await browser.close();
  writeFileSync(OUT + "/p2-report.json", JSON.stringify(report, null, 2));
  console.log(JSON.stringify(report, null, 2));
  if (!report.ok) process.exit(1);
  console.log("P2 checks OK");
}

main().catch((e) => {
  console.error(e);
  process.exit(1);
});
