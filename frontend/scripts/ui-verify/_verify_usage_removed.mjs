/**
 * 用量查询整条移除的 UI 取证（2026-08-18 业务定夺：供应商余额接口实际不可用）。
 *
 * 只断言"不存在"是危险的：页面没加载出来、Tab 没切过去、弹窗没开，缺失断言一样全绿。
 * 所以每条缺失断言都配一条"该留的还在"的正向断言当锚点——锚点不成立就说明我们
 * 压根不在正确的界面上，脚本必须失败而不是假通过。
 *
 * 走真登录、真建一条带 Key 的配置（这样表格有行、编辑弹窗有内容），最后删干净。
 * 前置：后端 3088 + 前端 3066 都在跑。用法：node _verify_usage_removed.mjs
 */
import { chromium } from "playwright-core";
import { realToken, seedScript } from "./_auth.mjs";

const WEB = "http://localhost:3066";
const API = "http://127.0.0.1:3088/api/v1";
const SUFFIX = Math.random().toString(36).slice(2, 8);
// 表格不显示配置名，只显示 提供商/模型/Base URL——拿模型名当行标记来定位。
const MODEL = `deepseek-chat-e2eusage-${SUFFIX}`;

const api = async (path, { method = "GET", body, token } = {}) => {
  const res = await fetch(API + path, {
    method,
    headers: { "Content-Type": "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  });
  const text = await res.text();
  if (!res.ok) throw new Error(`${method} ${path} → ${res.status} ${text.slice(0, 200)}`);
  return text ? JSON.parse(text) : null;
};

(async () => {
  const token = await realToken();
  const created = await api("/ai/llm-configs", {
    method: "POST",
    token,
    body: {
      name: `E2E 用量移除 ${SUFFIX}`,
      provider: "deepseek",
      model: MODEL,
      base_url: "https://api.deepseek.com/v1",
      api_key: "sk-e2e-usage-removed-key",
    },
  });
  const cfgId = created.data.id;
  console.log(`已建配置 id=${cfgId}（has_key=${created.data.has_key}）`);

  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 960 } });
  await ctx.addInitScript(seedScript({ token }));
  const p = await ctx.newPage();
  let fail = 0;
  const ok = (m) => console.log("  ✓", m);
  const bad = (m) => { console.log("  ✗", m); fail++; };
  /** 缺失断言 + 锚点：锚点不在就代表界面不对，缺失断言不算数。 */
  const gone = async (what, locator, anchorName, anchor) => {
    if ((await anchor.count()) === 0) return bad(`锚点「${anchorName}」都不在——界面不对，缺失断言不作数`);
    (await locator.count()) === 0 ? ok(`${what} 已移除（锚点「${anchorName}」在位）`) : bad(`${what} 仍在页面上`);
  };

  try {
    await p.goto(`${WEB}/ai/skills-market`, { waitUntil: "domcontentloaded", timeout: 90000 });
    await p.waitForSelector("[data-app-shell]", { timeout: 90000 });
    await p.getByRole("button", { name: /大模型配置/ }).click();
    await p.waitForSelector(`text=${MODEL}`, { timeout: 30000 });

    console.log("1) 表格:");
    const row = p.locator("tr", { hasText: MODEL }).first();
    await gone("表头「用量查询」列", p.locator("th", { hasText: "用量查询" }), "Key 列表头", p.locator("th", { hasText: /^Key$/ }));
    await gone("行内「查询用量」按钮", row.locator('[aria-label*="用量"], [title*="用量"]'), "行内编辑按钮", row.locator('[aria-label="编辑"]'));
    for (const label of ["设为默认", "编辑", "删除"]) {
      (await row.locator(`[aria-label="${label}"]`).count()) === 1
        ? ok(`行内「${label}」按钮未受牵连`)
        : bad(`行内「${label}」按钮丢了——删用量时误删了同排按钮`);
    }
    await p.screenshot({ path: "shots_usage_removed/1-table.png" });

    console.log("2) 编辑弹窗:");
    await row.getByRole("button", { name: /编辑/ }).first().click();
    await p.waitForSelector("text=编辑大模型配置", { timeout: 20000 });
    const dialog = p.locator('[role="dialog"]', { hasText: "编辑大模型配置" }).first();
    const anchorSwitch = dialog.locator('label:text-is("设为默认模型"), [aria-label="设为默认模型"]');
    await gone("「开启用量查询」开关", dialog.locator('text=/用量/'), "设为默认模型开关", anchorSwitch);
    await gone("弹窗内「查询用量」按钮", dialog.getByRole("button", { name: /用量/ }), "获取模型按钮", dialog.getByRole("button", { name: /获取模型/ }));
    for (const label of ["配置名称", "API 地址(必填)", "API Key(必填)", "自定义 User-Agent(可选)"]) {
      (await dialog.locator(`label:text-is("${label}")`).count()) === 1
        ? ok(`字段「${label}」仍在`)
        : bad(`字段「${label}」丢了`);
    }
    await p.screenshot({ path: "shots_usage_removed/2-edit-dialog.png" });

    console.log("3) 保存仍然能走通（删字段没把提交打坏）:");
    await dialog.locator('input').first().fill(`E2E 用量移除 ${SUFFIX} 改名`);
    await dialog.getByRole("button", { name: /^保存$/ }).click();
    await p.waitForSelector("text=编辑大模型配置", { state: "detached", timeout: 20000 }).then(
      () => ok("弹窗已关闭，保存请求未被 422 打回"),
      () => bad("保存后弹窗没关——PUT 可能失败了"),
    );

    console.log("4) 后端路由:");
    const code = await p.evaluate(async (base) => {
      const r = await fetch(`${base}/ai/llm-configs/query-usage`, { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
      return r.status;
    }, API);
    // 404 = 路径不存在；405 = 命中 /llm-configs/{cfg_id} 但 POST 不允许。两者都说明
    // query-usage 这个 POST 路由确实没了；200/401/403/422 才代表旧代码还在跑。
    [404, 405].includes(code) ? ok(`POST /ai/llm-configs/query-usage → ${code}（路由已删）`) : bad(`路由还活着：${code}`);
  } finally {
    await ctx.close();
    await browser.close();
    await api(`/ai/llm-configs/${cfgId}`, { method: "DELETE", token });
    console.log(`清理：已删除配置 ${cfgId}`);
  }

  console.log(fail === 0 ? "\n全部通过" : `\n${fail} 项失败`);
  process.exit(fail === 0 ? 0 : 1);
})();
