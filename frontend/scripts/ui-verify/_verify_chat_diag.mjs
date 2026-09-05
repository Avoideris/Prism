/**
 * 「本次生成诊断」面板的措辞取证：技能崩了要说崩了，没走到模型别赖配置。
 *
 * 为什么必须造数验：这三句话只在**失败路径**上出现，而真让它们出现要么得把技能弄坏、
 * 要么得把所有大模型配置停掉——两件事都会污染真库。所以这里拦掉 `POST /ai/chat`，
 * 直接喂一段合成 SSE，把 diag 帧的三种组合逐一渲染出来，断言 DOM 里的实际文字。
 *
 * 钉的是这一轮修掉的两句假话：
 *   1. 技能中途崩了，面板照旧写「技能 X 已执行 · 原始输出 N 字」——读起来像技能跑完了，
 *      是别处出的问题；而实际上那 6163 字是残缺的。
 *   2. `attempts` 为空一律写「没有已启用的大模型配置可供尝试」——库里明明启用着两条、
 *      只是这一轮压根没走到模型调用。这句会把人推去查一个不存在的配置问题。
 *      后端新增的 `candidate_count` 就是为了分开这两种（0 = 真没有，非 0 = 没走到）。
 *
 * 前置：前端 3066 在跑；后端 3088 在跑（只用来登录 + 取一个真会话 id）。
 * 用法：node _verify_chat_diag.mjs
 */
import { chromium } from "playwright-core";
import { realToken, seedScript } from "./_auth.mjs";

const WEB = "http://localhost:3066";
const API = "http://127.0.0.1:3088/api/v1";

/** 造一段 SSE：技能前奏若干行 + 一帧 diag + [DONE]。 */
function sse(sessionId, lines, diag) {
  const frames = [
    JSON.stringify({ session_id: sessionId, model: null }),
    ...lines.map((t) => JSON.stringify({ txt: t })),
    JSON.stringify({ diag }),
  ];
  return frames.map((f) => `data: ${f}\n\n`).join("") + "data: [DONE]\n\n";
}

const CASES = [
  {
    name: "技能崩了 + 一条可用配置都没有",
    lines: ["已识别技能 fund-manager-alpha，开始执行：020639\n"],
    diag: {
      succeeded: null,
      model: null,
      attempts: [],
      candidate_count: 0,
      chars: 6163,
      duration_ms: 105800,
      skill: "fund-manager-alpha",
      skill_chars: 6163,
      skill_error: "技能执行失败：RuntimeError: 技能运行失败",
    },
    want: [
      "技能 fund-manager-alpha 中途失败 · 已产出 6163 字（残缺）",
      "技能执行失败：RuntimeError: 技能运行失败",
      "没有可用的大模型配置：启用着、且填了 Key 的一条都没有",
    ],
    reject: ["技能 fund-manager-alpha 已执行", "没有已启用的大模型配置可供尝试"],
  },
  {
    name: "技能崩了 + 有配置但这一轮没走到模型",
    lines: ["已识别技能 fund-manager-alpha，开始执行：020639\n"],
    diag: {
      succeeded: null,
      model: null,
      attempts: [],
      candidate_count: 2,
      chars: 6163,
      duration_ms: 105800,
      skill: "fund-manager-alpha",
      skill_chars: 6163,
      skill_error: "技能执行失败：RuntimeError: 技能运行失败",
    },
    want: ["这一轮没走到模型调用那一步"],
    // 库里有两条可用配置时说"一条都没有"就是假话
    reject: ["没有可用的大模型配置", "没有已启用的大模型配置可供尝试"],
  },
  {
    name: "技能正常跑完（反面：失败措辞不许常驻）",
    lines: ["已识别技能 fund-manager-alpha，开始执行：020639\n"],
    diag: {
      succeeded: "黑与白",
      model: "z-ai/glm-5.2",
      attempts: [{ name: "黑与白", provider: "custom", ok: true, error: "" }],
      candidate_count: 2,
      chars: 4445,
      duration_ms: 61000,
      skill: "fund-manager-alpha",
      skill_chars: 2317,
      skill_error: null,
    },
    want: ["技能 fund-manager-alpha 已执行 · 原始输出 2317 字", "实际使用：黑与白 · z-ai/glm-5.2"],
    reject: ["中途失败", "残缺", "没走到模型调用"],
  },
];

(async () => {
  const token = await realToken();
  // 真会话 id：合成流的头帧要绑一个真存在的会话，否则页面拉历史会 404
  const res = await fetch(`${API}/ai/sessions`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  const body = await res.json().catch(() => null);
  const sessionId = body?.data?.[0]?.id ?? body?.data?.items?.[0]?.id;
  if (!sessionId) {
    console.error("拿不到任何会话 id：先在 /ai/chat 发一句话再跑本脚本");
    process.exit(1);
  }

  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 960 } });
  await ctx.addInitScript(seedScript({ token, theme: "light", material: "solid" }));
  const page = await ctx.newPage();
  const fail = [];

  try {
    let current = CASES[0];
    await page.route("**/api/v1/ai/chat", async (route) => {
      await route.fulfill({
        status: 200,
        headers: { "content-type": "text/event-stream; charset=utf-8" },
        body: sse(sessionId, current.lines, current.diag),
      });
    });

    for (const c of CASES) {
      current = c;
      await page.goto(`${WEB}/ai/chat`, { waitUntil: "networkidle" });
      const input = page.locator("textarea");
      await input.click();
      await input.fill("020639");
      await input.press("Enter");

      const panel = page.locator("text=本次生成诊断").locator("..");
      await panel.waitFor({ state: "visible", timeout: 15_000 });
      const text = (await panel.innerText()).replace(/\s+/g, " ");
      console.log(`\n[${c.name}]\n  ${text}`);
      for (const w of c.want) {
        if (!text.includes(w.replace(/\s+/g, " "))) fail.push(`「${c.name}」缺少：${w}`);
      }
      for (const r of c.reject) {
        if (text.includes(r)) fail.push(`「${c.name}」不该出现：${r}`);
      }
    }
  } catch (err) {
    fail.push(`脚本异常：${err.message}`);
  }

  // 窄屏最坏姿态：报错串里带完整路径，一行几十个不可断的 ASCII 字符。
  // 这是 `break-words` 存在的唯一理由——少了它，弹窗内容会把整页撑出横向滚动条。
  try {
    const narrow = await ctx.newPage();
    const long =
      "技能执行失败：RuntimeError: 技能运行失败 " +
      "F:/Prism/backend/uploads/skills/fund-guy-skill/scripts/build_fund_report.py:262";
    await narrow.setViewportSize({ width: 390, height: 844 });
    await narrow.route("**/api/v1/ai/chat", async (route) => {
      await route.fulfill({
        status: 200,
        headers: { "content-type": "text/event-stream; charset=utf-8" },
        body: sse(sessionId, CASES[0].lines, { ...CASES[0].diag, skill_error: long }),
      });
    });
    await narrow.goto(`${WEB}/ai/chat`, { waitUntil: "networkidle" });
    const input = narrow.locator("textarea");
    await input.click();
    await input.fill("020639");
    await input.press("Enter");
    await narrow.locator("text=本次生成诊断").waitFor({ state: "visible", timeout: 15_000 });
    const overflow = await narrow.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth
    );
    console.log(`\n[390px 长报错串] 横向溢出 ${overflow}px`);
    if (overflow > 1) fail.push(`390px 下长报错串把页面撑出 ${overflow}px 横向滚动`);
    // 截面板本身，不截整页：整页会滚到最新气泡，把要看的那块留在折线以下
    const narrowPanel = narrow.locator("text=本次生成诊断").locator("..");
    await narrowPanel.scrollIntoViewIfNeeded();
    await narrowPanel.screenshot({ path: "scripts/ui-verify/out/chat-diag-390.png" });
  } catch (err) {
    fail.push(`窄屏取证异常：${err.message}`);
  }

  try {
    await browser.close();
  } catch {
    /* 已关 */
  }

  if (fail.length) {
    console.error("\n❌ 诊断面板措辞不对：");
    fail.forEach((f) => console.error("  - " + f));
    process.exit(1);
  }
  console.log("\n✅ 三种 diag 组合的措辞都对得上");
})();
