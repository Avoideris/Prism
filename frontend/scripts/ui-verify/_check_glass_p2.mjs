/**
 * P2 acceptance probes (UI-11 / UI-13 / UI-16).
 * Prereq: npm run dev on :3066 then: node _check_glass_p2.mjs
 */
import { chromium } from "playwright-core";
import { writeFileSync, mkdirSync } from "node:fs";

const URL = "http://localhost:3066";
const OUT = "./shots_glass";

function seed(opts) {
  const theme = opts.theme || "dark";
  const material = opts.material || "glass";
  const scheme = opts.scheme || "frost";
  return (
    "(function(){try{" +
    "localStorage.setItem('atp_token','fake-dev-token');" +
    "localStorage.setItem('atp_user',JSON.stringify({id:1,username:'admin',nickname:'Admin',roles:[],permissions:['*']}));" +
    "localStorage.setItem('theme','" + theme + "');" +
    "localStorage.setItem('material','" + material + "');" +
    "localStorage.setItem('material-touched','1');" +
    "localStorage.setItem('color-scheme','" + scheme + "');" +
    "}catch(e){}})();"
  );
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
    await page.waitForTimeout(800);

    const fpsInfo = await page.evaluate(async () => {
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

      const rowBlur = [...host.querySelectorAll("tr")].filter((tr) => {
        const bf =
          getComputedStyle(tr).backdropFilter || getComputedStyle(tr).webkitBackdropFilter || "none";
        return bf !== "none";
      }).length;

      let frames = 0;
      const start = performance.now();
      await new Promise((resolve) => {
        const tick = (t) => {
          frames += 1;
          const max = Math.max(1, host.scrollHeight - host.clientHeight);
          host.scrollTop = (host.scrollTop + 48) % max;
          if (t - start < 1000) requestAnimationFrame(tick);
          else resolve(null);
        };
        requestAnimationFrame(tick);
      });
      const elapsed = (performance.now() - start) / 1000;
      return {
        fps: frames / elapsed,
        frames: frames,
        elapsed: elapsed,
        rowBlur: rowBlur,
        hostBlur: (getComputedStyle(host).backdropFilter || "").slice(0, 60),
      };
    });

    const pass = fpsInfo.fps >= 50 && fpsInfo.rowBlur === 0;
    report.checks.push({ id: "UI-16-long-table-fps", pass: pass, detail: fpsInfo });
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
