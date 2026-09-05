/**
 * 报告页取证：点截图不许再跳一个打不开的页，log 面板不许再是 "No log output captured."。
 *
 * 用户报的两件事根因各自独立，但都只在**真报告的浏览器里**才看得出来，所以只能这样验：
 *   ① 报告用 `--self-contained-html` 出，截图被内联成 `data:image/png;base64,...`，
 *      而 pytest-xhtml 的点击处理是 `window.open(那串 data URI, '_blank')`——浏览器
 *      从 Chrome 60 起禁止顶层窗口导航到 data: URL，点下去只得到一个打不开的标签页。
 *      这里把 `window.open` 换成探针挂进页面：一次调用都不许有（光看"没开新页"不算
 *      证明，得证明那个处理**压根没跑到**），同时页内放大层必须真的起来。
 *   ② log 面板此前永远空着：平台的执行不经 print/logging，pytest 一个字都没捕到。
 *      现在由 `report_detail.render_case_log` 走 `report.sections` 递进去。
 *
 * 造数方式：直接用后端的生产代码路径出一份探针报告（真 pytest + pytest-xhtml +
 * 平台的 extras 插件 + `_attach_html_report`），落到 record-999001 下，再经 3066 的
 * `/html-reports` rewrite 打开——和用户点「测试报告」走的是同一条 URL。不去触发一次
 * 真执行是因为那要现成的 UI 用例、装好的 Playwright 浏览器和 workers=1，取证脚本
 * 不该赌这些；而报告的浏览器行为只由「报告 HTML + 注入的脚本」决定，与谁生成的无关。
 *
 * 前置：前端 3066 在跑；后端 3088 在跑（静态 /html-reports 由它伺服）。
 * 用法：node _verify_report_shot.mjs
 */
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { chromium } from "playwright-core";

const WEB = "http://localhost:3066";
const BACKEND = "F:/Prism/backend";
const PYTHON = "F:/Prism/venv/Scripts/python.exe";
const RECORD_ID = 999001;
const REPORT_URL = `${WEB}/html-reports/record-${RECORD_ID}/report.html`;
const OUT = "scripts/ui-verify/out";

/** 用后端生产代码出一份探针报告，返回报告文件的绝对路径。 */
function buildProbeReport() {
  const code = `
import os, struct, sys, zlib
sys.path.insert(0, ".")

from app.models.execution import ExecutionRecord
from app.runner import pytest_driver
from app.runner.pytest_driver import ExecSession, run_session
from app.services import html_report
from app.services.exec_engine import _attach_html_report

RECORD_ID = ${RECORD_ID}


def png(w, h, rgb):
    """就地合成一张纯色 PNG。

    不去库里捞真截图：那要赌 uploads 下正好留着一张，捞不到就白跑一趟；
    而这一步要验的是"内联成 data: URI 的图能不能点开"，图的内容无关。
    """
    raw = b"".join(b"\\x00" + bytes(rgb) * w for _ in range(h))

    def chunk(tag, data):
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    return (
        b"\\x89PNG\\r\\n\\x1a\\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


target = html_report.report_path(RECORD_ID)
os.makedirs(os.path.dirname(target), exist_ok=True)
shot = os.path.join(os.path.dirname(target), "probe-shot.png")
with open(shot, "wb") as f:
    f.write(png(480, 300, (32, 148, 156)))

RESULT = {
    "case_id": 8,
    "name": "登录冒烟",
    "status": "failed",
    "duration_ms": 1234,
    "case_type": "ui",
    "extracted": {"token": "T" * 40, "order_no": "SN-1"},
    "teardown": {"status": "ok", "duration_ms": 12, "message": "已执行 2 条清理 SQL"},
    "steps": [
        {
            "name": "1. 点击 登录按钮",
            "status": "failed",
            "duration_ms": 523,
            "action": "click",
            "locator": "//button[@id='login']",
            "value": "admin",
            "error": "元素不可见\\n等待 5s 超时",
            "assertions": [
                {"type": "visible", "expected": "可见", "actual": None,
                 "status": "failed", "error": "等待超时"}
            ],
            "artifacts": [
                {"type": "screenshot", "name": "probe-shot.png",
                 "path": shot, "url": "/uploads/ui-screenshots/probe-shot.png"}
            ],
        }
    ],
}

pytest_driver.exec_case = lambda s, cd: dict(RESULT)
session = ExecSession(cases=[{"id": 8, "name": "登录冒烟", "case_type": "ui"}], case_map={})
info = run_session(session, None, target, "执行 #%d · 截图取证" % RECORD_ID)
if not info.get("html_report"):
    raise SystemExit("没出 pytest-xhtml 报告（engine=%s），后端环境缺 pytest-xhtml？" % info.get("engine"))

record = ExecutionRecord(id=RECORD_ID, name="截图取证")
_attach_html_report(record, info)
print(record.report_html_kind, target, sep="|")
`;
  const file = join(tmpdir(), `prism_probe_report_${process.pid}.py`);
  writeFileSync(file, code, "utf8");
  try {
    const out = execFileSync(PYTHON, [file], {
      cwd: BACKEND,
      encoding: "utf8",
      env: { ...process.env, PYTHONIOENCODING: "utf-8" },
      stdio: ["ignore", "pipe", "pipe"],
    });
    const line = out.trim().split("\n").pop().trim();
    const [kind, path] = line.split("|");
    if (kind !== "xhtml") throw new Error(`报告类型不是 xhtml 而是 ${kind}`);
    return path;
  } finally {
    rmSync(file, { force: true });
  }
}

function purgeProbeReport() {
  try {
    execFileSync(
      PYTHON,
      ["-c", `import sys;sys.path.insert(0,".");from app.services import html_report;html_report.purge_report(${RECORD_ID})`],
      { cwd: BACKEND, env: { ...process.env, PYTHONIOENCODING: "utf-8" }, stdio: "ignore" }
    );
  } catch {
    /* 清不掉就留着，下次同 id 会覆盖 */
  }
}

/** 让第一条结果处于展开态：截图区与 log 面板都在 `.extras-row` 里。
 *
 * 不能无脑点一下 `.collapsible`：那是**开关**，而失败的用例默认就是展开的
 * （通过的才折叠），闭眼点一下等于把要看的东西关起来。
 */
async function ensureExpanded(page) {
  const img = page.locator(".media img").first();
  if (await img.isVisible()) return;
  await page.locator(".collapsible").first().click();
  await img.waitFor({ state: "visible", timeout: 10_000 });
}

(async () => {
  const fail = [];
  mkdirSync(OUT, { recursive: true });

  let reportPath;
  try {
    reportPath = buildProbeReport();
    console.log(`探针报告：${reportPath}`);
  } catch (err) {
    console.error("造报告失败（后端 venv 里有 pytest-xhtml 吗？）：\n" + (err.stdout || "") + (err.stderr || err.message));
    process.exit(1);
  }
  if (!existsSync(reportPath)) {
    console.error("报告文件没落地：" + reportPath);
    purgeProbeReport();
    process.exit(1);
  }

  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 960 } });
  // 把 window.open 换成探针：只看"有没有开新页"证明不了插件那行没跑
  // （被拦时它也不开新页），得直接数调用次数。
  await ctx.addInitScript(() => {
    window.__openCalls = [];
    window.open = (...args) => {
      window.__openCalls.push(String(args[0] ?? "").slice(0, 60));
      return null;
    };
  });
  const page = await ctx.newPage();

  try {
    const res = await page.goto(REPORT_URL, { waitUntil: "networkidle" });
    if (!res || res.status() !== 200) {
      throw new Error(`报告打不开（${res ? res.status() : "无响应"}）：3088 后端在跑吗？`);
    }

    // 展开那条用例：截图区与 log 面板都在展开后的行里
    await ensureExpanded(page);

    // ---- ② log 面板 ----
    const log = page.locator(".log").first();
    if (!(await log.count())) {
      fail.push("展开后没有 .log 面板，报告结构变了");
    } else {
      const text = await log.innerText();
      console.log(`\n[log 面板] ${text.length} 字符\n${text.split("\n").slice(0, 8).join("\n")}`);
      if (text.includes("No log output captured.")) fail.push("log 面板还是空的");
      for (const token of [
        "执行日志",
        "用例「登录冒烟」#8",
        "[1/1] 失败 · 523 ms · 1. 点击 登录按钮",
        "click //button[@id='login'] = admin",
        "元素不可见",
        "已执行 2 条清理 SQL",
      ]) {
        if (!text.includes(token)) fail.push(`log 面板缺少：${token}`);
      }
      if (text.includes("T".repeat(40))) fail.push("提取到的令牌明文进了 log 面板");
      if (!text.includes("TTTT****TTTT")) fail.push("令牌没按敏感词打码");
    }

    // ---- ① 点截图 ----
    const img = page.locator(".media img").first();
    await img.waitFor({ state: "visible", timeout: 10_000 });
    const src = await img.getAttribute("src");
    console.log(`\n[截图] src=${(src || "").slice(0, 40)}…`);
    if (!(src || "").startsWith("data:image/")) {
      fail.push(`截图不是内联 data: URI（${(src || "").slice(0, 40)}），本条取证的前提没了`);
    }

    const popupPromise = ctx.waitForEvent("page", { timeout: 3000 }).catch(() => null);
    await img.click();
    const popup = await popupPromise;
    if (popup) {
      fail.push(`点截图又开出了新页面：${popup.url().slice(0, 60)}`);
      await popup.close().catch(() => {});
    }
    const openCalls = await page.evaluate(() => window.__openCalls);
    if (openCalls.length) {
      fail.push(`插件的 window.open 还是跑了：${JSON.stringify(openCalls)}`);
    }

    const boxes = await page.locator("#atpd-lightbox").count();
    if (boxes !== 1) fail.push(`页内放大层有 ${boxes} 个（应当恰好 1 个）`);
    const box = page.locator("#atpd-lightbox");
    await box.waitFor({ state: "visible", timeout: 5000 }).catch(() => {
      fail.push("点了截图但页内放大层没起来");
    });

    const big = box.locator("img");
    const loaded = await big.evaluate((el) => el.naturalWidth).catch(() => 0);
    console.log(`[放大层] 图片实际宽 ${loaded}px`);
    if (loaded < 100) fail.push(`放大层里的图没真加载（naturalWidth=${loaded}）`);
    const dl = box.locator("a");
    const download = await dl.getAttribute("download");
    if (download === null) {
      fail.push("没有 download 属性，data: URI 连另存都做不到");
    } else if (!download.endsWith(".png")) {
      fail.push(`下载名不是 .png：${download}`);
    }
    // 放大层要标明这是哪一步的截图 —— 插件给的 .media__name 就是步骤标签
    const boxText = await box.innerText();
    console.log(`[放大层] 标注「${boxText.split("\n")[0]}」· 下载名 ${download}`);
    if (!boxText.includes("点击 登录按钮")) {
      fail.push(`放大层没标明是哪一步的截图：${boxText.slice(0, 60)}`);
    }
    await box.screenshot({ path: `${OUT}/report-shot-lightbox.png` });

    // Esc 关掉
    await page.keyboard.press("Escape");
    await page.waitForTimeout(200);
    if (await box.isVisible()) fail.push("按 Esc 关不掉放大层");

    // 点空白处也要能关（背景蒙层是最顺手的关闭方式）
    await img.click();
    await box.waitFor({ state: "visible", timeout: 5000 });
    await page.mouse.click(30, 30);
    await page.waitForTimeout(200);
    if (await box.isVisible()) fail.push("点空白处关不掉放大层");
  } catch (err) {
    fail.push(`脚本异常：${err.message}`);
  }

  // 窄屏最坏姿态：480px 宽的图放进 390px 视口。
  // 只能比**增量**：pytest-xhtml 自己那张结果表压根不响应式，390px 下本来就横向溢出，
  // 拿绝对值断言等于把插件的老问题记到这一层头上。要守的是「放大层不再多撑一分」。
  try {
    const narrow = await ctx.newPage();
    await narrow.setViewportSize({ width: 390, height: 844 });
    await narrow.goto(REPORT_URL, { waitUntil: "networkidle" });
    await ensureExpanded(narrow);
    const measure = () =>
      narrow.evaluate(
        () => document.documentElement.scrollWidth - document.documentElement.clientWidth
      );
    const before = await measure();
    await narrow.locator(".media img").first().click();
    const box = narrow.locator("#atpd-lightbox");
    await box.waitFor({ state: "visible", timeout: 5000 });
    const after = await measure();
    console.log(`\n[390px] 横向溢出 ${before}px → ${after}px（报告自带的表本就溢出）`);
    if (after > before + 1) {
      fail.push(`390px 下放大层又多撑出 ${after - before}px 横向滚动`);
    }
    await narrow.screenshot({ path: `${OUT}/report-shot-390.png` });
  } catch (err) {
    fail.push(`窄屏取证异常：${err.message}`);
  }

  await browser.close().catch(() => {});
  purgeProbeReport();

  if (fail.length) {
    console.error("\n❌ 报告页取证不通过：");
    fail.forEach((f) => console.error("  - " + f));
    process.exit(1);
  }
  console.log("\n✅ 点截图页内放大（一次 window.open 都没有）+ log 面板有真日志");
})();
