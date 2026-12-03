/**
 * AI 对话顶栏「选择大模型」的取证：选中项必须随请求上行，并绑定到会话。
 *
 * 为什么要用真浏览器抓请求体：这条链的坏法是**纯前端断头**——下拉能选、状态能变、
 * 切会话还会回显，唯独 `sendChatStream` 的请求体里没有 `llm_config_id`。后端
 * `POST /ai/chat` 一直是好的（带就绑、不带就按 is_default/priority 自选），
 * 所以后端单测、类型检查、接口文档全绿，页面上也看不出任何异常：用户选了 B，
 * 平台一路用 A 回答，还在顶栏把 B 显示得像生效了一样。
 * 只有在浏览器里点一遍、看真实上行的那个 JSON，才能证明它真的接上了。
 *
 * 断言两层：① 请求体带上了选中的 id；② 会话落库的 llm_config_id 等于该 id。
 * 只验 ① 不够——后端若忽略该字段，界面照样是假的。
 *
 * 前置：后端 3088 + 前端 3066 都在跑，且「大模型配置」里至少有 2 条 enabled。
 * 用法：node _verify_chat_model_bind.mjs
 */
import { chromium } from "playwright-core";
import { realToken, seedScript } from "./_auth.mjs";

const WEB = "http://localhost:3066";
const API = "http://127.0.0.1:3088/api/v1";

const api = async (token, path, init = {}) => {
  const r = await fetch(API + path, {
    ...init,
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json", ...(init.headers || {}) },
  });
  return (await r.json()).data;
};

(async () => {
  const token = await realToken();
  const fail = [];
  let createdSession = null;

  const configs = (await api(token, "/ai/llm-configs")).filter((c) => c.enabled);
  if (configs.length < 2) {
    console.log(`未通过：只有 ${configs.length} 条 enabled 配置，无法区分"选中项"与"默认项"`);
    process.exit(1);
  }
  // 刻意挑非默认的一条：选默认项时，即便字段没上行也会"碰巧"绑对，验不出问题。
  const target = configs.filter((c) => !c.is_default).at(-1) ?? configs.at(-1);
  console.log(`选定非默认配置 #${target.id} ${target.name} · ${target.model}`);

  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 960 } });
  await ctx.addInitScript(seedScript({ token, theme: "light", material: "solid" }));
  const page = await ctx.newPage();

  let sentBody = null;
  page.on("request", (req) => {
    if (req.method() === "POST" && req.url().includes("/api/v1/ai/chat")) {
      try {
        sentBody = JSON.parse(req.postData() || "{}");
      } catch {
        sentBody = { _unparsable: req.postData() };
      }
    }
  });

  try {
    await page.goto(`${WEB}/ai/chat`, { waitUntil: "networkidle" });
    await page.getByRole("button", { name: /新建对话/ }).click();
    await page.getByLabel("选择大模型").selectOption(String(target.id));
    const input = page.locator("textarea");
    await input.fill("顶栏模型绑定取证");
    await input.press("Enter");

    await page.waitForFunction(() => !document.body.innerText.includes("思考中"), null, { timeout: 180_000 })
      .catch(() => {});

    if (!sentBody) fail.push("没抓到 POST /ai/chat 请求");
    else if (sentBody.llm_config_id !== target.id) {
      fail.push(
        `请求体里的 llm_config_id 是 ${JSON.stringify(sentBody.llm_config_id)}，应为 ${target.id}` +
          `（字段集：${Object.keys(sentBody).join(", ")}）`
      );
    } else {
      console.log(`请求体已带 llm_config_id=${sentBody.llm_config_id}`);
    }

    const sessions = await api(token, "/ai/sessions");
    const bound = sessions.find((s) => s.title.includes("顶栏模型绑定取证"));
    createdSession = bound?.id ?? null;
    if (!bound) fail.push("会话列表里找不到本次取证会话");
    else if (bound.llm_config_id !== target.id) {
      fail.push(`会话 ${bound.id} 落库 llm_config_id=${bound.llm_config_id}，应为 ${target.id}`);
    } else {
      console.log(`会话 ${bound.id} 落库 llm_config_id=${bound.llm_config_id}`);
    }
  } catch (e) {
    fail.push(`异常：${e.message}`);
  } finally {
    await browser.close();
    if (createdSession) {
      await api(token, `/ai/sessions/${createdSession}`, { method: "DELETE" }).catch(() => {});
      console.log("（取证会话已清理）");
    }
  }

  if (fail.length) {
    console.log("\n未通过：");
    for (const f of fail) console.log("  - " + f);
    process.exit(1);
  }
  console.log("\n通过：顶栏选中的模型真的上行并绑定到了会话。");
})();
