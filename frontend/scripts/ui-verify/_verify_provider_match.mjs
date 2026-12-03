/**
 * §3.1「按用户输入反查供应商」的真实 UI 取证：认证字段 / API 格式两个输入是否真的驱动反查。
 *
 * 走真登录拿真 token（反查端点要鉴权），在真页面上改下拉，断言表单被套用/未被套用。
 * 前置：后端 3088 + 前端 3066 都在跑。用法：node _verify_provider_match.mjs
 */
import { chromium } from "playwright-core";

const WEB = "http://localhost:3066";
const API = "http://127.0.0.1:3088/api/v1";

const login = async () => {
  const res = await fetch(`${API}/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username: "admin", password: "admin123" }),
  });
  if (!res.ok) throw new Error(`登录失败 ${res.status}`);
  return (await res.json()).access_token;
};

(async () => {
  const token = await login();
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

  await p.goto(`${WEB}/ai/skills-market`, { waitUntil: "domcontentloaded", timeout: 90000 });
  await p.waitForSelector("[data-app-shell]", { timeout: 90000 });
  // 切到「大模型配置」Tab 再开新建弹窗
  await p.getByRole("button", { name: /大模型配置/ }).click();
  await p.getByRole("button", { name: /新增模型/ }).first().click();
  await p.waitForSelector("text=API 地址", { timeout: 20000 });

  const field = (label) => p.locator(`div:has(> label:text-is("${label}")) select, div:has(> label:text-is("${label}")) input`).first();
  const providerSel = field("提供商");
  const authSel = field("认证字段");
  const formatSel = field("API 格式");
  const urlInput = field("API 地址(必填)");
  const hint = p.locator("p", { hasText: /检测到：/ }).first();

  // —— 1. 两个输入存在，且默认与 openai 预设一致 ——
  console.log("1) 两个反查输入是否落地:");
  (await authSel.count()) ? ok("认证字段下拉存在") : bad("认证字段下拉缺失");
  (await formatSel.count()) ? ok("API 格式下拉存在") : bad("API 格式下拉缺失");
  const authOptions = await authSel.locator("option").allInnerTexts();
  const formatOptions = await formatSel.locator("option").allInnerTexts();
  console.log("   认证字段选项:", authOptions.join(" / "));
  console.log("   API 格式选项:", formatOptions.join(" / "));
  authOptions.some((t) => t.includes("x-api-key")) ? ok("含 x-api-key 选项") : bad("缺 x-api-key 选项");
  formatOptions.some((t) => t.includes("v1/messages")) ? ok("含 v1/messages 选项") : bad("缺 v1/messages 选项");

  // —— 2. 只改「认证字段」→ 反查命中 claude 并自动套用 ——
  console.log("2) 改认证字段 = x-api-key:");
  await authSel.selectOption("x-api-key");
  await p.waitForTimeout(1200);
  const prov = await providerSel.inputValue();
  const fmt = await formatSel.inputValue();
  const hintText = (await hint.count()) ? (await hint.innerText()).trim() : "(无提示)";
  console.log("   provider =", prov, "| api_format =", fmt);
  console.log("   提示:", hintText);
  prov === "claude" ? ok("已自动套用 claude 预设") : bad(`provider 应为 claude，实际 ${prov}`);
  fmt === "v1/messages" ? ok("API 格式同步为预设值 v1/messages") : bad(`api_format 应同步为 v1/messages，实际 ${fmt}`);
  /已自动套用/.test(hintText) ? ok("命中提示已展示") : bad("缺命中提示");
  await p.screenshot({ path: "shots_provider_match/1-auth-matched.png", fullPage: false });

  // —— 3. 自建网关地址 + 通用形态 → 不该被误判成官方供应商 ——
  console.log("3) 自建网关 + 通用形态（bearer + chat/completions）:");
  await providerSel.selectOption("custom");
  await urlInput.fill("http://192.168.1.9:8000/v1");
  await authSel.selectOption("bearer");
  await p.waitForTimeout(1200);
  const prov3 = await providerSel.inputValue();
  const url3 = await urlInput.inputValue();
  const hint3 = (await hint.count()) ? (await hint.innerText()).trim() : "(无提示)";
  console.log("   provider =", prov3, "| base_url =", url3);
  console.log("   提示:", hint3);
  prov3 === "custom" ? ok("未被误判，仍是自定义网关") : bad(`不该改成 ${prov3}`);
  url3 === "http://192.168.1.9:8000/v1" ? ok("自填地址未被预设覆盖") : bad(`地址被改写成 ${url3}`);
  /未识别/.test(hint3) ? ok("提示为未识别兜底") : bad(`提示不对：${hint3}`);

  // —— 4. 域名反查仍然生效（回归） ——
  console.log("4) 域名反查回归:");
  await urlInput.fill("https://api.deepseek.com/v1");
  await urlInput.blur();
  await p.waitForTimeout(1200);
  const prov4 = await providerSel.inputValue();
  const hint4 = (await hint.count()) ? (await hint.innerText()).trim() : "(无提示)";
  console.log("   provider =", prov4, "| 提示:", hint4);
  prov4 === "deepseek" ? ok("按域名命中 deepseek") : bad(`provider 应为 deepseek，实际 ${prov4}`);
  await p.screenshot({ path: "shots_provider_match/2-domain-matched.png", fullPage: false });

  await ctx.close();
  await browser.close();
  console.log(fail === 0 ? "\n全部通过" : `\n${fail} 项失败`);
  process.exit(fail === 0 ? 0 : 1);
})();
