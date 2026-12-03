import { chromium } from "playwright-core";
import { seedScript } from "./_auth.mjs";

const PAGE_URL = "http://localhost:3066/login";
const SCHEMES = ["art-design", "antd-pro", "indigo", "emerald", "coral", "ink", "corporate", "frost"];
const failures = [];
const check = (condition, message) => {
  console.log(`${condition ? "  ✓" : "  ✗"} ${message}`);
  if (!condition) failures.push(message);
};

async function openPage(browser, { theme = "light", scheme = "art-design", viewport, seedTheme = true } = {}) {
  const context = await browser.newContext({
    viewport: viewport ?? { width: 1440, height: 900 },
    colorScheme: theme,
    reducedMotion: "reduce",
  });
  const init = { anonymous: true, material: "solid", scheme, ...(seedTheme ? { theme } : {}) };
  await context.addInitScript(seedScript(init));
  const page = await context.newPage();
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("console", (message) => { if (message.type() === "error") errors.push(message.text()); });
  await page.goto(PAGE_URL, { waitUntil: "domcontentloaded", timeout: 60000 });
  await page.waitForSelector("[data-landing-cta]", { timeout: 60000 });
  return { context, page, errors };
}

(async () => {
  const browser = await chromium.launch();

  console.log("\n① 产品首页结构与导航");
  {
    const { context, page, errors } = await openPage(browser);
    const structure = await page.evaluate(() => ({
      title: document.querySelector("h1")?.textContent?.trim() ?? "",
      sections: [...document.querySelectorAll("main section")].map((section) => ({
        id: section.id,
        heading: section.querySelector("h2")?.textContent?.trim() ?? "",
      })),
      anchors: [...document.querySelectorAll("[data-landing-nav] a[href^='#']")].map((link) => ({
        href: link.getAttribute("href"),
        targetExists: !!document.querySelector(link.getAttribute("href")),
      })),
      ctaCount: document.querySelectorAll("[data-landing-cta]").length,
      themeToggleCount: document.querySelectorAll("[data-landing-theme-toggle]").length,
      videoCount: document.querySelectorAll("video").length,
      scrollX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    }));
    check(structure.title.includes("测试设计、执行与报告"), "首页有清晰的产品主标题");
    check(structure.sections.length >= 5, `首页包含完整分段（${structure.sections.length} 个 section）`);
    check(structure.anchors.length >= 3 && structure.anchors.every((item) => item.targetExists), "导航锚点都指向真实内容区");
    check(structure.ctaCount === 1, "首屏主 CTA 唯一且可定位");
    check(structure.themeToggleCount === 1, "明暗主题控件存在且唯一");
    check(structure.videoCount === 0, "新版首页不依赖旧球体视频");
    check(structure.scrollX === 0, "桌面视口没有横向溢出");
    check(errors.length === 0, `浏览器控制台无错误${errors.length ? `：${errors[0]}` : ""}`);
    await context.close();
  }

  console.log("\n② 登录模态、表单校验与键盘操作");
  {
    const { context, page } = await openPage(browser);
    await page.click("[data-landing-cta]");
    await page.waitForSelector("[data-landing-box]");
    const dialog = await page.evaluate(() => {
      const box = document.querySelector("[data-landing-box]");
      return {
        role: box?.getAttribute("role"),
        modal: box?.getAttribute("aria-modal"),
        labelled: !!document.getElementById(box?.getAttribute("aria-labelledby") ?? ""),
        focused: document.activeElement?.id,
        labels: document.querySelectorAll("[data-landing-form] label[for]").length,
      };
    });
    check(dialog.role === "dialog" && dialog.modal === "true" && dialog.labelled, "登录弹窗具有完整模态语义");
    check(dialog.focused === "landing-username" && dialog.labels === 2, "打开后焦点落在用户名框，两个字段均有标签");
    await page.locator('[data-landing-form] button[type="submit"]').click();
    check(await page.locator('[data-landing-form] [role="alert"]').count() === 2, "空表单提交会显示逐字段必填提示");
    await page.keyboard.press("Escape");
    await page.waitForSelector("[data-landing-box]", { state: "detached" });
    check(await page.evaluate(() => document.activeElement?.hasAttribute("data-landing-cta")), "Esc 关闭后焦点返回打开弹窗的 CTA");
    await page.click("[data-landing-nav] a:first-child");
    check(await page.locator("[data-landing-box]").count() === 1, "导航登录入口打开同一登录弹窗");
    await page.mouse.click(8, 8);
    await page.waitForSelector("[data-landing-box]", { state: "detached" });
    check(true, "点击遮罩可关闭弹窗");
    await context.close();
  }

  console.log("\n③ 明暗主题切换与持久化");
  {
    const { context, page, errors } = await openPage(browser, { seedTheme: false });
    const wasDark = await page.evaluate(() => document.documentElement.classList.contains("dark"));
    await page.click("[data-landing-theme-toggle]");
    await page.waitForFunction((expected) => document.documentElement.classList.contains("dark") === expected, !wasDark);
    const saved = await page.evaluate(() => localStorage.getItem("theme"));
    check(saved === (wasDark ? "light" : "dark"), `切换主题后持久化为 ${saved}`);
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.waitForSelector("[data-landing-cta]");
    const restored = await page.evaluate(() => document.documentElement.classList.contains("dark"));
    check(restored !== wasDark, "刷新后仍保持新主题");
    check(errors.length === 0, `主题流程无浏览器错误${errors.length ? `：${errors[0]}` : ""}`);
    await context.close();
  }

  console.log("\n④ 窄屏布局与配色适配");
  for (const width of [390, 768]) {
    const { context, page, errors } = await openPage(browser, { viewport: { width, height: 844 } });
    const state = await page.evaluate(() => ({
      overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
      headings: [...document.querySelectorAll("main h1, main h2")].every((el) => {
        const rect = el.getBoundingClientRect();
        return rect.left >= 0 && rect.right <= window.innerWidth + 1;
      }),
    }));
    check(state.overflow === 0 && state.headings, `${width}px 视口无水平溢出，标题在视口内`);
    await page.click("[data-landing-cta]");
    const box = await page.locator("[data-landing-box]").boundingBox();
    check(!!box && box.x >= 0 && box.x + box.width <= width && box.y >= 0 && box.y + box.height <= 844, `${width}px 视口登录框完整可见`);
    check(errors.length === 0, `${width}px 视口无浏览器错误${errors.length ? `：${errors[0]}` : ""}`);
    await context.close();
  }

  console.log("\n⑤ 现有色板变量兼容");
  for (const scheme of SCHEMES) {
    const { context, page } = await openPage(browser, { scheme });
    const colors = await page.evaluate(() => ({
      background: getComputedStyle(document.querySelector("[data-landing]")).backgroundColor,
      foreground: getComputedStyle(document.querySelector("h1")).color,
      cta: getComputedStyle(document.querySelector("[data-landing-cta]")).backgroundColor,
    }));
    check(colors.background !== "rgba(0, 0, 0, 0)" && colors.foreground !== "" && colors.cta !== "rgba(0, 0, 0, 0)", `${scheme} 色板可渲染背景、正文与 CTA`);
    await context.close();
  }

  await browser.close();
  console.log(failures.length ? `\n${failures.length} 项未通过` : "\n全部通过");
  if (failures.length) process.exit(1);
})().catch((error) => {
  console.error(error);
  process.exit(1);
});
