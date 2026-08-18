/**
 * 探测端点 Key 外发防护的 UI 取证：编辑既有配置时把 API 地址改到别的站点，
 * 「获取模型 / 查询用量」必须置灰并给出说明——后端会拒，UI 不该让按钮点得下去。
 *
 * 走真登录、真建一条配置（带 Key）、真页面上改地址，最后把配置删干净。
 * 前置：后端 3088 + 前端 3066 都在跑。用法：node _verify_probe_lock.mjs
 */
import { chromium } from "playwright-core";

const WEB = "http://localhost:3066";
const API = "http://127.0.0.1:3088/api/v1";
const SUFFIX = Math.random().toString(36).slice(2, 8);
const NAME = `E2E 探测锁 ${SUFFIX}`;
// 表格不显示配置名，只显示 提供商/模型/Base URL——拿模型名当行标记来定位。
const MODEL = `deepseek-chat-e2elock-${SUFFIX}`;

const api = async (path, { method = "GET", body, token } = {}) => {
  const res = await fetch(API + path, {
    method,
    headers: {
      "Content-Type": "application/json",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: body ? JSON.stringify(body) : undefined,
  });
  const text = await res.text();
  if (!res.ok) throw new Error(`${method} ${path} → ${res.status} ${text.slice(0, 200)}`);
  return text ? JSON.parse(text) : null;
};

(async () => {
  const token = (await api("/auth/login", { method: "POST", body: { username: "admin", password: "admin123" } }))
    .access_token;
  const created = await api("/ai/llm-configs", {
    method: "POST",
    token,
    body: {
      name: NAME,
      provider: "deepseek",
      model: MODEL,
      base_url: "https://api.deepseek.com/v1",
      api_key: "sk-e2e-probe-lock-key",
      usage_query_enabled: true,
    },
  });
  const cfgId = created.data.id;
  console.log(`已建配置 id=${cfgId}（has_key=${created.data.has_key}）`);

  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 960 } });
  await ctx.addInitScript(`(function(){try{
    localStorage.setItem('atp_token', ${JSON.stringify(token)});
    localStorage.setItem('atp_user', JSON.stringify({id:1,username:'admin',nickname:'Admin',roles:[],permissions:['*']}));
  }catch(e){}})();`);
  const p = await ctx.newPage();
  let fail = 0;
  const ok = (m) => console.log("  ✓", m);
  const bad = (m) => { console.log("  ✗", m); fail++; };

  try {
    await p.goto(`${WEB}/ai/skills-market`, { waitUntil: "domcontentloaded", timeout: 90000 });
    await p.waitForSelector("[data-app-shell]", { timeout: 90000 });
    await p.getByRole("button", { name: /大模型配置/ }).click();
    await p.waitForSelector(`text=${MODEL}`, { timeout: 30000 });

    // 打开这条配置的编辑弹窗
    await p.locator("tr", { hasText: MODEL }).getByRole("button", { name: /编辑/ }).first().click();
    await p.waitForSelector("text=编辑大模型配置", { timeout: 20000 });
    const dialog = p.locator('[role="dialog"]', { hasText: "编辑大模型配置" }).first();

    const field = (label) =>
      dialog
        .locator(`div:has(> label:text-is("${label}")) select, div:has(> label:text-is("${label}")) input`)
        .first();
    const urlInput = field("API 地址(必填)");
    // 必须锁在弹窗里：表格的「用量查询」列也有同名按钮，作用域搞错就会验错对象
    const discoverBtn = dialog.getByRole("button", { name: /获取模型/ }).first();
    const usageBtn = dialog.getByRole("button", { name: /查询用量/ }).first();
    const warn = dialog.locator("p", { hasText: /已保存的 Key 只能探测原地址/ }).first();

    // —— 1. 原地址（同源）：已存 Key 可用 ——
    console.log("1) 保持原地址（同源）:");
    (await urlInput.inputValue()) === "https://api.deepseek.com/v1"
      ? ok("回显了已保存的地址")
      : bad(`地址回显不对：${await urlInput.inputValue()}`);
    (await discoverBtn.isEnabled()) ? ok("获取模型可用（已存 Key 探自己的地址）") : bad("获取模型被误禁用");
    (await usageBtn.isEnabled()) ? ok("查询用量可用") : bad("查询用量被误禁用");
    (await warn.count()) === 0 ? ok("无需重填 Key，未出提示") : bad("同源却显示了重填提示");
    await p.screenshot({ path: "shots_probe_lock/1-same-origin.png" });

    // —— 2. 改到别的站点：置灰 + 提示 ——
    console.log("2) 地址改到 https://evil.example.com/v1:");
    await urlInput.fill("https://evil.example.com/v1");
    await urlInput.blur();
    await p.waitForTimeout(1200);
    (await discoverBtn.isDisabled()) ? ok("获取模型已置灰") : bad("获取模型仍可点——Key 会被发到该地址");
    (await usageBtn.isDisabled()) ? ok("查询用量已置灰") : bad("查询用量仍可点");
    if (await warn.count()) {
      ok(`提示已展示：${(await warn.innerText()).trim().slice(0, 60)}…`);
    } else {
      bad("缺少「需重填 Key」的说明，用户不知道为什么点不了");
    }
    await p.screenshot({ path: "shots_probe_lock/2-foreign-origin.png" });

    // —— 3. 只是换端口也算换源 ——
    console.log("3) 同域改端口 https://api.deepseek.com:8443/v1:");
    await urlInput.fill("https://api.deepseek.com:8443/v1");
    await urlInput.blur();
    await p.waitForTimeout(900);
    (await discoverBtn.isDisabled()) ? ok("端口不同也按换源处理") : bad("端口不同却仍放行");

    // —— 4. 自己重填 Key → 恢复可用 ——
    console.log("4) 换源后重填 API Key:");
    await field("API Key(必填)").fill("sk-my-own-key");
    await p.waitForTimeout(900);
    (await discoverBtn.isEnabled()) ? ok("自带 Key 后恢复可用") : bad("重填 Key 后仍不可用");
    (await warn.count()) === 0 ? ok("提示已消失") : bad("提示未消失");
    await p.screenshot({ path: "shots_probe_lock/3-own-key.png" });

    // —— 5. 地址改回原样 → 也恢复 ——
    console.log("5) 地址改回原样、清空 Key:");
    await field("API Key(必填)").fill("");
    await urlInput.fill("https://api.deepseek.com/v1");
    await urlInput.blur();
    await p.waitForTimeout(900);
    (await discoverBtn.isEnabled()) ? ok("回到同源后恢复可用") : bad("回到同源仍不可用");
  } finally {
    await ctx.close();
    await browser.close();
    await api(`/ai/llm-configs/${cfgId}`, { method: "DELETE", token });
    console.log(`清理：已删除配置 ${cfgId}`);
  }

  console.log(fail === 0 ? "\n全部通过" : `\n${fail} 项失败`);
  process.exit(fail === 0 ? 0 : 1);
})();
