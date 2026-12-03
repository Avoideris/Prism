# UI 验收脚本（§6 基线 UI-18 / 分期 P0/P1/P2 取证）

对应需求基线 `docs/需求文档_整理.md` §6（macOS 磨砂玻璃简白）的截图矩阵与降级/性能实测。
**从 `frontend/` 目录运行**（脚本内截图输出路径为 `./shots_glass`，相对本目录）。

| 脚本 | 用途 | 对应验收项 |
|------|------|-----------|
| `_shoot_full.mjs` | 全页截图基线（UI-18 模板来源） | UI-18 |
| `_shoot_glass.mjs` | 6 代表页 × 明暗 × glass/solid = 24 张 + 正交性验证 | UI-18、UI-15 |
| `_shoot_p1.mjs` | P1 批次补拍（Popover/Tooltip/滚动条/状态药丸等） | UI-10、UI-18 |
| `_shoot_landing.mjs` | 新版产品首页截图：桌面/窄屏、明暗主题、完整首页与登录弹窗，共 8 张（产物放在 `/opt/Prism/ai/tmp/prism-homepage-shots/`） | 首页改版 |
| `_verify_p0.mjs` | P0 批次断言（默认主题、首屏无闪色、玻璃排除清单、**枚举列中文化**） | UI-01/02/03/07、§5.42 |
| `_verify_p1.mjs` | P1 批次断言 | UI-10/12 |
| `_verify_contrast.mjs` | 对比度截图取样实测（172 样本：明暗 × solid/glass × 3 页；默认只测默认方案，`--schemes=all` 覆盖 8 套，产 `ui12-contrast.json`） | UI-12 |
| `_check_glass_p2.mjs` | P2 实测：磨砂元素计数、深色玻璃、三通道降级、长表格 fps | UI-11/13/16 |
| `_verify_landing.mjs` | 门面页（`/login`）：产品首页结构与锚点、登录弹窗/校验/键盘操作、明暗切换持久化、8 套配色变量及窄屏布局 | 首页改版 |
| `_verify_shell_landing.mjs` | 外壳（侧栏/顶栏）对齐门面页设计语言：选中态三姿态几何、字号字重、顶栏圆角与弹层、抽屉、**命中态字色 8 套配色 × 明暗逐套量对比度** | UI-08 v3、UI-09 v3、UI-12、§5.38 |
| `_analyze.mjs` | 截图分析辅助 | — |
| `_shoot_artifact_preview.mjs` | Excel / XMind（新版 + 老版）产物预览真实截图（产 `shots_preview/`） | §5.30 产物库 |
| `_shoot_kb_rag.mjs` | AI 对话 RAG「引用来源」展开态截图（产 `shots_kb/`） | §3.2 / §1.8 |
| `_shoot_kb_search.mjs` | 知识库检索测试面板：混合 / 语义 / 全文三模式 + 双路分数（产 `shots_kb/`） | §3.2 / §1.8 |

## 功能门禁（按报障轮次追加）

这类脚本验的不是视觉，而是**只有在真浏览器里才看得出来**的功能语义（弹层、悬停/聚焦态、
输入框的 value、SSE 面板、矮视口姿态）——本仓 vitest 是 `environment: "node"`、没有 jsdom。

下表是**带 npm 别名**的那些，与 `package.json` 的 `ui:verify:*` 一一对应（21 支）。
**新增 / 改名别名时必须同步本表**——`src/lib/uiVerifyInventory.test.ts` 会红：
它从 `package.json` 反查别名指向的脚本是否存在、链上引用的别名是否存在、以及本表是否漏列。
目录里另有一批只直接 `node scripts/ui-verify/_verify_*.mjs` 跑的一次性取证脚本（`ls` 一览），
本表不覆盖。

| 脚本 | npm 别名 | 用途 | 对应条目 |
|------|----------|------|-----------|
| `_verify_notify_bell.mjs` | `ui:verify:notify` | 右上角铃铛（站内通知收件箱） | §5.24（§5.30/§5.38 各追加一节） |
| `_verify_artifact_delete.mjs` | `ui:verify:artifact` | Skills 产物库删除确认（源文件是否一起删） | §5.30 |
| `_verify_chat_diag.mjs` | `ui:verify:chatdiag` | 「本次生成诊断」的措辞：技能崩了要说崩了 | §5.27 |
| `_verify_report_shot.mjs` | `ui:verify:report` | 报告页点截图不跳空页、log 面板不空 | §5.29 |
| `_verify_api_fixture.mjs` | `ui:verify:fixture` | 接口夹具：入口 → 角标 → 执行提示 → 矮视口 | §5.39 |
| `_verify_db_verdict_clamp.mjs` | `ui:verify:dbverdict` | 库名留空 + 默认库不存在 → 不许判绿 | §5.39 D-5 |
| `_verify_env_default.mjs` | `ui:verify:envdefault` | 「新建执行」环境下拉默认值与代价说明 | §5.41 |
| `_verify_script_debug.mjs` | `ui:verify:scriptdebug` | 脚本「调试」：成功/失败/**跳过**三判定、中文变量状态、旧结果声明、只报变量名不报值、矮屏够得着、**不落库**；**JS 真的在跑**（quickjs）与**用例级前置那个入口** | §5.44 + §5.46 |
| `_verify_api_entry.mjs` | `ui:verify:apientry` | 接口管理三条新增入口（工具条／空态／模块行悬停 ＋）＋ 新建态不带上一个接口的残留 | §5.44 |
| `_verify_login_diag.mjs` | `ui:verify:logindiag` | 登录失败那句提示要指得到层：后端没起／后端内部炸／密码真错／连不上前端，四种各一句；密码错时**不许整页刷新**；**后端回信封时不再探测** + **30 秒超时**（这一节真等满 30 秒） | §5.45 + §5.46 |
| `_verify_perf_page.mjs` | `ui:verify:perf` | 性能测试页：线程组三个入参在界面上都是活的（并发/持续时间能拖、每秒启动按并发夹住）、加压比持续时间长时当场告警、界面填的参数真落库并读回、点「开始压测」指标区真出数且带上「引擎/加压」那行 | 性能测试（后端侧门禁 `backend/scripts/e2e_perf_run.py`） |
| `_verify_xhtml_report.mjs` | `ui:verify:xhtml` | pytest-xhtml 报告：报告链接在 :3066 真能点开（靠 `next.config.js` 的 `/html-reports/:path*` rewrite）、**中文用例名在渲染后 DOM 里真能读**（`data-jsonblob` 的两层转义）、兜底页自报家门 | §3.14 / §5.35 |
| `_verify_native_report.mjs` | `ui:verify:native` | 平台自绘 HTML 报告：能生成能打开、内联筛选脚本真在跑（点「失败」藏通过用例）、并发/降级路径也出得来报告 | §3.14 B3 |
| `_verify_ci_trigger.mjs` | `ui:verify:citrigger` | CI 触发页：Webhook 地址真能用（`webhook_url` 真回字段）、启停真落库（`PUT /ci/triggers/{id}` 存在）、失败真说话（不是裸 `await` 吞掉）、curl 样例给 `X-CI-Token` 头而不是 `?token=` | §5.47 |
| `_verify_script_library.mjs` | `ui:verify:scriptlib` | 接口管理 → 前置条件的「管理」入口：脚本库弹窗套弹窗不被裁（portal 到 body，不是编辑器面板的后代）、Esc 只关最上面那层、就地新增改删 | §5.48 |

> `_verify_script_debug.mjs` 会自己造一条带密值的项目变量（用来验"只报名字不回显值"），
> `finally` 里删掉；除此之外这两个脚本都不落任何数据——脚本模板"调试完不入库"正是它要证的事。

本次首页截图输出必须指向 `/opt/Prism/ai/tmp/`；截图脚本拒绝在项目目录内生成文件。

> 运行前提：前端 dev server 在 3066、后端在 **3088**（`_auth.mjs` 与各脚本里写死的就是 3088，
> 不是 8000——探端口时按这个数探，否则会以为后端没起而多开一个实例，两个进程压同一个 SQLite）。
> `_verify_contrast.mjs` 会用 `admin/admin123` 真登录换 token（可用 `ATP_USER` / `ATP_PWD` 覆盖）——
> 后端在跑时假 token 会被 401 拦截器踢到 `/login`，页面跳走就测不成。
> `_verify_landing.mjs` 反过来**要求匿名**（带 token 的 `/login` 会自己 replace 到 `/dashboard`），
> 它用 `seedScript({ anonymous: true })`，不需要后端。

```bash
npm run ui:verify           # 依次执行 P0/P1/P2 + 对比度 + 门面页 + 外壳
npm run ui:verify:p0        # 只执行指定阶段（下同）
npm run ui:verify:p1
npm run ui:verify:p2
npm run ui:verify:contrast  # 只跑 UI-12 对比度取样（默认方案；全 8 套加 --schemes=all）
npm run ui:verify:landing   # 只跑门面页门禁
npm run ui:verify:shell     # 只跑外壳（侧栏/顶栏）门禁
npm run ui:shots            # 生成玻璃主题截图矩阵
UI_SHOTS_DIR=/opt/Prism/ai/tmp/prism-homepage-shots npm run ui:shots:landing  # 生成门面截图（仅写入 AI 工作区）
npm run ui:verify:scriptdebug  # 脚本「调试」（造一条项目变量 + 一条用例，跑完各自删）
npm run ui:verify:apientry     # 接口管理三条「新增接口」入口 + 无残留回归
npm run ui:verify:logindiag    # 登录提示语指层（多数节靠 page.route 造，⑤ 要后端真在跑；⑦ 会等满 30 秒）
npm run ui:verify:citrigger    # CI 触发器：Webhook 地址真能用 + 启停真落库 + 失败真说话（造一条触发器，跑完删）
npm run ui:verify:scriptlib     # 脚本模板维护：接口/用例的前置条件里就地新增改删（玻璃档下弹窗套弹窗不被裁、Esc 只关最上面那层）
```
