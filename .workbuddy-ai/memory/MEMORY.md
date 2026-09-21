# Prism 项目长期记忆（规则索引）

> 只放硬规则；现场见 `MEMORY-DETAIL.md`，清单见 `docs/项目任务清单_2026-09-13.md`。
> **整份注入、超限静默截断（约 10KB，从末尾截 → 最新写的先丢）** → 加内容前先压缩、整节迁 DETAIL 只留指针。

## 环境
- 后端**必须**用仓内 venv `F:\Prism\venv\Scripts\python.exe`。**前端三口径**：`tsc --noEmit` / `vitest run`（**带 junitxml**）/ `next build`（**必须** `CODEBUDDY_SAFE_DELETE_BULK_THRESHOLD=100000`）；**`tsc` 与 `build` 不可并行**（TS6053）。候选树先 `rm -rf .next-prod`（旧产物 → 假红）。
- **Git 远程唯一权威 `https://github.com/Avoideris/Prism.git`（`origin`）**。代码改完必须 `git commit -- <paths>` 再 `git push origin master`（`.git/hooks/post-commit` 自动推；失败要当面报）。**点目录不入库**：`.claude/` `.superpowers/` `.workbuddy-ai/` 及本机工具态（见 `.gitignore`）；白名单仅 `.gitignore` / `.github/` / `*.env.example` / `.env.docker.example` / `.dockerignore` / `.eslintrc.json` / alembic `.keep`。
- **迁移文件必须进 git**（`test_migration_chain.py` **只查磁盘** → 本地全绿 ≠ HEAD 可部署）。判可部署性见 DETAIL。

## 测试与回归
- 全量**分批跑**（≤20 文件）+ **一律 `--junitxml`**；真机用例 `-m "not real_machine"`；`--basetemp` 指工作区**不要用**。
- **汇总行被吞是常态** → 别从 stdout 解析失败名。**junitxml 用 `ElementTree`、别用正则**（**自闭合** `<testcase/>` 会被正则误吞）。
- **宿主垫片（`PYTHONPATH` 的 `genie-safe-delete`）经 `build_child_env` 进子进程** → 吞汇总行、**中断用例自己的 `unlink()`**、墙钟门禁假红。**对策：跑 pytest 一律前置 `PYTHONPATH=`**。见 DETAIL。
- 有 0~3 个**负载型 flake** → 判读前先**单独复跑**（**同样要清 `PYTHONPATH`**，否则复跑自带伪影）。
- **跨会话读同一行必须 `db.expire_all()`**；等异步任务**先落库再置标志位**。

## 强约束
- `tests/test_child_env_guard.py` 是 **AST 守卫**（`subprocess.run/Popen` **调用点**须 `env=build_child_env(...)`）；**禁止把 `subprocess.run` 当参数传递**。
- `tests/test_skill_contract.py`：坏契约**必须报错，不得静默降级**。
- 源码扫描守卫用 `ast.parse`，**别在原文搜字符串**；判据别用裸 `includes`（用 `(?![A-Za-z0-9-])`，**不排除 `:`**）。**判据要先被变异打过**（"0 红"先分清**变异无效**还是判据漏输入）。
- **接线类源码守卫（TSX 无 parser）必须连注释与字符串一起剥**，并补**反向判据**防"剥过头"（细则见 DETAIL）。
- 删私有函数前先 `grep -rn "_xxx" tests/`。**同一文件多处编辑必须串行**，改一处 grep 一处。

## API 权限（§1.1/§1.1b）
- 权限点**唯一权威** `frontend/src/config/permissions.ts`（与 `seed.py::DEFAULT_MENUS` 对齐）；受管前缀权威 `test_rbac_guards.py::GUARDED_PREFIXES`（**14 / 150**）。**新增业务路由必须接守卫**。
- **权限点漏进词表 = 除超管外所有人都看不到这个菜单**；测试**从 `permissions.ts` 解析**，别硬编码第二份。
- **权限点按「端点域」切，不按「页面」切**（AI 对话页需 `ai:manage`+`kb:manage`+`skill:manage`）；**发版要给存量角色补勾这 4 个点**（`audit:view` **无种子**）。
- **刻意只有登录校验**：`dashboard`、`notifications`。`seed._seed_menus` 的 `required_permission` **自愈只补 `None`**。
- **token 鉴权端点必须不接守卫**：`POST /ci/trigger`、`POST /design/recordings/{id}/upload`。

## 沙箱与子进程 / 前后置脚本（§1.2 · §1.5）
- 跑用户代码的子进程**一律经 `core/skill_sandbox.py`**；**进程树收尾统一 `core/process_tree.kill_tree`**；**POSIX 不要设 `RLIMIT_NPROC`**；**沙箱必须可降级**（只降级不抛错）。
- **语言表只有一份**：`runner/precondition.py::PRE_LANGS` + `is_known_lang`/`is_js`；**别在别处再写字面量元组**。
- **四个调用点**（用例级/接口级/压测/调试端点）**遇到不认识的语言一律留痕，不许静默 `return`**；`js` 是历史别名**不能删**。
- JS 走 QuickJS（**硬依赖**）；沙箱无 `require`/`setTimeout`/`fetch`；`set_time_limit` 单位是**秒**。

## 异步执行队列（§1.3）
- 队列就是 `execution_records`（`status=queued`）；`exec_queue.worker_loop()` 由 `lifespan` 常驻，**`recover_on_startup()` 必须先于 worker 起**。
- **新增异步执行路径一律 `enqueue(...)`**，不要回到 `asyncio.create_task`；**重试只覆盖基础设施失败**。
- `status` 加值 → 前端 `StatusBadge` 的 `map`/`dot`/`labels` **三处都要补**（`queued` **不进 `live`**）。

## 敏感字段加密（§1.4）
- `core/crypto.py` 四件套别混用；**判"要不要加密"绝不能用"能不能解开"**。**数据迁移必须幂等**（开发库**永远不跑 alembic** → `lifespan` 启动回填是唯一收口点）。细则见 DETAIL §1.4。

## 报告产物生命周期（§1.6）
- **唯一来源 `services/report_lifecycle.REPORT_ROOTS`**；**别手写路径拼接**（见 DETAIL §1.6）。
- **报告根是相对路径、按 CWD 解析** → `ReportRoot.abs_path` 必须是 property（**不能在 import 期 `abspath`**）。

## 通知规则/模板与 CI 回调（§1.7）
- **唯一来源 `services/notify_rules.py`**（`notify.py` 只再导出；规则住自由 JSON、**刻意不加列**）。
- **模板禁用 `str.format`**、**只作用于站外**；`send_ci_callback` **永不抛**。细则见 DETAIL §1.7。

## 向量后端与上传限制（§1.8）
- **向量后端唯一接缝 `services/vector_index.py`**（加后端 = 实现协议 + 注册一行，**别在调用点写 `if backend == ...`**）；**上传上限唯一权威 `settings.MAX_UPLOAD_SIZE_MB`**。见 DETAIL §1.8。

## 视觉/性能门禁（§1.9 对比度 · §1.10 时序）
- 次级文字色唯一权威 `lib/themes.ts::muted-foreground`；**别拿 `toFixed(2)` 后的值比较**。**`rAF` 单窗是伪影制造机** → 多窗取最好值 + 对照组、**结构判据优先**。见 DETAIL。

## 门禁脚本与仓库状态（§1.11）
- **门禁入口唯一权威 `package.json` 的 `ui:verify*`/`ui:shots*`**（守卫 `uiVerifyInventory.test.ts`）。**提交必须 `git commit -- <paths>` 聚焦**，绝不 `git add -A`（取**工作区**整份文件）。**CI 首跑前抽树量存量红**；**提交后 `git show --numstat` 复核**（增删 ≈ 文件行数 = **行尾翻转**）。
- **合成树测「批次能否单独提交」：测试必须与代码同源**（只换代码→误报）。**`import` 闭包只判「能否起来」、是下界**（认「文件与名字」，不认**类型/文件内容**）→ 先收敛 import **再跑真门禁**。
- **分批脚本必须区分「全绿」与「没跑成」**：超时批次**二分重试**、单文件才记「显式缺口」，**绝不静默 `continue`**（曾藏 9 条红；跳过/超时/收集失败要单独补测）。
- **切分落地：后端四格红数 55 → 40 → 25 → 1、前端六批 97 → 0、后端第 6 格 77 条**（**1602 / 0**）。**改动面从测试报错反查、别凭印象列**（曾漏 `elements.py`）。
- **测试适配判据：改动是否被同批代码要求**（否则该测试必红）。切分顺序与 `monkeypatch` 坑（打在包上**静默失效**）见 DETAIL §1.11。
- **切批按「测试覆盖的调用点集合」成组，不按「模块」成组**：跨批的文件**只能整份带走 + 提交信息里列夹带**；判据是「**缺了它，哪条测试会红**」。
- **批次是「加法」时分级验证**（不必逐批全量）：① `import app.main` + `--collect-only` ② 本批测试 ③ **直接 import 闭包邻居** ④ **最终树跑一次全量 = 验收**。收集数递增当覆盖度读数；**下降先问口径是否变了**（`real_machine` 标注会把条数移进 deselected）。
- **点目录不入库**（用户已拍板）：`.claude/` `.superpowers/` `.workbuddy-ai/` 及本机工具态一律 gitignore；白名单见「环境」。**提交必须 `git commit -- <paths>` 聚焦**，绝不 `git add -A`。

## 可观测性（§1.12a/b/c）
- 唯一权威：日志 `core/logging.py::log_event`、审计 `core/audit.py`、计量 `ai/_shared.py::_reply_stats`。**审计中间件必须排在 `RequestContextMiddleware` 之前**（反了 actor 全 anonymous）。见 DETAIL。

## 统一列表分页（§1.12b 立 · §1.12d 铺开）
- 两类口径别混：真分页 → `PageParams`/`PageOut[T]`；「最近 N 条」→ `RecentLimit`（**不套 `PageOut`**，且**必须 `Annotated`**）；`MAX_RECENT=100 < MAX_PAGE_SIZE=200`（断言用**严格小于**）。
- **FastAPI 对不认识的查询参数名静默忽略** → `limit` 必须带上限；前端**分页后必须 `invalidatePaged("/x")`**。见 DETAIL。
- **过滤参数必须带取值域校验**（§1.12g）：唯一来源 `core/exec_vocab.py`；**两个 `status` 域别混**（执行 6 / 压测 4，混用只是筛空）。见 DETAIL。
- **`= Query(...)` 必须写成 `Annotated[X, Query(...)] = None`**：前者默认值是 `Query` 对象，**直接调端点函数**时到运行时才炸（报错看不出根因）。见 DETAIL。
- **`NULL` ≠ `0`**（§1.12f）：`total_tokens IS NULL` 有两种成因（没连上 / 连上了但上游没给）→ 行级返回 `None`、汇总 `gap_rows` **只数 `usage_note` 非空**；**导出 CSV 时 NULL 是空单元格**（§1.12h），且**超上限响亮报错、绝不静默截断**。见 DETAIL。
- 前端 `lib/hooks.ts` 是 `export *` barrel → 新 hook 文件**不能有重名导出**（`TS2308` 报错落在 barrel 那行、看不出谁撞的）；查询值类型唯一来源 `lib/swr.ts::QueryValue`。

## 菜单与前端入口（§1.12e）
- 菜单**三处必须一致**：`seed.py::DEFAULT_MENUS`（权威）↔ `navigation.ts` ↔ `registry.ts`（守卫 `test_menu_registration.py`）。见 DETAIL §1.12e。

## 工具链与 CI（§1.13）
- ESLint 落点 `frontend/.eslintrc.json`（没它 CI 退出码 1）。**`SECRET_KEY` 必须显式给**；**新门禁上线前先量存量红**；**`package.json` ↔ `package-lock.json` 必须一致**（`npm ci` 比对 `packages[""]`）。（见 DETAIL §1.13）
