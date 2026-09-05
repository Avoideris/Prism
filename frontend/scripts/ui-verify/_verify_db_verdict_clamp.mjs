/**
 * 「库名留空 + 默认库都不存在 → 判绿」这条结论在页面上的取证（§5.39 D-5）。
 *
 * 后端那条已经用 scripts/e2e_pg_verdict.py 钉过（真 psycopg2 + 假 PG 线协议）。这里要验的是
 * **页面上看得见的部分**：绿色分支的 message 是 `line-clamp` 的，而这条结论的末尾恰好是
 * 「请填写实际库名后再测一次」——用户下一步必须做的事。被剪掉的话，等于把可行动的那句话
 * 从 note 搬到 message 白搬一趟。所以断的不是"文案里有这几个字"，而是**那个 <p> 没有被裁**
 * （scrollHeight ≤ clientHeight + 1px 容差）。
 *
 * 视口按最坏姿态：1080@125% ≈ 700px 可视高，**且窄一档宽度**——clamp 是按行数裁的，
 * 列越窄行越多，宽视口上恒绿。
 *
 * 自带一个只说一句话的假 PostgreSQL（net + PG 线协议的 ErrorResponse），所以不依赖本机
 * 有没有真 PG。跑完把临时项目和临时库连接删干净。
 *
 * 前置：后端 3088 + 前端 3066 都在跑。用法：node _verify_db_verdict_clamp.mjs
 */
import net from "node:net";
import { chromium } from "playwright-core";

const WEB = "http://localhost:3066";
const API = "http://127.0.0.1:3088/api/v1";
const SUFFIX = Math.random().toString(36).slice(2, 8);
const CONN_NAME = `E2E 假PG ${SUFFIX}`;

const checks = [];
const ok = (name, pass, detail = "") => {
  checks.push({ name, pass, detail });
  console.log(`  ${pass ? "[OK]" : "[FAIL]"} ${name}${pass || !detail ? "" : `    实际：${detail}`}`);
};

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

/** PG 线协议 ErrorResponse：'E' + int32 长度 + (字段码 + 值\0)* + \0。C=3D000 是"库不存在"。 */
function errorResponse(dbname) {
  const fields = Buffer.concat(
    [
      ["S", "FATAL"],
      ["C", "3D000"],
      ["M", `database "${dbname}" does not exist`],
    ].map(([code, text]) => Buffer.concat([Buffer.from(code, "ascii"), Buffer.from(text, "utf8"), Buffer.from([0])])),
  );
  const payload = Buffer.concat([fields, Buffer.from([0])]);
  const head = Buffer.alloc(5);
  head.write("E", 0, "ascii");
  head.writeUInt32BE(payload.length + 4, 1);
  return Buffer.concat([head, payload]);
}

/** 只回一句"库不存在"的假 PG。TCP 分层探测那一发（连上就关、什么都不发）要能容忍。 */
function startFakePg() {
  return new Promise((resolve) => {
    const srv = net.createServer((sock) => {
      let buf = Buffer.alloc(0);
      sock.on("error", () => {});
      sock.on("data", (chunk) => {
        buf = Buffer.concat([buf, chunk]);
        if (buf.length < 8) return;
        if (buf.readUInt32BE(4) === 80877103) {
          sock.write("N"); // sslmode=prefer 先来这一发，回 N 退明文
          buf = buf.subarray(8);
          return;
        }
        const len = buf.readUInt32BE(0);
        if (buf.length < len) return;
        // 启动包体 = int32 协议版本 + "key\0value\0…\0"。版本那 4 字节里本身含 \0，
        // 忘了跳过就把 split 错开一位，症状是库名全解析成空。
        const parts = buf.subarray(8, len).toString("utf8").split("\0");
        const params = {};
        for (let i = 0; i + 1 < parts.length; i += 2) if (parts[i]) params[parts[i]] = parts[i + 1];
        sock.end(errorResponse(params.database || params.user || "?"));
        buf = Buffer.alloc(0);
      });
    });
    srv.listen(0, "127.0.0.1", () => resolve({ srv, port: srv.address().port }));
  });
}

(async () => {
  const { srv, port } = await startFakePg();
  console.log(`假 PostgreSQL :${port}（只回 3D000 database does not exist）`);

  const token = (await api("/auth/login", { method: "POST", body: { username: "admin", password: "admin123" } }))
    .access_token;
  const proj = await api("/projects", {
    method: "POST",
    token,
    body: { name: `【自检】判定裁切_${SUFFIX}`, description: "自检后即删" },
  });
  const conn = await api("/config/db-connections", {
    method: "POST",
    token,
    body: {
      project_id: proj.id,
      name: CONN_NAME,
      dialect: "postgresql",
      host: "127.0.0.1",
      port,
      username: "u",
      password: "p",
      database: "", // 关键：库名留空
    },
  });

  const browser = await chromium.launch();
  try {
    // 1080@125% ≈ 700px 可视高；宽度取窄一档，clamp 按行数裁，宽视口上恒绿
    const page = await browser.newPage({ viewport: { width: 1180, height: 700 } });
    await page.addInitScript(`localStorage.setItem('atp_token', ${JSON.stringify(token)});
localStorage.setItem('atp_user', ${JSON.stringify(JSON.stringify({ id: 1, username: "admin", nickname: "Admin", roles: [], permissions: ["*"] }))});`);
    await page.goto(`${WEB}/project/databases`, { waitUntil: "networkidle" });

    const row = page.locator("tr", { hasText: CONN_NAME }).first();
    // 先 waitFor 再断：表格是 React Query 拉的，networkidle 之后还可能没渲染上。
    // 不等就断会得到一条**假红**（后面 click 会自动等，所以只有这条前置在抖）。
    await row.waitFor({ timeout: 20_000 }).catch(() => {});
    ok("临时库连接出现在列表里", (await row.count()) > 0);

    // 点这一行的「测试」，等结论渲染出来
    await row.getByRole("button", { name: /测试/ }).click();
    const verdict = row.locator("p", { hasText: "请填写实际库名" }).first();
    await verdict.waitFor({ timeout: 30_000 });

    const badge = (await row.textContent()) || "";
    ok("结论是绿的（「可连接」而不是「连接失败」）", badge.includes("可连接") && !badge.includes("连接失败"), badge.slice(0, 80));

    const box = await verdict.evaluate((el) => {
      const cs = getComputedStyle(el);
      // `scrollHeight` vs `clientHeight` **测不出 -webkit-line-clamp 的裁切**：clamp 走的是
      // `display:-webkit-box`，被剪掉的行不算溢出内容，两个数一样大，断言恒绿（这条踩过）。
      // 唯一可靠的办法是拿一个**解除 clamp 的克隆**量一遍，比它和真身的高度。
      const clone = el.cloneNode(true);
      clone.style.cssText =
        `position:absolute;visibility:hidden;display:block;overflow:visible;-webkit-line-clamp:none;` +
        `width:${el.clientWidth}px;font:${cs.font};line-height:${cs.lineHeight};margin:0`;
      el.parentElement.appendChild(clone);
      const unclamped = clone.getBoundingClientRect().height;
      clone.remove();
      return {
        clamp: cs.webkitLineClamp,
        display: cs.display,
        lineHeight: cs.lineHeight,
        height: el.getBoundingClientRect().height,
        unclamped,
        width: el.clientWidth,
        text: el.textContent || "",
      };
    });
    console.log(
      `    message: 宽 ${box.width}px、行高 ${box.lineHeight}、clamp=${box.clamp}（${box.display}）` +
        `→ 实际高 ${box.height}px，解除 clamp 后 ${box.unclamped}px`,
    );
    ok(
      "可行动那句话没被 line-clamp 裁掉",
      box.height >= box.unclamped - 1,
      `解除 clamp 要 ${box.unclamped}px，实际只给了 ${box.height}px（末尾那句被剪了）`,
    );
    ok("结论里确实写着下一步该做什么", /请填写实际库名后再测一次/.test(box.text), box.text.slice(-40));

    const note = row.locator("p", { hasText: "已试默认库" }).first();
    ok("候选库清单在弱化那一档（note）里", (await note.count()) > 0);

    // 对照组：note 那段（候选库清单 + 原始报错 + SQLAlchemy 的链接）远超两行。
    // 它和 message 用的是同一个 `line-clamp-2`，所以这一测同时回答两件事：
    // clamp 在这一页到底裁不裁（裁 → note 会明显矮于解除后的高度），以及
    // 上面那条 message 的"没被裁"是真结论还是恒真断言。
    const noteBox = await note.evaluate((el) => {
      const cs = getComputedStyle(el);
      const clone = el.cloneNode(true);
      clone.style.cssText =
        `position:absolute;visibility:hidden;display:block;overflow:visible;-webkit-line-clamp:none;` +
        `width:${el.clientWidth}px;font:${cs.font};line-height:${cs.lineHeight};margin:0`;
      el.parentElement.appendChild(clone);
      const unclamped = clone.getBoundingClientRect().height;
      clone.remove();
      return { clamp: cs.webkitLineClamp, display: cs.display, height: el.getBoundingClientRect().height, unclamped };
    });
    console.log(
      `    note   : clamp=${noteBox.clamp}（${noteBox.display}）→ 实际高 ${noteBox.height}px，` +
        `解除 clamp 后 ${noteBox.unclamped}px`,
    );
    ok(
      "clamp 在这一页真的会裁（对照组：note 明显矮于解除后的高度）",
      noteBox.height < noteBox.unclamped - 1,
      `note 高 ${noteBox.height}px == 解除后 ${noteBox.unclamped}px，说明 clamp 是空转的，` +
        `上面那条「没被裁」也就不是结论`,
    );

    await page.screenshot({ path: "scripts/ui-verify/out/db-verdict-clamp.png", fullPage: false });
    console.log("    截图：scripts/ui-verify/out/db-verdict-clamp.png");
  } finally {
    await browser.close();
    await api(`/config/db-connections/${conn.id}`, { method: "DELETE", token }).catch(() => {});
    await api(`/projects/${proj.id}`, { method: "DELETE", token }).catch(() => {});
    srv.close();
  }

  const bad = checks.filter((c) => !c.pass).length;
  console.log(bad ? `\n${bad} 条未通过` : "\n全部通过");
  process.exit(bad ? 1 : 0);
})().catch((e) => {
  console.error("脚本自身出错：", e);
  process.exit(1);
});
