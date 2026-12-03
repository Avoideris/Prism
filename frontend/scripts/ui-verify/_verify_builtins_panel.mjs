/**
 * 「变量与内置函数」弹窗：清单最后一条必须能完整看到。
 *
 * 用户报的症状是「发现没有显示全」——清单最后一条只露出第一行写法，说明与示例被切掉。
 * 真因不是内容太多，是**弹窗里有两个滚动容器**：清单自己 `max-h-[min(58vh,26rem)]`
 * 一个，Modal 的正文（`overflow-y-auto`）又一个。清单那个高度是凭空猜的，不知道自己
 * 上面还压着说明条与搜索框，于是整块面板比 Modal 正文高 → 清单的**下边缘落在正文可视区
 * 外面**。清单里再滚也只能把最后一条推到那条看不见的边缘上，永远差半截。
 *
 * 让它从"难受"变成"到不了"的是 `overscroll-contain`：清单滚到底之后滚轮**不会**传给
 * 外层，所以鼠标停在清单上时外层那个滚动条根本动不了——除非人想到去拖外层滚动条。
 *
 * 所以断言分两层：
 *   ① Modal 正文不许出现第二个滚动条（`scrollHeight == clientHeight`）——这是真因那一层；
 *   ② 只滚清单（模拟滚轮，overscroll-contain 下这就是人唯一能做的），最后一条的**三行**
 *      都要落在清单可视区与视口里——这是用户报的那一层。
 * 只写 ② 会被"人可以拖外层滚动条"糊过去；只写 ① 挡不住以后有人把 max-h 调小了又漂回来。
 *
 * 姿态按最坏的来：矮视口（1440x760）比宽屏更容易撞上，移动端 390 宽时说明条会折成很高
 * 一坨——三种姿态全过才算修好。
 *
 * 前置：前端 3066 + 后端 3088 都在跑，且至少有一个项目（要开接口编辑器）。
 * 用法：node scripts/ui-verify/_verify_builtins_panel.mjs
 */
import { chromium } from "playwright-core";
import { mkdirSync } from "node:fs";
import { realToken, seedScript } from "./_auth.mjs";

const BASE = "http://localhost:3066";
// 落在脚本自己旁边，不跟着调用者的 cwd 跑（其余取证脚本同一手法）
const SHOTS = new URL("./shots_builtins/", import.meta.url).pathname.replace(/^\//, "");
const DIALOG = '[role="dialog"][aria-label="变量与内置函数"]';

const POSES = [
  // 复现姿态：1080 屏 125% 缩放，CSS 视口就剩 ~700px 高——用户报障时就是这个姿态。
  // 临界点在 ~710px：再高一点清单被 26rem 收着、什么都不溢出，所以只测宽屏是测不出来的。
  { name: "用户姿态 1528x700（1080 屏 125% 缩放）", width: 1528, height: 700 },
  { name: "宽屏 1440x900", width: 1440, height: 900 },
  { name: "更矮 1280x620", width: 1280, height: 620 },
  { name: "移动端 390x844", width: 390, height: 844 },
];

let failed = 0;
const ok = (m, detail = "") => console.log("  ✓ " + m + (detail ? `  -> ${detail}` : ""));
const bad = (m, detail = "") => {
  console.log("  ✗ " + m + (detail ? `  -> ${detail}` : ""));
  failed += 1;
};

/** 打开接口编辑器里的「变量/函数」弹窗（弹窗套弹窗，正是用户截图里的姿态）。 */
async function openPanel(page) {
  await page.goto(`${BASE}/design/apis`, { waitUntil: "domcontentloaded", timeout: 90000 });
  const create = page.getByRole("button", { name: "新增接口" }).first();
  await create.waitFor({ timeout: 60000 });
  // 按钮在项目列表落地前是 disabled 的，点早了什么都不会发生
  for (let i = 0; i < 60 && (await create.isDisabled()); i += 1) await page.waitForTimeout(500);
  await create.click();
  const fx = page.getByRole("button", { name: "变量/函数" }).first();
  await fx.waitFor({ timeout: 60000 }); // ApiEditorModal 是 dynamic import
  await fx.click();
  await page.waitForSelector(DIALOG, { timeout: 30000 });
  await page.waitForSelector(`${DIALOG} [data-builtins-row]`, { timeout: 30000 });
  await page.waitForTimeout(400); // 清单请求落地后的重排
}

/**
 * 量一遍几何。
 *
 * 只滚清单、不碰外层：`overscroll-contain` 下滚轮停在清单上时人也只能做到这一步。
 * 「完整可见」按最后一条的**每个子行**分别判：整条 `div` 的 rect 可能因为内容溢出而
 * 比可视区大，逐行判才对得上"说明和示例看不见"这个症状。
 */
async function measure(page) {
  return page.evaluate((sel) => {
    const dlg = document.querySelector(sel);
    const panel = dlg.querySelector("[data-builtins-panel]");
    const list = dlg.querySelector("[data-builtins-list]");
    const body = panel.parentElement; // Modal 的正文滚动容器
    const rows = [...list.querySelectorAll("[data-builtins-row]")];
    const last = rows[rows.length - 1];

    list.scrollTop = list.scrollHeight; // 滚到底
    const lr = list.getBoundingClientRect();
    const lines = [...last.children[0].children].map((el) => {
      const r = el.getBoundingClientRect();
      return {
        text: (el.textContent || "").trim().slice(0, 28),
        bottom: Math.round(r.bottom),
        visible: r.top >= lr.top - 1 && r.bottom <= lr.bottom + 1 && r.bottom <= innerHeight + 1,
      };
    });

    return {
      viewport: { w: innerWidth, h: innerHeight },
      bodyOverflow: body.scrollHeight - body.clientHeight,
      bodyBottom: Math.round(body.getBoundingClientRect().bottom),
      listBottom: Math.round(lr.bottom),
      listHeight: list.clientHeight,
      listOverflow: list.scrollHeight - list.clientHeight,
      // 面板被收缩时该压的是清单，不是搜索框（h-8 的它实测会被压成 24px）
      searchHeight: Math.round(
        panel.querySelector("input").parentElement.getBoundingClientRect().height
      ),
      rows: rows.length,
      lastUsage: (last.querySelector("code")?.textContent || "").trim(),
      lines,
    };
  }, DIALOG);
}

const browser = await chromium.launch();
const token = await realToken();
mkdirSync(SHOTS, { recursive: true });

for (const pose of POSES) {
  console.log(`\n[${pose.name}]`);
  const ctx = await browser.newContext({ viewport: { width: pose.width, height: pose.height } });
  await ctx.addInitScript(seedScript({ token, theme: "dark", material: "solid" }));
  const page = await ctx.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message.slice(0, 200)));

  try {
    await openPanel(page);
    const m = await measure(page);
    const shot = `${SHOTS}/builtins-${pose.width}x${pose.height}.png`;
    await page.screenshot({ path: shot });
    console.log(
      `    视口=${m.viewport.w}x${m.viewport.h} 清单高=${m.listHeight} 可滚=${m.listOverflow} ` +
        `条目=${m.rows} 末条=${m.lastUsage}`
    );
    console.log(`    正文溢出=${m.bodyOverflow} 正文底=${m.bodyBottom} 清单底=${m.listBottom}`);

    if (m.bodyOverflow <= 1) ok("弹窗里只有清单一个滚动容器（正文不溢出）");
    else
      bad(
        "弹窗正文也在滚——两个滚动条套着，清单的下边缘在可视区外",
        `正文溢出 ${m.bodyOverflow}px，清单底 ${m.listBottom} > 正文底 ${m.bodyBottom}`
      );

    const cut = m.lines.filter((l) => !l.visible);
    if (cut.length === 0)
      ok(`清单滚到底后最后一条完整可见（${m.lines.length} 行）`, m.lastUsage);
    else
      bad(
        `最后一条被切掉 ${cut.length} 行`,
        cut.map((l) => `「${l.text}」bottom=${l.bottom}`).join(" / ")
      );

    if (m.rows > 0) ok(`清单渲染了 ${m.rows} 条`);
    else bad("清单是空的（后端 /design/builtins 没起来？）");

    if (m.searchHeight === 32) ok("搜索框没被压扁（32px）");
    else bad("搜索框被压扁了：面板收缩时该让清单变矮", `${m.searchHeight}px`);

    if (errors.length) bad("页面报错", errors.join(" | "));
    console.log(`    截图 ${shot}`);
  } catch (e) {
    bad(`${pose.name} 取证失败`, String(e).slice(0, 300));
  }
  await ctx.close();
}

// 常驻页签那份（fill=false，没有弹窗给它定高）：改的是同一个组件，顺手确认这条路没被带坏
console.log("\n[常驻页签 测试数据 → 内置函数]");
{
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  await ctx.addInitScript(seedScript({ token, theme: "dark", material: "solid" }));
  const page = await ctx.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message.slice(0, 200)));
  try {
    await page.goto(`${BASE}/project/data`, { waitUntil: "domcontentloaded", timeout: 90000 });
    await page.getByRole("button", { name: "内置函数" }).first().click({ timeout: 60000 });
    await page.waitForSelector("[data-builtins-row]", { timeout: 30000 });
    const m = await page.evaluate(() => {
      const list = document.querySelector("[data-builtins-list]");
      const doc = document.documentElement;
      return {
        listH: list.clientHeight,
        listOverflow: list.scrollHeight - list.clientHeight,
        rows: document.querySelectorAll("[data-builtins-row]").length,
        pageOverflowX: doc.scrollWidth - doc.clientWidth,
      };
    });
    await page.screenshot({ path: `${SHOTS}/builtins-tab-1440x900.png` });
    console.log(`    清单高=${m.listH} 可滚=${m.listOverflow} 条目=${m.rows}`);
    if (m.listH > 0 && m.listOverflow > 0) ok("页签里仍是清单自己滚（max-h 那条路没坏）");
    else bad("页签里的清单不滚了", `高=${m.listH} 可滚=${m.listOverflow}`);
    if (m.pageOverflowX === 0) ok("页面没有横向溢出");
    else bad("页面横向溢出", `${m.pageOverflowX}px`);
    if (errors.length) bad("页面报错", errors.join(" | "));
  } catch (e) {
    bad("常驻页签取证失败", String(e).slice(0, 300));
  }
  await ctx.close();
}

await browser.close();
console.log(failed === 0 ? "\n门禁通过" : `\n门禁未通过：${failed} 项`);
process.exit(failed === 0 ? 0 : 1);