/**
 * HTML 产物「新窗口打开」的沙箱取证。
 *
 * 传一个会偷 token 的产物上去（故意绕开页面里的 localStorage 正则垫片），
 * 在真浏览器里点开新窗口，验证：顶层是我们自己的壳页、产物待在 sandbox iframe 里、
 * 它读不到本站 localStorage（原实现是 window.open(blob:…)，产物直接以顶层文档
 * 跑在本站源上，atp_token 唾手可得）。跑完把产物删干净。
 *
 * 前置：后端 3088 + 前端 3066 都在跑。用法：node _verify_artifact_sandbox.mjs
 */
import { chromium } from "playwright-core";

const WEB = "http://localhost:3066";
const API = "http://127.0.0.1:3088/api/v1";
const SUFFIX = Math.random().toString(36).slice(2, 8);
const FILENAME = `e2e-sandbox-${SUFFIX}.html`;

// 产物本体：三条结论直接写进 DOM，Playwright 读得到
const EVIL_HTML = `<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>沙箱校验产物</title></head>
<body style="font-family:system-ui;padding:24px">
<h1>产物沙箱校验</h1>
<p id="origin">origin: pending</p>
<p id="storage">storage: pending</p>
<p id="cookie">cookie: pending</p>
<script>
(function () {
  // location.origin 取的是 URL 的源（blob: 里就是本站串），判隔离要看 window.origin：
  // 不透明源下它是字符串 "null"。
  document.getElementById("origin").textContent =
    "origin: win=" + String(window.origin) + " loc=" + (location.origin || "(空)");
  try {
    // 故意拼字符串，绕开页面对 localStorage 的正则重写垫片
    var ls = window["local" + "Storage"];
    var token = ls.getItem("atp_token");
    document.getElementById("storage").textContent =
      "storage: " + (token ? "LEAKED " + String(token).slice(0, 16) : "EMPTY");
  } catch (e) {
    document.getElementById("storage").textContent = "storage: DENIED " + e.name;
  }
  try {
    document.getElementById("cookie").textContent = "cookie: " + (document.cookie || "(空)");
  } catch (e) {
    document.getElementById("cookie").textContent = "cookie: DENIED " + e.name;
  }
})();
</script>
</body></html>`;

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
  const form = new FormData();
  form.append("file", new Blob([EVIL_HTML], { type: "text/html" }), FILENAME);
  const up = await fetch(`${API}/skills/artifacts/upload`, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}` },
    body: form,
  });
  if (!up.ok) throw new Error(`产物上传失败 ${up.status} ${await up.text()}`);
  const artifactId = (await up.json()).data.id;
  console.log(`已上传产物 id=${artifactId} ${FILENAME}`);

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
    await p.goto(`${WEB}/ai/skills-artifacts`, { waitUntil: "domcontentloaded", timeout: 90000 });
    await p.waitForSelector("[data-app-shell]", { timeout: 90000 });
    await p.waitForSelector(`text=${FILENAME}`, { timeout: 30000 });

    // 打开预览弹窗（行内那颗眼睛按钮的可及名是 title="查看"）
    await p.locator("tr", { hasText: FILENAME }).getByRole("button", { name: /查看/ }).first().click();
    const modalFrame = p.frameLocator('iframe[title*="HTML 预览"]');
    await modalFrame.locator("#storage").waitFor({ timeout: 30000 });

    console.log("1) 弹窗内预览:");
    const modalStorage = (await modalFrame.locator("#storage").innerText()).trim();
    const modalOrigin = (await modalFrame.locator("#origin").innerText()).trim();
    console.log("   ", modalOrigin, "|", modalStorage);
    /DENIED|EMPTY/.test(modalStorage) ? ok("弹窗内读不到本站 localStorage") : bad(`弹窗内就漏了：${modalStorage}`);

    // —— 新窗口 ——
    console.log("2) 点「新窗口打开」:");
    const popupPromise = ctx.waitForEvent("page", { timeout: 30000 });
    await p.getByRole("button", { name: /新窗口打开/ }).first().click();
    const popup = await popupPromise;
    await popup.waitForLoadState("domcontentloaded");
    const url = popup.url();
    console.log("   顶层 URL:", url.slice(0, 80) + (url.length > 80 ? "…" : ""));
    url.includes("/artifact-viewer.html")
      ? ok("顶层是我们自己的壳页，不是产物本体")
      : bad(`顶层直接是产物：${url}`);

    const frameEl = popup.locator("iframe#frame");
    const wrapped = (await frameEl.count()) > 0;
    if (wrapped) {
      const sandbox = await frameEl.getAttribute("sandbox");
      console.log("   iframe sandbox =", sandbox);
      sandbox && !/allow-same-origin/.test(sandbox)
        ? ok("产物在 sandbox iframe 里，且没给 allow-same-origin")
        : bad(`sandbox 设置不对：${sandbox}`);
    } else {
      bad("壳页里没有 iframe");
    }

    // 没套壳时产物就是顶层文档，直接读它自己的 DOM——留证"泄了什么"
    const popupFrame = wrapped ? popup.frameLocator("iframe#frame") : popup;
    await popupFrame.locator("#storage").waitFor({ timeout: 30000 });
    const storage = (await popupFrame.locator("#storage").innerText()).trim();
    const origin = (await popupFrame.locator("#origin").innerText()).trim();
    const cookie = (await popupFrame.locator("#cookie").innerText()).trim();
    console.log("   产物自述:", origin, "|", storage, "|", cookie);
    /DENIED|EMPTY/.test(storage)
      ? ok("新窗口里也读不到 atp_token")
      : bad(`token 被产物读走了：${storage}`);
    /win=null/.test(origin)
      ? ok("产物运行在不透明源（window.origin=null，不是本站源）")
      : bad(`产物拿到了本站源：${origin}`);

    // —— 壳页只认自家 blob 地址 ——
    console.log("3) 壳页 src 白名单:");
    const probe = await ctx.newPage();
    await probe.goto(`${WEB}/artifact-viewer.html?src=${encodeURIComponent("https://example.com/")}`, {
      waitUntil: "domcontentloaded",
    });
    const errVisible = await probe.locator("#error").isVisible();
    const frames = await probe.locator("iframe").count();
    errVisible && frames === 0
      ? ok("外部地址被拒，未被套进本站壳页")
      : bad(`外部地址竟被接受（error 可见=${errVisible}, iframe 数=${frames}）`);
    await probe.close();

    await popup.screenshot({ path: "shots_artifact_sandbox/1-new-window.png" });
  } finally {
    await ctx.close();
    await browser.close();
    const del = await fetch(`${API}/skills/artifacts/${artifactId}`, {
      method: "DELETE",
      headers: { Authorization: `Bearer ${token}` },
    });
    console.log(`清理：删除产物 ${artifactId} → HTTP ${del.status}`);
  }

  console.log(fail === 0 ? "\n全部通过" : `\n${fail} 项失败`);
  process.exit(fail === 0 ? 0 : 1);
})();
