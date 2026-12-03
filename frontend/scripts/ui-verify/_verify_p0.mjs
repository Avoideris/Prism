/**
 * P0 验收的 DOM 断言（UI-01 / UI-04 / UI-07）——截图看不出来的那几条。
 * 需先起 `npm run dev`（3066），然后 `node _verify_p0.mjs`。
 *
 * 口径按 §6 v2（2026-08-18 第十五轮业务决断：收编 Prism 蓝灰紫规范）：
 * 默认档是 `daidai + solid`，玻璃是可切换材质档；圆角刻度为面 8px / 浮层 16px /
 * 控件 10px。原先本脚本按 `frost + glass` + 面 ≥16px 验收，与 `themes.test.ts` 的
 * 默认值断言互相打架，本次一并对齐到基线现行表格。
 * UI-07/UI-16（磨砂排除清单、每屏磨砂预算）只有在 glass 档才有意义，下面那段循环
 * 仍显式切到 glass 再测——圆角与材质无关，同一套 token 两档共用。
 */
import { chromium } from "playwright-core";

const URL = "http://localhost:3066";
const API = "http://127.0.0.1:3088/api/v1";
const PAGES = ["/dashboard", "/execution/records", "/design/suites", "/system/menus"];

/** 允许带 backdrop-filter 的白名单：只有这四类 data-surface。 */
const ALLOWED = new Set(["shell", "panel", "data", "overlay"]);

/** 真登录拿 token：后端在跑时假 token 会 401 → 前端跳登录页，evaluate 会撞上导航。 */
async function realToken() {
  try {
    const res = await fetch(`${API}/auth/login`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: "admin", password: "admin123" }),
    });
    if (res.ok) return (await res.json()).access_token;
  } catch {
    /* 后端没起：退回假 token，纯样式断言照样能验 */
  }
  return "fake-dev-token";
}

let auth = "";

(async () => {
  const token = await realToken();
  auth = `(function(){try{
  localStorage.setItem('atp_token',${JSON.stringify(token)});
  localStorage.setItem('atp_user',JSON.stringify({id:1,username:'admin',nickname:'Admin',roles:[],permissions:['*']}));
}catch(e){}})();`;
  const browser = await chromium.launch();
  let fail = 0;
  const bad = (msg) => { console.log("  ✗", msg); fail++; };
  const ok = (msg) => console.log("  ✓", msg);

  // —— UI-01：清空 localStorage 后首访即 daidai + solid ——
  {
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    await ctx.addInitScript(auth); // 只放 token，不放任何主题键
    const p = await ctx.newPage();
    await p.goto(`${URL}/dashboard`, { waitUntil: "domcontentloaded", timeout: 60000 });
    await p.waitForSelector("[data-app-shell]", { timeout: 60000 });
    const attrs = await p.evaluate(() => ({
      scheme: document.documentElement.getAttribute("data-color-scheme"),
      material: document.documentElement.getAttribute("data-material"),
    }));
    console.log("UI-01 默认主题:");
    attrs.scheme === "daidai" ? ok("data-color-scheme=daidai") : bad(`scheme=${attrs.scheme}`);
    attrs.material === "solid" ? ok("data-material=solid") : bad(`material=${attrs.material}`);
    await ctx.close();
  }

  // —— UI-03：老用户配色不被推翻 ——
  {
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    await ctx.addInitScript(auth + `localStorage.setItem('color-scheme','corporate');`);
    const p = await ctx.newPage();
    await p.goto(`${URL}/dashboard`, { waitUntil: "domcontentloaded", timeout: 60000 });
    await p.waitForSelector("[data-app-shell]", { timeout: 60000 });
    const s = await p.evaluate(() => document.documentElement.getAttribute("data-color-scheme"));
    console.log("UI-03 老用户配色:");
    s === "corporate" ? ok("仍为 corporate") : bad(`被改成 ${s}`);
    await ctx.close();
  }

  // —— UI-08：侧栏选中态 = Prism 10px 实色软底；旧主题保留胶囊（§6 v3，2026-08-22 第三十八轮）
  //    v2 那版是「淡染底 + 左侧 3px 竖条 + 8px 圆角、非药丸」，本轮按门面页语言改成胶囊，
  //    竖条销项。所以这里判的是「竖条**不存在**」——改口径必须连断言一起改，
  //    只改一头就成了两个门禁互打，谁都不算基线。
  {
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    await ctx.addInitScript(auth);
    const p = await ctx.newPage();
    await p.goto(`${URL}/dashboard`, { waitUntil: "domcontentloaded", timeout: 60000 });
    await p.waitForSelector("[data-app-shell]", { timeout: 60000 });
    // 按取证钩子找行，不按 .nav-item-active 这个被测的类名找（改样式不该报「结构变了」）。
    // 限定 a：分组行也带 data-nav-item-active，但它只提亮文字、刻意不上淡染底
    const active = p.locator("aside[data-shell-deep] a[data-nav-item-active]").first();
    console.log("UI-08 侧栏选中态:");
    if (await active.count()) {
      const m = await active.evaluate((el) => {
        const cs = getComputedStyle(el);
        const bar = getComputedStyle(el, "::before");
        return {
          bg: cs.backgroundColor,
          radius: parseFloat(cs.borderTopLeftRadius),
          height: el.getBoundingClientRect().height,
          transform: cs.transform,
          shadow: cs.boxShadow,
          barContent: bar.content,
          barWidth: parseFloat(bar.width) || 0,
        };
      });
      // 淡染底：有色但半透（alpha < 1）——整条实心方块会是 alpha=1
      const alpha = /rgba?\([^)]*?,\s*([\d.]+)\)/.exec(m.bg);
      const scheme = document.documentElement.getAttribute("data-color-scheme");
      const daidai = scheme === "daidai";
      const prism = scheme === "prism";
      const expectedPrismBg = "rgb(239, 231, 255)";
      const expectedDaidaiBg = "rgb(255, 240, 201)";
      const semi = m.bg !== "rgba(0, 0, 0, 0)" && alpha && parseFloat(alpha[1]) < 1;
      (daidai ? m.bg === expectedDaidaiBg : prism ? m.bg === expectedPrismBg : semi)
        ? ok(`选中底 ${m.bg}`)
        : bad(`选中底不符合主题规范：${m.bg}`);
      const expectedRadius = daidai ? 11 : prism ? 10 : 999;
      (daidai ? m.radius === expectedRadius : prism ? m.radius === expectedRadius : m.radius >= expectedRadius)
        ? ok(`${daidai ? "Daidai 11px" : prism ? "Prism 10px" : "旧主题胶囊"}圆角 ${m.radius}px`)
        : bad(`选中项圆角 ${m.radius}px，不符合主题规范`);
      const shadowOk = daidai ? /2px 2px 0px/.test(m.shadow) : prism ? /\binset\b/.test(m.shadow) : true;
      shadowOk ? ok("选中态主题描边/投影在位") : bad(`选中态描边/投影不符合主题：${m.shadow}`);
      // v2 的 3px 竖条必须没了（留着就是新旧两套语言叠在一起）
      m.barContent === "none" || m.barWidth === 0
        ? ok("v2 的左侧 3px 竖条已销项")
        : bad(`竖条还在：content=${m.barContent} width=${m.barWidth}px`);
      m.transform === "none" ? ok("无 transform 位移") : bad(`选中项带位移 ${m.transform}`);
    } else {
      bad("找不到 a[data-nav-item-active]——选中态取证钩子或 Sidebar 结构变了");
    }
    await ctx.close();
  }

  // —— UI-04 / UI-07：逐页查圆角刻度与磨砂分布 ——
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  await ctx.addInitScript(auth + `localStorage.setItem('material','glass');localStorage.setItem('material-touched','1');`);

  for (const path of PAGES) {
    const p = await ctx.newPage();
    await p.goto(`${URL}${path}`, { waitUntil: "domcontentloaded", timeout: 60000 });
    await p.waitForSelector("[data-app-shell]", { timeout: 60000 });
    await p.waitForTimeout(1500);

    const r = await p.evaluate((allowed) => {
      const blurred = [...document.querySelectorAll("*")].filter((el) => {
        const cs = getComputedStyle(el);
        const f = cs.backdropFilter || cs.webkitBackdropFilter;
        return f && f !== "none";
      });
      const offenders = blurred
        .filter((el) => !allowed.includes(el.getAttribute("data-surface")))
        .map((el) => `${el.tagName.toLowerCase()}.${(el.className || "").toString().slice(0, 50)}`);

      // 面（panel/data/overlay）按 §6 v2 刻度：卡片/表格 8px，浮层 16px（浮层单独取样，见下）
      // 控件（button/input/select）应 ≤12px
      const surfaces = [...document.querySelectorAll('[data-surface="panel"],[data-surface="data"]')]
        .map((el) => parseFloat(getComputedStyle(el).borderTopLeftRadius));
      const controls = [...document.querySelectorAll("input:not([type=checkbox]):not([type=radio]), select")]
        .map((el) => parseFloat(getComputedStyle(el).borderTopLeftRadius))
        // 搜索框是有意的胶囊（rounded-full），不参与控件圆角上限判定
        .filter((v) => v < 100);

      return {
        scheme: document.documentElement.getAttribute("data-color-scheme"),
        blurCount: blurred.length,
        offenders,
        minSurface: surfaces.length ? Math.min(...surfaces) : null,
        maxSurface: surfaces.length ? Math.max(...surfaces) : null,
        maxControl: controls.length ? Math.max(...controls) : null,
      };
    }, [...ALLOWED]);

    console.log(`\n${path}`);
    console.log(`  磨砂元素 ${r.blurCount} 个（预算 ≤12）`);
    r.blurCount <= 12 ? ok("UI-16 数量在预算内") : bad(`UI-16 超预算：${r.blurCount}`);
    r.offenders.length === 0
      ? ok("UI-07 无排除清单外的磨砂")
      : bad(`UI-07 越界磨砂：${r.offenders.join(" | ")}`);
    if (r.minSurface !== null)
      (r.scheme === "daidai" ? r.minSurface === 18 && r.maxSurface === 18 : r.minSurface >= 8 && r.maxSurface <= 12)
        ? ok(`UI-04 面圆角 ${r.minSurface}~${r.maxSurface}px`)
        : bad(`UI-04 面圆角 ${r.minSurface}~${r.maxSurface}px，不符合主题刻度`);
    if (r.maxControl !== null)
      r.maxControl <= 12 ? ok(`UI-04 控件圆角最大 ${r.maxControl}px`) : bad(`UI-04 控件被撑成 ${r.maxControl}px`);

    await p.close();
  }

  await ctx.close();

  // —— UI-04 的「浮层 16px 档」：弹窗（overlay）单独取样，
  //    顺带验 UI-05 的浮层阴影重于卡片。 ——
  {
    const c = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    await c.addInitScript(auth + `localStorage.setItem('material','glass');localStorage.setItem('material-touched','1');`);
    const p = await c.newPage();
    await p.goto(`${URL}/execution/records`, { waitUntil: "domcontentloaded", timeout: 60000 });
    await p.waitForSelector("[data-app-shell]", { timeout: 60000 });
    await p.getByRole("button", { name: "新建执行" }).first().click();
    await p.waitForSelector('[data-surface="overlay"]', { timeout: 15000 });
    const m = await p.evaluate(() => {
      const el = document.querySelector('[data-surface="overlay"]');
      const shell = document.querySelector('[data-surface="shell"]');
      const cs = getComputedStyle(el);
      return {
        radius: parseFloat(cs.borderTopLeftRadius),
        shadow: cs.boxShadow,
        shellShadow: shell ? getComputedStyle(shell).boxShadow : null,
        maskBlur: (() => {
          const mask = el.previousElementSibling;
          const f = mask ? getComputedStyle(mask).backdropFilter : "none";
          return f;
        })(),
      };
    });
    console.log("\n弹窗（overlay）");
    const scheme = await p.evaluate(() => document.documentElement.getAttribute("data-color-scheme"));
    const daidai = scheme === "daidai";
    const prism = scheme === "prism";
    (daidai ? m.radius === 18 : prism ? m.radius === 12 : m.radius >= 16)
      ? ok(`UI-04 浮层圆角 ${m.radius}px`)
      : bad(`UI-04 浮层圆角 ${m.radius}px，不符合主题规范`);
    m.shadow && m.shadow !== "none" ? ok("UI-05 浮层有阴影") : bad("UI-05 浮层无阴影");
    (daidai ? /4px 4px 0px/.test(m.shadow) : m.shadow.includes("inset"))
      ? ok("UI-05 主题投影在位")
      : bad("UI-05 浮层阴影不符合主题");
    m.shellShadow && m.shellShadow !== "none" ? ok("UI-05 外壳有 e1 贴地阴影") : bad("UI-05 外壳无阴影");
    m.maskBlur === "none" ? ok("UI-04 遮罩不带 blur（无双层模糊）") : bad(`遮罩带 blur: ${m.maskBlur}`);
    await c.close();
  }

  // —— 枚举原值不许渲染到界面上：「触发」列（`triggered_by` = manual/ci/schedule）
  //    与「状态」列（`status` = pending/running/passed/failed/error） ——
  //    这一条钉的是**接线**而不是译法：译法由 `src/lib/utils.ts` 与
  //    `statusBadge.test.ts` 的单测钉，这里钉的是「两个页面真的走了那层翻译」。
  //    触发列两处各自裸渲染过一次，改一处漏一处正是这种列的常见死法。
  {
    const c = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    await c.addInitScript(auth);
    const p = await c.newPage();
    console.log("\n枚举列中文化（原值不外泄）");

    // 先问后端有没有数据：库是空的时候表里一行都没有，断言会「因为没得可查」而全绿
    let recordCount = 0;
    try {
      const res = await fetch(`${API}/execution/records?limit=5`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      if (res.ok) {
        const body = await res.json();
        const rows = body.items ?? body.data ?? body;
        recordCount = Array.isArray(rows) ? rows.length : 0;
      }
    } catch {
      /* 后端没起：下面按「跳过」处理，不冒充通过 */
    }

    /** 读出某页里表头为 `head` 的那一列的所有单元格文本（找不到该列给 null）。 */
    const readColumn = async (head) =>
      p.evaluate((want) => {
        for (const table of document.querySelectorAll("table")) {
          const heads = [...table.querySelectorAll("thead th")];
          const idx = heads.findIndex((th) => (th.textContent || "").trim() === want);
          if (idx < 0) continue;
          return [...table.querySelectorAll("tbody tr")]
            .map((tr) => (tr.children[idx]?.textContent || "").trim())
            .filter((t) => t.length > 0);
        }
        return null;
      }, head);

    // 大小写敏感：触发的标签里「CI」是大写，状态没有同形歧义
    const COLUMNS = [
      {
        head: "触发",
        raw: ["manual", "ci", "schedule"],
        zh: new Set(["手动", "CI", "定时"]),
        source: "TRIGGER_LABEL",
      },
      {
        head: "状态",
        raw: ["pending", "running", "passed", "failed", "error"],
        zh: new Set(["待完成", "运行中", "通过", "失败", "错误"]),
        source: "StatusBadge 的 labels",
      },
    ];

    for (const path of ["/execution/records", "/dashboard"]) {
      await p.goto(`${URL}${path}`, { waitUntil: "domcontentloaded", timeout: 60000 });
      await p.waitForSelector("[data-app-shell]", { timeout: 60000 });
      await p.waitForTimeout(1200); // 等 SWR 把行填进来
      for (const col of COLUMNS) {
        const cells = await readColumn(col.head);
        if (cells === null) {
          bad(`${path} 找不到表头为「${col.head}」的列（列名改了？断言就失效了）`);
          continue;
        }
        if (cells.length === 0) {
          if (recordCount > 0) {
            bad(`${path} 后端有 ${recordCount} 条执行记录，表里却一行都没渲染出来`);
          } else {
            // 不冒充通过：库里没数据这条就是没验，明写出来
            console.log(`  ⚠ ${path}「${col.head}」列无样本（本机无执行记录，未验，不计入通过）`);
          }
          continue;
        }
        const leaked = cells.filter((t) => col.raw.includes(t));
        leaked.length === 0
          ? ok(`${path} ${cells.length} 行「${col.head}」列无英文枚举原值`)
          : bad(`${path}「${col.head}」列露出枚举原值：${[...new Set(leaked)].join(" / ")}`);
        const unknown = cells.filter((t) => !col.zh.has(t));
        unknown.length === 0
          ? ok(`${path}「${col.head}」列全在中文译名表内（${[...new Set(cells)].join(" / ")}）`)
          : console.log(
              `  ⚠ ${path}「${col.head}」列出现未收录的值：${[...new Set(unknown)].join(" / ")}` +
                `（原样透出是刻意的，但该去 ${col.source} 补一行）`,
            );
      }
    }
    await c.close();
  }

  await browser.close();
  console.log(fail === 0 ? "\n全部通过" : `\n${fail} 项未通过`);
  process.exit(fail === 0 ? 0 : 1);
})().catch((e) => {
  console.error("ERR", e.message);
  process.exit(1);
});
