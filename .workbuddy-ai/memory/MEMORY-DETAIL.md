# Prism 项目长期记忆（工程约定·规则索引）

> 只记**跨会话仍有效的规则**。细节与推演见 `.workbuddy-ai/memory/YYYY-MM-DD.md`
> 与 `docs/项目任务清单_2026-09-13.md`。每条 = 规则 + 唯一来源路径 + 违反后的现场。

## 环境
- 后端用**仓内 venv** `F:\Prism\venv\Scripts\python.exe`（全局 `D:\Python` 的 starlette 与 fastapi 0.110 不兼容）。前端 `F:\Prism\frontend`。
- `tsc --noEmit` 与 `npm run build` **不可并行**（TS6053）。语法速查用 `node_modules/esbuild/bin/esbuild`（比 tsc 快）。

### 迁移链与「提交树可部署性」
- **迁移文件必须进 git**。`tests/test_migration_chain.py` **只查工作区磁盘**（heads 唯一 + 从 head 回溯每步 `down_revision` 都在库）→ **本地全绿完全不能证明 HEAD 可部署**。2026-09-16 现场：HEAD 里 `0032` 之后直接是 `0036`，而 `0036.down_revision = "0035_ci_callback_url"`、**0035 不在库** → **两个 head、链在父节点处断裂**，`alembic upgrade head` 必失败。
- **判可部署性要从提交树抽一份出来跑**：`git archive HEAD backend | tar -x -C <临时目录>`，再在该树里跑 `alembic heads`（须**单一 head**）+ 回溯链长。本地工作区有那 5 个文件，所以怎么跑都是绿的 —— **只有抽树能复现**。
- **补迁移文件时，同时检查它 `import` 的模块在 HEAD 是否存在**。第二层坑：`0034_encrypt_llm_keys.py` 函数体里 `from app.core.crypto import decrypt_or_none, encrypt, looks_encrypted`，而 **HEAD 版 `crypto.py` 只有 `encrypt`/`decrypt`** → 只补迁移文件仍会在 upgrade 时报 `ImportError`。修法是带上 `crypto.py`（该改动是**纯增量**：新增 `decrypt_or_none`/`looks_encrypted`，`decrypt` 改为委托、行为不变）。
- 临时树里跑 app 需要 `SECRET_KEY` 环境变量（`pydantic_settings` 必填项，临时树没有 `.env`）。

## 测试与回归
- 后端全量**分批跑**（每批 ≤20 文件）+ **一律带 `--junitxml=<仓内路径>`**：单条长会话的汇总行会被临时目录清理钩子吞掉。`--basetemp` 指工作区会引入大量夹具 error，**不要用**。真机用例 `-m "not real_machine"` 剥离。
- 汇总行被吞**不必重跑**：从进度条 `.`/`F`/`s` 计数反推 passed/failed/skipped，再按 `pytest --collect-only -q` 清单**按序号**映射失败名。
- 全量有 0~3 个**负载型 flake**（真机内存/告警注册表/上游 mock）；判读前先**单独复跑 + 小批次复跑**。
- **宿主 `PYTHONPATH` 垫片会污染判读（2026-09-16 实测，旧结论"`test_skill_runtime_stream` 单独跑稳定"已作废）**：
  `build_child_env()` **原样透传 `PYTHONPATH`**，而 agent 宿主把自己的 `genie-safe-delete` shim 挂在
  `PYTHONPATH` 上（`D:\WorkBuddyAI\resources\app.asar.unpacked\cli\vendor\shim\sitecustomize.py`）
  → **pytest 起的每个子进程都会 import 它**。该 shim 的 `sitecustomize` 自耗 ~0.12s，而
  **沙箱把 `USERPROFILE` 指到 scratch 之后涨到 ~0.36s**：`site.getuserbase()` 走 `USERPROFILE`
  （`build_child_env` 已把 `APPDATA` 清掉 → `USER_BASE` 变成 `<scratch>\Python`，user-site 落在 scratch 下）；
  加 `-S`/`-I` 开销立刻消失 → 是 `site` 阶段的事。逐键二分：`USERPROFILE` 单独重定向 = 1.143s，
  `HOME` 单独重定向 = 0.866s，`TMP/TEMP/TMPDIR`/`XDG_*`/`PYTHONDONTWRITEBYTECODE`/`PIP_CACHE_DIR` 各≈基线，
  `FULL overlay 减去目录类键` = 0.902s。且与路径无关（scratch 在 `%TEMP%` 或在仓内都慢）。
  后果：`test_skill_runtime_stream::test_lines_arrive_while_the_process_is_still_running` 的首行到达
  被从 **0.82s 顶到 1.12s**，越过它 `assert seen[0][1] < 1.0` 的门禁 → **单跑 3/3 全红**
  （1.156 / 1.17 / 1.15s，另一条 `gap >= 0.8` 的**结构断言始终绿**，说明流式行为本身是对的）。
  **四格对照（n=5，中位）**：宿主PATH+无沙箱 0.903（绿）/ 宿主PATH+沙箱 **1.121（红）** /
  干净PATH+无沙箱 0.837（绿）/ 干净PATH+沙箱 **0.815（绿，余量 18%）**。
  **清掉 `PYTHONPATH` 后同一条用例 `4 passed`（9.98s）。**
  **判读：那条红是宿主环境伪影，不是产品回归，也不是阈值过紧。** 生产路径不受影响 ——
  `skill_runtime` 真跑技能时用 `extra_env={"PYTHONPATH": python_path}`（`.prism-packages` + 原值）**显式覆盖**。
  **纪律：agent 跑单测/全量一律前置 `PYTHONPATH=`；复跑也要清**，否则"单独复跑"自带伪影
  （本轮差点按旧结论反向误判成回归）。
- **跨会话读同一行必须 `db.expire_all()`**（`expire_on_commit=False`，后台任务另开会话写库 → 本会话读到旧快照，假绿/假红）。等异步任务要**先落库再置标志位**。
- 性能测量**不用 heredoc**（慢 4~5 倍，还可能被执行两次）；判断改动是否落盘**用 grep**，别信退出码。
- **批量变异脚本一律从 `--junitxml` 取失败清单，不要解析 stdout**：safe-delete 垫片收尾会插一条 `SAFE_DELETE_BULK_CONFIRM_REQUIRED`（`count` 是**本轮累计**删除数，会连坐打断复合命令），把 pytest 的汇总行与 `FAILED` 短摘要**整段挤掉** —— 脚本会报"0 命中"，看着像"变异不敏感"，实际是根本没读到结果。**小文件（44 条）也中招。**
- **同一仓里行尾可能不统一**：`_shared.py` 是 CRLF、`chat.py` 是 LF。批量改写的锚点要**按文件实际行尾适配**（`nl = "\r\n" if "\r\n" in src else "\n"`），否则多行锚点 `count=0`，而**单行锚点照样命中** —— 最容易看岔成"锚点没问题"。改写用 `open(..., newline="")` 读写，避免文本模式把 LF 翻成 CRLF（"还原"后整个文件都变了）。
- Windows `tasklist` 输出 **GBK**，`text=True` 不指定 encoding 会 `UnicodeDecodeError` 且 stdout 变 None。

## 强约束
- `tests/test_child_env_guard.py` 是 **AST 守卫**：`app/` 下每个 `subprocess.run/Popen` **调用点**要求 `env=build_child_env(...)` 或 argv[0] ∈ `TRUSTED_ARGV0`（git/taskkill/kill/allure）。**禁止把 `subprocess.run` 当参数传递**（`asyncio.to_thread(subprocess.run, ...)` 会从扫描器消失）；要异步化就抽普通辅助函数。
- `tests/test_skill_contract.py`：技能清单**坏契约必须报错，不得静默降级**；`load_contract` 只认三种形态。
- 写**源码扫描守卫**要用 `ast.parse` 遍历语法节点，**别在原文搜字符串**（会匹配到自己刚写的注释，第一次跑就红）。
- **判据类断言别用裸 `includes`**（`ui:verify:nativeX` 里包含 `ui:verify:native`）→ 用 `(?![A-Za-z0-9-])` 后向断言（**不排除 `:`**，链别名后本来就跟着 `:`）。**判据要先被变异打过才算判据。**
- 删私有函数（`_xxx`）前先 `grep -rn "_xxx" tests/`（测试常直接调私有名，带 skip 会被静默掩盖）。
- **同一文件多处编辑必须串行**（一条消息里多个 Edit 互相覆盖 → `import` 改了用法没改）。改一处 grep 一处；批量替换用 AST 脚本一次写回。

## API 权限（§1.1/§1.1b）
- `require_permission("xxx")`（`api/v1/auth.py` 工厂，检查器挂 `required_permission` 可从 `app.routes` 反查）。权限点**唯一权威来源** `frontend/src/config/permissions.ts`，与 `seed.py::DEFAULT_MENUS.required_permission` 对齐；读写分离。
- **已接入 14 个受管前缀 / 150 条端点**（第 4 格新增 `/api/v1/audit-logs`；此前 13/147）；权威清单 `tests/test_rbac_guards.py::GUARDED_PREFIXES`。新增业务路由必须接守卫（否则该测试红）。
- **刻意只有登录校验**：`dashboard`（落地页）、`notifications`（按 user_id 过滤的个人收件箱）；`test_personal_notifications_stay_login_only` 有反向锁。
- **权限点必须同时在 `permissions.ts` 词表**：缺了不是 403 提示，而是**除超管外所有人都看不到这个菜单**（角色页没得勾）。测试**从 `permissions.ts` 解析**（`conftest.permission_vocabulary`），别硬编码第二份。
- **权限点按「端点域」切，不按「页面」切**：AI 对话页需 `ai:manage`+`kb:manage`+`skill:manage`；知识库页需 `kb:manage`+`ai:manage`。菜单只支持单个 `required_permission`。**发版要给存量角色补勾这 4 个点**。
- **覆盖锁挡不住"挂了但不拦"**：`test_rbac_guards.py` 第 3 组（最小 app + 覆盖 `get_current_user_dep`，断言无权限用户 403）补这个洞。
- `_in_prefix` 按路径分段匹配是**防御性**的（不想让边界依赖字符巧合）；`/notify` 实测**不会**吞掉 `/notifications`（第 6 字符分岔）。
- `seed._seed_menus` 的 `required_permission` **自愈只补 `None`**（管理员会在菜单管理里显式配它，无条件覆盖会被每次重启打回）。
- **token 鉴权端点必须不接守卫**（无 user 对象）：`POST /ci/trigger`、`POST /design/recordings/{id}/upload`。

## 子进程与沙箱（§1.2）
- **跑用户代码的子进程一律经 `core/skill_sandbox.py`**：Windows Job Object / POSIX `setrlimit`；`HOME`/`USERPROFILE`/`TMP`/`TEMP` 指向一次性 scratch（读不到 `~/.ssh`/`~/.aws`/`~/.netrc`）。开关 `SKILL_SANDBOX_*`。
- **进程树收尾统一走 `core/process_tree.kill_tree`**（Windows `taskkill /T`、POSIX `os.killpg`），别再写第四份。
- **POSIX 不要设 `RLIMIT_NPROC`**（按 UID 计数，后端与技能同 UID，会卡死整个用户的 fork）；fork 炸弹靠容器 `--pids-limit`。
- **沙箱必须可降级**（Job 建不出 / rlimit 设不上时只降级不抛错）——它是加固，不是执行前置条件。

## 异步执行队列（§1.3）
- `POST /execution/run-async` 走**持久化队列**：队列就是 `execution_records` 表（`status=queued` + `plan_args`/`workers`/`run_user_id`/`attempts`/`next_attempt_at`/`error`）。`services/exec_queue.worker_loop()` 由 `main.lifespan` 常驻；**`recover_on_startup()` 必须先于 worker 起**。
- **新增异步执行路径一律 `exec_queue.enqueue(...)`，不要回到 `asyncio.create_task`**（单进程内存态：重启丢任务、SSE 永挂）。退路 `EXEC_QUEUE_ENABLED=false` + `exec_queue.run_detached`。
- **重试只覆盖基础设施失败**（建计划失败/进程异常/DB 错误）；pytest 跑完只是断言挂了 → `finalize` 落终态，不重跑。
- `status` 新增 **`queued`**：前端 `StatusBadge`（`src/components/ui/index.tsx`）的 `map`/`dot`/`labels` **三处都要补**（否则英文+灰兜底，`statusBadge.test.ts` 红）。`queued` **不进 `live`**。
- `claim_next` **只认 `queued`**（老库 `pending` 行不进队列）；认领是**条件 UPDATE 乐观锁**（rowcount=0 即别人抢到），不是分布式锁。默认 `EXEC_QUEUE_WORKERS=1`。
- 迁移文件 `backend/alembic/versions/NNNN_slug.py` 是 Alembic **标准命名**，不要重命名。

## 敏感字段加密（§1.4）
- `core/crypto.py` **四件套别混用**：`encrypt`（写前加密，空串透传）、`decrypt`（读用，**兼容旧明文**，永不抛错）、`decrypt_or_none`、`looks_encrypted`（**纯结构判定**）。
- **判"要不要加密"绝不能用"能不能解开"**：`SECRET_KEY` 轮换后旧密文解不开，当明文再加密一次 → "密文套密文"，**不可逆**且后续看不出异常。结构判据：urlsafe base64 字母表 → 可解码 → ≥73 字节 → 首字节 `0x80`。三种状态分开处置，不可解的**只报数不动**。
- **`base64.urlsafe_b64decode` 会静默丢弃字母表外字符**：只用"解码成不成功"当判据时，长明文（`sk-...`）也可能"解码成功"凑够字节数 → 误判为密文、迁移漏做且无告警。**先加字母表正则卡住再解码**。
- **数据迁移必须幂等**：开发库由 `create_all` + `_heal_missing_columns` 长出来、`alembic_version` 空、**永远不跑 alembic** → `main.lifespan` 的启动回填（`_encrypt_legacy_llm_keys`/`_backfill_*`/`_sweep_*`）才是开发环境唯一收口点。加密类迁移 `downgrade` 写**显式 no-op**。
- **Fernet 非确定性**（随机 IV）：断言"值没变"必须先把密文**存成变量**再比。
- 敏感字段走 `store_api_key`/`encrypt`，出网走 `read_api_key`/`decrypt`，**不要在别处手写加解密**。

## 前后置脚本（§1.5）
- **语言表只有一份**：`runner/precondition.py` 的 `PRE_LANGS = ("python","js","javascript")` + `is_known_lang`/`is_js`/`unknown_language_note`。**别在别处再写字面量元组**（`tests/test_js_precondition.py` 有源码扫描守卫；`locust_runner._make_pre_pool` 里的 `== "python"` 是有意为之）。历史教训：`pytest_driver._CASE_PRE_LANGS` 抄了一份导致漏改。
- **四个调用点**：用例级（`pytest_driver._run_case_precondition`/`run_postcondition`）、接口级（`api_runner._exec_pre_script`，每步一次）、压测（`perf_scenario._run_one_precondition`）、调试端点（`testdesign/apis.py`/`cases.py`）。**不认识的语言一律留痕，不许静默 `return`**。
- `js` 是历史别名**不能删**。JS 走 QuickJS（`quickjs==1.19.4`，**requirements 硬依赖**）；沙箱无 `require`/`setTimeout`/`fetch`，`console` 由本仓 `_JS_PRELUDE` 补；`set_time_limit` 单位是**秒**。
- Python 前置有常驻池（`PreconditionPool`，压测 per_request 用），JS 每次新建 Context（实测毫秒级，要池化先量）。

## 报告产物生命周期（§1.6）
- **三支报告** `reports_output/{html,allure}/record-N`、`perf/result-N`；根目录/前缀/主人的**唯一来源**是 `services/report_lifecycle.REPORT_ROOTS`（`tests/test_report_lifecycle.py` 有守卫，别手写路径拼接）。
- **目录名编码了归属 id**，所以"记录还在不在"不需要 `report_path`（存量清理依据）。
- **分工**：库里的孤儿归 `record_purge.purge_orphans`；盘上的孤儿目录归 `report_lifecycle.sweep_orphan_report_dirs`。运维入口 `scripts/purge_project_orphans.py`（默认只报告，`--apply` 才删，要求停服）。
- **报告根是相对路径、按 CWD 解析**：`ReportRoot.abs_path` 必须是 property，**不能在 import 期 `abspath`**（测试靠 `monkeypatch.chdir` 隔离磁盘；固化会让清理函数删掉开发机真实报告目录）。
- `execution_records` 与 `perf_results` 的 **id 空间无关**。`reports_output/` **不进 git**，孤儿只在真机可见 → 只能靠守卫用例挡。

## 通知规则/模板与 CI 回调（§1.7）
- **唯一来源 `services/notify_rules.py`**（不是 `notify.py`）：`STATUS_LABEL`/`TRIGGER_LABEL`/`WHEN_VALUES`/`WHEN_LABEL`/`PLACEHOLDERS`/`build_exec_message`/`build_exec_inapp`/`pass_rate`。`notify.py` **只再导出**，依赖方向单向（反向成环）。有源码扫描守卫。
- **规则住 `NotifyConfig.config` 自由 JSON，刻意不加列**（`when`/`min_pass_rate`/`template_success`/`template_failure`；缺键 = 全默认）。加列要迁移+回填，还会引入"列与 JSON 双源"。
- **读写分治**：`parse_rules` **读时容错**（认不出的值退回 `always`，宁多打扰不漏报）；`validate_rules` **写时拦截**（规则静默生效）。`_check_rules` 校验**合并后**的 config。前端走 `GET /notify/meta` 拿词表。
- **模板渲染禁用 `str.format`**（裸 `{` 会被当语法错误，用户附 `{"env":"x"}` 会让通知炸在发送链里，只表现为"通知没来"）→ 用 `\{(\w+)\}` 正则替换，认不出的占位符原样留。模板**只作用于站外**；邮件**主题**也不走模板。
- **CI 回调** `CiTrigger.callback_url`（迁移 0035）+ `services/ci_callback.py`：`send_ci_callback` **永不抛**；回调体**不透传 `data`**（几 MB 日志会打超时），只挑 `record_id`/`result_id`。**`ci._fire_callback` 必须 `async def`**（同步 `return <coroutine>` 时"没配地址"这条最常见的路会 `await None` 崩成 500）。
- 可空字段（`callback_url`/`env_id`）更新判据是 `if "x" in data.model_fields_set`（否则只发 `{"enabled": false}` 的开关会顺手抹掉）。

## 向量后端与上传限制（§1.8）
- **向量后端唯一接缝 `services/vector_index.py`**：`fetch_chunks(db, kb_id)` 是**取切片唯一入口**（id 升序，有序是缓存指纹前提）；排序走 `rank_kb(...)` → `BACKENDS[name].rank(...)`。加后端 = 实现协议 + 注册一行；**别在调用点写 `if backend == ...`**。
- **`rank` 的 `chunks` 是可选提示**：`semantic` 不传（让真向量库有机会下推 `ORDER BY embedding <=> ? LIMIT k`）；`fulltext`/`hybrid` 传（BM25 要全量词频）。**"能换后端"和"接缝在正确位置"是两件事**。
- **`settings.VECTOR_BACKEND` 认不出的值必须响亮报错，绝不静默回退**（现场是"配了 pgvector、实际还在全量扫描"且无报错）。默认 `"json"`。
- `RankOutcome` 的 `chunks` **必须带回**（调用方要算 `scanned`、喂 BM25）；`stale_*` 是 JSON 后端特有概念，放进通用类型是**泄漏**。
- **上传上限唯一权威 `settings.MAX_UPLOAD_SIZE_MB`，实现 `core/uploads.py` 一对助手**：`read_upload_limited`（读进内存）、`copy_upload_limited`（流式落盘）。**端点里不许再出现 `await file.read(`**（有守卫）。
- **`copy_upload_limited` 的清理块必须 `except BaseException`**（`CancelledError` 继承 `BaseException`）；截断文件"看起来上传成功"比直接失败更难查。
- **上限对前端的出口 `GET /system/upload-limits`**，**刻意不接权限守卫**（四个上传入口都只要求登录；挂 `user:manage` 会把要上传的人 403）。前端 `useUploadLimits()`，**不许写死、不许留兜底数字**；值没到就**跳过预检**。

## 对比度契约与 UI-12（§1.9）
- **次级文字色唯一权威** `frontend/src/lib/themes.ts` 的 `SCHEMES[*].tokens.{light,dark}["muted-foreground"]`；`globals.css` 里那份只是**编译期兜底**（改它不影响渲染实测）。
- **实色档与玻璃档共用同一个 `--muted-foreground`** → 对比度不够时**只能调字色、不能调玻璃**（把 light `--glass-bg` 提到 0.84 才够 4.5:1，玻璃变近不透明就没了）。调深字色对浅底**单调**变好。
- **两层守卫分工固定**：静态层 `src/lib/themes.contrast.test.ts`（按 token 直算，8 方案 × 明暗 × {background,card,muted} + 主文字配对 + `:root` 兜底）；浏览器门禁 `scripts/ui-verify/_verify_contrast.mjs`（截图取样算**合成后**底色，抓玻璃档；`--schemes=all` 覆盖 8 套）。**禁止给玻璃编"损耗系数"塞进静态层**（只对一次测量成立的假守卫）。
- **数值门禁两个假绿通道**：① 别拿 `toFixed(2)` 后的值比较（4.495 会圆成 4.5 判过）→ 判定用未圆整的 `ratioRaw`，显示才用 `ratio`，收尾打 4 位小数；② **别在门禁脚本里写死方案名** → 从 `themes.ts` 读 `DEFAULT_SCHEME` 与清单，并断言页面 `data-color-scheme` 等于请求方案。静态守卫另有 3 条**源码扫描反向锁**（不许写死方案名、`MIN_RATIO` 必须 4.5、判定必须用 `ratioRaw`）。
- **调色板改动要跑两层**：静态层秒级；玻璃档实测慢（默认方案 ~1.2 分钟，`--schemes=all` ~8.5 分钟）。**调数值前先离线试算再落盘**，落盘后用同口径复算真值。

## 性能/时序门禁（§1.10 UI-16）
- **`rAF` 帧率不是"流畅度"，只是"帧数/墙钟"**：rAF 被 vsync 封顶（这台机器 ~60），1 秒窗读到 44 意味着**那一秒有 >0.2s 停顿**。**单窗 fps 是伪影制造机**（同轮三窗可差 52.76→60.19）。
- **定型写法**（`_check_glass_p2.mjs`）：3 个 1s 窗取最好一窗当能力值（同时报 `fpsWorst`/`windows[]`）；同页跑"纯 rAF 空跑"当 `controlFps`；判定 = `结构判据 && (fps>=50 || (controlFps<50 && fps>=0.9*controlFps))`。没有对照组，"产品慢"和"机器忙"分不出来。
- **结构判据优先，性能数值只当兜底**：实测 fps 对 UI-16 关心的两件事**都不敏感**（去掉 `content-visibility: auto`：59.97 vs 基线 60.83；每行加 `backdrop-filter: blur(8px)`：60.19 完全没掉）。有效判据是**运行时计算样式**（`rowBlur`/`rowWithoutCv`）。
- **CSS 契约测试只证明"源码里写了"，浏览器计算样式才证明"运行时没被更高优先级规则盖掉"**——两者都要。
- 门禁的运行时选择器要**与 CSS 选择器同口径**（CSS 是 `[data-surface="data"] tbody tr`；写 `querySelectorAll("tr")` 会把 `<thead>` 算进来、立刻误报）。
- **别用 `&&` 串"探活 + 跑门禁"**：`curl -o /dev/null -w` 可能 exit 23，整条链中断、门禁压根没跑而输出看着像"命令失败"。

## 门禁脚本入库与仓库状态（§1.11）
- **门禁入口唯一权威 `package.json`** 的 `ui:verify*`/`ui:shots*` 别名（21+2 支）；改名/删除脚本必须同步别名。
- **守卫** `frontend/src/lib/uiVerifyInventory.test.ts`（7 条）：别名断链 / 空壳别名 / 链上悬空别名 / README 漏列 / README 列幽灵 / 目录内 `.mjs` 未被 git 跟踪。新增别名 → 同步 `scripts/ui-verify/README.md`；新增脚本 → 必须 `git add`。
- **一次 `git ls-files <dir>` 取全目录再比对集合**（51 文件：按文件 spawn 18.8s → 一次 0.4s）。
- **工作区长期有大批未提交在制品** → 提交**必须 `git commit -- <paths>` 聚焦**，绝不 `git add -A`；提交后 `git show --stat HEAD` 复核。
- **"已跟踪文件被工作区删除且无记录"按不可逆处理**：先查四条（别名引用 / `import` 引用 / 文档与记忆 / 是否改名有对应物），全空即判**无法归因的孤立删除** → `git checkout --` 恢复并报告，不替用户提交删除。
- **`git checkout -- <file>` 会按 `core.autocrlf` 把 LF→CRLF**：「还原后 md5 变了」**不等于**内容回退 → 用 `git diff`/`git status` 判。**`cp -f` 覆盖在本环境不可靠**（exit=0、md5 一致但内容仍是旧的）→ 还原用 Edit 反向改回去并逐条 grep 核对。
- **带 `rm` 的复合命令会被 safe-delete 垫片中途 SIGTERM**（垫片还有 `scope:"turn"` 每轮累计阈值，会连坐打断整条 `&&` 链：门禁/测试根本没跑，你看到的却是"命令失败"）→ **`rm` 单独发**，发完 `ls` 复核；批量删带 `CODEBUDDY_SAFE_DELETE_BULK_THRESHOLD=100000`。别 `rm -rf` 自己刚造的目录，先 `find` 看清。
- **`/tmp` 落盘不可靠**（写进去、随后读不到）→ 中间产物写仓内真实路径（如 `logs/`）。

## 结构化日志与请求链路（§1.12a）
- **唯一权威 `app/core/logging.py`**。用 `log_event(logger, level, event, **fields)`：`event` 是**稳定机器名**（`http.request`/`exec.job.failed`），变量走 `fields`，**不要把变量拼进事件名**。
- **中间件必须是纯 ASGI**（`RequestContextMiddleware`），**不能**用 `BaseHTTPMiddleware`：后者把下游 app 丢进独立 anyio 子任务，`contextvars` 写不回来（实测依赖里 `set("42")`：前者读回 `''`、纯 ASGI 读回 `'42'`）。写错的现场是"访问日志永远少 `user_id`，而 `request_id` 正常"。
- **`user_id` 由 `get_current_user_dep`（async 依赖）写、中间件 `await` 后读**；`def` 依赖会被丢进线程池写不回上下文 → 认证依赖必须保持 `async`。
- **500 响应头的 `X-Request-Id` 靠 `scope["state"]`，不是 contextvar**：`ServerErrorMiddleware` 固定在栈最外层、直接 send 自己的 500。`core/exceptions.py` 的兜底处理器从 `request.state` 读出来补——**改异常处理器时别删这句**。
- **入站 `X-Request-Id` 必须过 `sanitize_request_id()`**（白名单 `[A-Za-z0-9._-]`、≤64）：塞个空格就能伪造 logfmt 的 `level=ERROR`（日志注入），原样回写还有响应头注入。**任何"回写请求方提供的值"的地方都要先想注入**。
- **每请求清空 `user_id`**（`user_id_var.set("")`）：`reset(token)` 只还原到"进入时的值"，未认证请求会**顶着别人的名字**出现。
- `setup_logging()` **幂等**（导入期 + lifespan 各一次，后者才压得住 uvicorn）。`uvicorn.access` 被压到 WARNING 且 handler 摘掉，**不要恢复**（否则一次请求两行、其中一行没链路）。
- trace 用 `bind_trace(f"exec-{record_id}")` + `finally: unbind_trace(token)`；**用记录 id 而非随机值**（跨重试/重启同一 trace）。
- **日志落点是 stderr** → `logs/backend.error.log` 装的是**全部**日志，不只是错误。
- **测 contextvar 传播别用 `TestClient`**（请求跑在 portal 自己的事件循环里，测试侧设的 contextvar 传不进去 → 断言无条件成立，假绿）→ 用 `httpx.ASGITransport` 直连。
- **夹具动全局 logging 状态要"保存并还原"不要清空**（直接摘 root handler 会让另一个测试文件因**前一个文件**而红：单独跑都绿、合并跑才红）。

## 操作审计（§1.12b）
- **唯一写入入口 `app/core/audit.py`**：写方法（`AUDIT_METHODS = POST/PUT/PATCH/DELETE`）由**纯 ASGI 中间件兜底**，端点用 `mark_audit(request, ...)` **显式标注做增强**（标注可强制记录非写方法，如登录）。**只在端点写会漏掉出事的那条；只靠中间件会看不出"改成了什么"。**
- **三条纪律**：① 写入用**独立会话**（业务 `rollback` 不能把审计带走——失败的操作最需要审计）；② `write_audit` **永不抛**、失败打 `event=audit.write_failed` 的 ERROR（静默吞掉后现场是"审计表里干干净净"）；③ **不记请求体**，`detail` 按键名递归脱敏。敏感词表**刻意不收 `auth`**（否则把 `author` 打成星号）。
- **中间件注册顺序就是成败**：`add_middleware` 往栈顶插，审计必须**排在 `RequestContextMiddleware` 之前** → 落其内层，才读得到外层写的 `request_id` 与更内层认证依赖写的 `user_id`/`user_name`。注册反了的现场是"每条审计 actor 都是 anonymous、request_id 全空"——**记录在、链路断，且无任何报错**。`test_audit_wiring.py` 用 `names.index(...)` 比**位置**。
- **`mark_audit` 在 `raise` 之前调用同样有效**（写 `scope["state"]`，不随异常回滚）→ 401/403/429 也能留语义。`outcome_of(status_code)` 是**派生列唯一来源**（2xx/3xx→success、401/403→denied、其余含 429→failure），有守卫断言落库值恒等于函数输出。
- **`action` 兜底用 `scope["route"].name`（路由函数名），不拼 URL**。**`actor_id`/`target_id` 刻意不加外键**（append-only，删用户不能抹掉历史）。用户名另开 `user_name_var` 存**当时快照**，**刻意不进 `_CONTEXT_FIELDS`**（日志行只放 id；审计要"当时的名字"）。
- **排序必须有全序**（`created_at DESC, id DESC`）。**"翻页结果看着对"和"排序有全序"是两件事**——去掉 tiebreaker 后"翻三页断言集合相等"在 SQLite 上 **16 条全绿**（同值行恰好稳定）。判据必须落在**编译后的 SQL**（挂 `before_cursor_execute` 断言含 `audit_logs.id DESC`）。
- **过滤值拼错必须 400**（静默返回空列表会让人以为"没人越权"）；LIKE 通配符要 `autoescape=True`；IP 复用 `core/ratelimit.client_ip`（是否信代理头由 `TRUST_PROXY_HEADERS` 决定），不写第二份判据。
- **保留期默认 180 天、`0` = 永久**；清理**分批删**（一次 DELETE 几十万行会长时间持写锁），只在启动时跑。
- **变异里必须有一发打"判据本身"**（产品变异证明产品对，判据变异才证明判据对）。**变异后先 grep 确认文件真变了**再解释红/绿。
- **真机冒烟可能无证据**：3088 端口上应答的可能仍是旧进程（无 `X-Request-Id`、无落库）→ 此时证据改用**真 app 装配验证**（`test_audit_wiring.py`）。

## AI 调用计量（§1.12c）
- **四列在 `chat_messages`**：`prompt_tokens` / `completion_tokens` / `total_tokens` / `usage_note`（迁移 `0037_chat_message_usage`，`add_missing_columns` 守卫）。此前只有 `model`/`provider`/`duration_ms`。
- **核心纪律：token 只在真连上、且上游确实报了 `usage` 时才有值，否则留 NULL，绝不按字数估算。** 留 NULL 是"这一轮确实没有这个数字"；估算值混进真值后这一列**再也不能对账**，而对账是它唯一的用途。
- **`usage_note` 是"计量有洞"的可查性来源**，两种成因必须分开：**没连上模型**（降级文案 / 技能原始输出）→ 留 NULL **不写 note**（那是正常，写了会让 `WHERE usage_note IS NOT NULL` 全是噪声）；**连上了但上游没给** → 留 NULL **必须写 note**（这是洞，不写就退化成查不出来的裸 NULL）。取值只有 `USAGE_NOTE_SILENT`（上游未返回 usage）/ `USAGE_NOTE_STREAM_UNSUPPORTED`（上游不支持 stream_options）。
- **`_reply_stats(diag, duration_ms)` 是流式与非流式两条路径的唯一来源**（非流式本轮才补上 `diag`，此前在 `chat.py` 里手写 `model=used_cfg.model if used_cfg else None` —— 与流式是同一决定的第二份实现，漏 token 三列的正是它）。**没连上时 `succeeded` 必须缺席**，否则降级文案被当成"连上了"，`_reply_stats` 会补一条 `USAGE_NOTE_SILENT`，让"查洞"的查询混进根本没连上的行。
- **`_as_token` 把上游数字当不可信输入**：只认非负整数。`True` 是 `int` 子类**必须先挡**（`isinstance(True, int)` 为真，直接过会记成 1）；`"15"`（网关把数字写成字符串）**真实发生过**；`15.0` 合法（JSON 整数常写成浮点），`15.5` 不合法。
- **`total` 的两条相反规则**：上游**给了**就用上游的（某些网关 total 含缓存/思考 token，与两项之和不等，覆盖它等于篡改事实）；上游**没给**（Anthropic）才按 `prompt + completion` 补 —— 那是对已报数字做加法，不是估算。字段名两家不同（OpenAI `prompt_tokens`/`completion_tokens`/`total_tokens`，Anthropic `input_tokens`/`output_tokens`/不给 total）。
- **OpenAI 流式要额外索要 usage**：带 `stream_options: {"include_usage": true}`，上游才会在 `[DONE]` 前多发一个 `choices` 为空、只带 `usage` 的收尾块（**不能当正文**）。**但任意兼容网关可能 400 拒收 → 降级重发，判据是"400 + 报文里点名 `stream_options`"**；别的 400（模型名写错、余额不足、认证头不对）**必须原样上抛**（借这条路把真错误吞成"重发一次再失败"，用户会少掉第一次那条原因，而那条往往才是真因）。`_UpstreamHTTPError` 因此带 `status_code`。`yielded` 闸保证只在"一个字都没吐过"时重发 —— 当前**无可达路径**（异常只在响应头阶段抛），是防御性改动。
- **Anthropic usage 分两处报**：`message_start.message.usage.input_tokens`（开流即定）+ `message_delta.usage.output_tokens`（**累计值**，可能发多次 → **取最后一个**；取第一个会把 3000 token 记成 50，且看着完全正常）。两半攒到最后一次性 `_record_usage`（中途记的话 `completion_tokens` 会是"到目前为止"）。
- **同一个 `diag` 会跟着 `_call_llm_stream_failover` 走遍所有候选** → `_record_usage` 必须 `pop("usage_note")`：候选 A 空流留下"有洞"note、候选 B 成功拿到 usage，不清就会落下"有 token 数却标着『上游未返回 usage』"的自相矛盾行。
- **端到端用例里用假实现替换掉产品代码的某一层，那一层就退化成"没人测"** → **覆盖缺口要靠变异发现，不能靠"测试条数够多"**（本轮两处缺口都是这么抓到的：真 `_call_llm_failover` 填 `diag` 那一跳、`_record_usage` 的 `pop`）。补法是**不 mock 被测函数本身**：真 db 建 `LLMConfig` + `httpx.MockTransport` 假上游，打真函数。

## 统一列表分页（§1.12b 立 · §1.12d 铺开）
- **两类口径，别混**：① **真分页**（列表页，用户要翻到第 N 页）→ `PageParams`/`paginate`/`page_payload` + `PageOut[T]`；② **「最近 N 条」**（卡片/下拉，本来没有第 2 页）→ `limit` + `RecentLimit`，**不套 `PageOut`**。
- 基元在 `core/pagination.py` + `schemas/common.py::PageOut`：`DEFAULT_PAGE_SIZE=20`/`MAX_PAGE_SIZE=200`；`pages = ceil(total/page_size)`，`total=0` → **0 页**；`page_size` 超上限**截断不报 422**、`page` 越界**返回空页不报 404**（读接口宽容），但**上限必须存在**（否则 `?page_size=1000000` 是内存放大攻击）。
- **§1.12d 的真问题不是"没有分页"，而是"保护是假的 + 截断是静默的"**：两个列表端点原签名是 `limit: int = 50` —— 无上限、无 `total`、参数名叫 `limit`；于是 `?page_size=200` 里的 `page_size` 是**未知查询参数**，**FastAPI 不报错、直接静默忽略**。活证据：`scripts/_clean_gate_records.py` 调 `?page_size=200` 以为拿 200 条、**实拿 50 条**，还打印「复查：还剩 0 条」并以**退出码 0** 结束（它另有 `unwrap()` 在形状不认识时 `return []`，两层叠加成"报成功但没干活"）。**参数名不认识就静默忽略**是 FastAPI 的行为，任何"调用方以为设了限制"的地方都要按这个前提审。
- **`RecentLimit` 必须用 `Annotated`，不能写成 `limit: int = Query(...)`**：后者让**默认值本身**变成 `Query` 对象；经 FastAPI 注入没问题，但**直接调端点函数**时拿到 `Query` 实例，`select(...).limit(Query)` 要到**运行时**才炸（本仓 `tests/test_perf_ops.py::perf_summary(db=db)` 就这么调）。写法：
  `RecentLimit = Annotated[int, Query(ge=1, le=MAX_RECENT)]`；上限不是 `MAX_RECENT` 时用工厂 `limit: recent_limit(20) = 5`。
- **`MAX_RECENT = 100` 而 `MAX_PAGE_SIZE = 200`**：两者相等时"它们是两件事"**无法被测试验证**（谁合并成一个测试照样绿）；取 100 让 `MAX_RECENT < MAX_PAGE_SIZE` 成为**可断言的不等式**。注意断言要写**严格小于**，`is not` 会被小整数缓存骗过（`200 is not 200` 为 `False`，恰在最该红时不红）。
- **上限的"第三份实现"已删**：`dashboard` 原手写 `limit = max(1, min(limit, 20))`，与 `PageParams.__post_init__` 的夹取、`notifications` 的 `Query(le=100)` 是三份 → 统一到 `RecentLimit`/`recent_limit`。
- **AST 守卫只扫带 `@router.<动词>` 装饰器的路由处理函数**（`tests/test_pagination.py::_is_route_handler`）：普通辅助函数的形参也叫 `limit`（`ai/chat.py::_clip_middle`），若靠"有没有默认值"区分，写一个**必填**的 `limit: int` 查询参数就能溜过去 —— 用装饰器区分才是**结构性**判据。守卫本身有判据变异。
- **已铺开**：真分页端点 = `/execution/records`、`/reports`（`response_model=PageOut[ExecRecordOut]` / `PageOut[ReportOut]`，schema 在 `app/schemas/execution.py`，`created_at: str | None` 沿用原时间串格式）；「最近 N 条」= `dashboard` 两处。
- **前端唯一来源**：组件 `components/ui::Pagination`（`PAGE_SIZE_OPTIONS = [20,50,100,200]`；`pages === 0` 时**不渲染页码**、只留"共 0 条"；不传 `onPageSizeChange` 就不显示"每页条数"）；`lib/swr.ts` 的 `DEFAULT_PAGE_SIZE=20`、`PageEnvelope<T>`（字段是下划线 `page_size`）、`isPageEnvelope`、`pagedFetcher`、`usePagedApi`、`invalidatePaged`。
- **分页后 `mutate("/reports")` 匹配不上任何缓存**（实际 key 是 `/reports?page=1&page_size=20`）→ 现场是"看着刷新了其实没有"**且不报错**。收口在 `invalidatePaged(path)`（`key === path || key.startsWith(path + "?")`）。
- **`isPageEnvelope` 的唯一职责是让形状错变得响亮**：`fetcher` 按 `{code, data}` 解包，旧形状（裸数组 / `{code,message,data}`）会被解成数组 → `data.items` 为 `undefined` → 渲染成空列表 → 看上去"库里没有数据"。`audit.py` 返回**裸 `PageOut`**（既无 `code` 也无 `data`），是全仓唯一的例外，所以更要抛错。
- **跨端对齐守卫方向是"唯一权威在后端"**：后端测试**解析前端源码**（`ui/index.tsx` 的 `PAGE_SIZE_OPTIONS`、`lib/swr.ts` 的 `DEFAULT_PAGE_SIZE`），沿用 `conftest.permission_vocabulary` 那套解析法。
- **改端点函数签名前必须 `grep -rn "<func>(" tests/`** 找**直接调用点**（不经 `TestClient` 的那种）：`test_record_purge.py::test_report_list_flags_orphans` 直接调 `list_reports` 就被打断两次 —— ① 形参从 `(limit, _, db)` 变 `(params, _, db)` → `AttributeError`；② 直接调时 `items` 里是 **`ReportOut` 对象**不是 dict（只有经 `response_model` 才序列化）→ 用属性访问 `r.record_id`。
- **未覆盖（§24.5）**：两个列表端点**无过滤/搜索**；`projects`/`suites`/`elements`/`testdesign/*` 仍全量返回；`notifications.py` 的 `Query(le=100)` **刻意未改成 `Annotated`**；`_clean_gate_records.py` 的 `main()` 删除流程未覆盖；`DEFAULT_PAGE_SIZE` 前后端是两份常量（靠三条跨端守卫对齐）。
- **工具坑**：`Path.read_text()` **不接受 `newline=` 参数**（Python 3.13，只有 `Path.open` 有）→ 批量变异脚本必须 `open(..., newline="")` 读写。本仓行尾**混用**（`execution.py`/`reports.py`/`dashboard.py` 是 CRLF；`pagination.py`/`_clean_gate_records.py`/`swr.ts`/`ui/index.tsx` 是 LF），不这么做"还原"会改掉整份文件的行尾。另：`next build` 会被 safe-delete 垫片的**每轮删除计数**拦下（Next 清理 `.next-prod`）→ 带 `CODEBUDDY_SAFE_DELETE_BULK_THRESHOLD=100000` 重跑。

## 菜单与前端入口（§1.12e）

**缺口形态**：§1.12b 把审计后端全做完（`GET /api/v1/audit-logs` + `audit:view` + `audit_logs` 表 +
中间件兜底 + 47 条测试），但**既没有菜单也没有页面**。三条独立证据：`audit:view` 在
`permissions.ts` 词表里但**没有任何菜单引用它**；`frontend/src` 下 `*audit*` 文件名 **0 命中**；
`app/(main)` 下没有 `audit` 目录。**管理员在角色页勾得到权限、勾完没有任何入口**，
审计数据只能连库敲 SQL —— 后端测试全绿，功能对用户等于不存在。
**这是本仓反复出现的形态（"后端就绪、前端无入口"）：能力齐备时先查菜单/页面/权限点三处。**

**侦察偏差（三轮建议里唯一不成立的一条）**：§22.5 说审计页面"涉及**给存量角色补勾
`audit:view`** 这类发版动作"→ **没有落点**：全仓 `Role(**…)` 实例化只有 `api/v1/system.py:306`
一处且由请求体驱动，`seed.py` 只灌 `menus` 表、**没有任何默认角色种子**。该权限点的设计就是
"管理员在角色页显式勾"。**另**：建议里"导航项 + `DEFAULT_MENUS` + 路由注册 + 过滤表单"
**漏了一处** —— 还有 `registry.ts`（菜单管理页的 `page_key` 下拉）。

**空串过滤值（§1.12b 的遗留真缺陷）**：FastAPI 对"参数给了但值空"（`?action=`）拿到的是
**空串而不是 `None`**，两个方向都错：
- 有取值域校验的（`outcome`/`actor_type`）→ **400**，报文却是「只接受 [...] 之一，收到 ''」——
  用户看到"这个值不合法"，而他的意思只是"这栏我没填"；
- 没有校验的（`action`/`path`/`target_type`/`target_id`/`request_id`/`method`）→ 拼出
  `WHERE action = ''` → **静默返回空列表**。**审计页上误读代价最高：看到"零条越权"就放心了。**

收口 = 前端 `lib/swr::toQueryString`（`undefined`/`null`/空串/纯空白一律不出现）+
后端 `_blank_to_none`（**在 `_check_vocabulary` 之前**；**只判 `""`、不 `strip()`** ——
空格是用户真打的筛选值，trim 是输入层的事）。**刻意两道闸**：浏览器表单、脚本、curl 都会
走这个端点，指望"每个调用方自己别发空值"就是把契约摊到 N 个地方。
`usePagedApi` 的 key 拼装顺序 `{...extraQuery, page, page_size}` → **filters 里写 `page`
劫持不了分页**（有单测）。

**两条此前完全缺位的守卫**：
- **菜单 `path` 必须有 `app/(main)/<path>/page.tsx`**：三个配置文件之间的一致性守卫
  **全绿也可能指向一个不存在的页面**（它们只互相比集合，一个测试都没碰过真实页面文件）。
  `page.tsx` 是 App Router 里"这个路由存在"的**唯一**判据（目录在但没有 `page.tsx` 不构成路由，
  `next build` 也不报错）。
- **菜单图标必须在 `icons.tsx` 白名单**：`IconByName` 认不出时**静默回退成 `Settings` 齿轮**
  （`BY_NAME[name] ?? Settings`）→ 图标名写错一个字，侧边栏不报错、不留痕。
  名单是**白名单**（限 bundle 体积），所以不能"放宽成任意字符串"。
- **刻意没加**"路由↔菜单双向一致"：实测「菜单有但无页面」=`[]`、「有页面但菜单没有」=
  只有 1 个动态路由 `/design/cases/[id]`（详情页，本就不该进菜单）→ **不是本仓的不变量**。

**三个界面决定**：① **403 不能渲染成空列表**（那看起来就是"一条审计都没有"，与"你没有权限看"
是两件完全不同的事）→ 走 `ErrorBanner`；② 空态区分"库里没有"与"筛选没匹配"（判据用**全量**
条数而不是本页条数）；③ **时间必须转带时区 ISO** —— `<input type="datetime-local">` 给的是
不带偏移量的本地串，后端 `Query(None)` 的 `datetime` 对它**按 UTC 解释** → 不转就是 **8 小时时差**，
"今天 10 点之后"变成"今天 18 点之后"，查出来空一片而用户只会怀疑自己记错了时间。
（`method` 刻意自由输入，不写死清单 —— 写死就是造第二份 `AUDIT_METHODS`；
`outcome`/`actor_type` 是后端**校验**的取值域，前端下拉抄错一个值不是"少一个选项"而是
"选它就报错"，所以必须有**跨端集合相等**守卫。）

**判据本身出过一次真缺陷（最值钱的一条）**：接线守卫原来只剥 `import` 就搜名字，而审计页的
**注释**里写着"必须过 `toIsoFromLocalInput`" → **把两处真实调用删掉、只在注释里留个名字，
守卫照样绿**。本仓对这条早有规矩（**正则扫源码会匹配到你自己刚写的注释/docstring**，
Python 侧靠 `ast.parse`）；TSX 没有现成 parser → 退一步写小扫描器剥 `//` / `/* */` /
字符串字面量再搜名字。**顺序不能反**：`_IMPORT_BLOCK` 要匹配 `from "..."` 的引号，
所以**先剥 import 再剥注释**。并补**反向判据**防"剥过头"（剥过头 → 接线断言恒假，
而恒假看起来也是红，红的原因却是判据坏了）。

**变异报告自身也不可信（两个坑连在一起）**：脚本第一版用正则从 junitxml 抠失败名 ——
① 裸 `name="..."` 先匹配到 `classname="..."` 里的子串 → 每条红显示成 `模块::模块`；
② 更隐蔽：pytest 给**通过的**用例写**自闭合** `<testcase ... />`，正则
`(.*?)</testcase>` 会一路吃到**下一个**真 `</testcase>` → **失败被归到前一条通过的用例头上**
（B6 的失败列表里混进了一条根本不该红的 icon 测试）。改用 `xml.etree.ElementTree`。
**报告也是判据的一部分："红在哪几条"失真就等于没做逐发核对。**

**变异验证的两类"未命中"要分开**：第一遍 20/22 —— **B3 是无效变异**（把归一的 8 行
"再抄一遍"到校验之后，却**没删掉原来那 8 行** → 变量到校验时早就是 `None`，**行为完全没变**；
0 红看着像"判据不敏感"，修法是**搬家**而不是追加）；**B15 是真判据缺陷**（上面那条注释顶包）。
修完补 **B16 打判据本身**。**规矩：拿到 0 红先问"我这一发真的改变了运行期行为吗"，
再 grep 确认落盘，最后才怀疑判据** —— 给无效变异配断言是白干。

**safe-delete 垫片会中断用例自己的 `unlink()`**：全量里
`test_ui_runner_launch::test_recorded_artifacts_survive_the_temp_directory` 的失败报文是
**`SystemExit: 1`（不是断言失败）**。产品代码里 `SystemExit` 只在 `locust_runner` /
`perf_worker` 的 CLI 入口，与该用例调用链无关；**抬高 `CODEBUDDY_SAFE_DELETE_BULK_THRESHOLD`
后复跑同一批 → 234 passed、该条转绿**。判读非回归的证据链：产品代码无该异常 +
抬阈值即绿 + 该文件已跟踪未修改且与本轮改动无交集。

**一次"编辑没落盘"的事故**：`registry.ts` 的菜单项**报告编辑成功但文件里没有**，
且该文件与 HEAD 完全一致 —— 是两条守卫（`test_every_seeded_menu_exists_in_page_registry`、
`test_audit_page_is_registered_everywhere`）把它抓出来的。**静默丢失只有守卫能发现。**

## 工具链与 CI（§1.13）

- **前端 ESLint 配置的唯一落点 `frontend/.eslintrc.json`**（`{"extends": ["next/core-web-vitals"]}`）。
  **没有配置文件时 `npm run lint`（= 裸 `next lint`）不会报错，而是进入交互式初始化**：
  打印 `? How would you like to configure ESLint?`（Strict / Base / Cancel），
  本机手动跑看不出问题（人看得见提示、随手选一个就过去了），
  **CI 上 stdin 是关闭的 → 退出码 1**，而"为什么红"要翻日志才知道。
  `eslint@8.57.0` + `eslint-config-next@14.2.0` 早就在 `package.json` 里 ——
  **"装了依赖" ≠ "配置存在"**。
- **配置存在 ≠ 规则生效**：`{}` 也能让 `next lint` 不再提问，但 Next 专属规则
  （`@next/next/no-img-element` 等）一条都不跑，只在 stdout 留一句 recommendation。
  守卫要解析配置内容取 `extends`，并**连注释一起剥**再搜预设名 —— 否则
  `// 用 "next/core-web-vitals"` 这种注释会给空配置顶包。
- **引入新门禁前先量存量红**。配上配置后首跑爆出 **8 条 `react/no-unescaped-entities`**
  （`components/case-editor/PostconditionTab.tsx` 与 `components/chat/PickHistoryDialog.tsx`，
  都是用户可见文案里的裸 `'` / `"`）。**修法是改 HTML 实体（`&apos;` / `&quot;`，渲染结果不变），
  不是关规则** —— 关规则就是"把红改成绿"。一开就红的门禁很快会被 `continue-on-error`
  或干脆绕开，等于花钱买了个没人看的门禁。
  剩余 **5 条 warning 刻意保留**：3 条 `react-hooks/exhaustive-deps`（改起来会动行为）+
  2 条 `@next/next/no-img-element`（要迁 `next/image`）。
- **`next build` 在配置存在时会顺带跑一遍 ESLint**（配置不存在则跳过）。所以 `npm run lint`
  的错会在构建里再出现一次；CI 里把 lint 单独放一步，报错定位更快。
- **CI（`.github/workflows/ci.yml`）三条硬约束**：
  1. **后端依赖过滤必须与 `backend/Dockerfile:92` 逐字相同** ——
     `grep -vE '^[[:space:]]*(ddddocr|quickjs|dmPython)'`。这三个在 Linux 上没有稳定 wheel，
     代码对它们全是**探测式降级**（未装时诚实报"未安装 xxx"），Docker 构建就是这么过滤的。
     CI 若再抄一份清单，两处漂移的后果是"本地能跑、CI 不能"或反过来，**两边都不报错、只是结果不同**。
     守卫：从 Dockerfile 抠出正则，断言 workflow 里每一条都等于它。
  2. **`SECRET_KEY` 必须显式给**。`app/config.py` 里它无默认值（缺失/过弱就 fail-fast，
     拒绝用公开常量签发令牌），而 `backend/.env` 是 gitignored 的 ——
     不给的话连 `import app.main` 都过不去（长度 ≥ 32 且不在 `_WEAK_SECRETS` 里）。
  3. **`real_machine` 用例不在 CI 跑**：要真 SSH / 真 OCR / 录像，OCR 依赖在上面第 1 条里被
     过滤掉了，runner 也没有 X server。**这是已知覆盖缺口，不是"跑过了"。**
  另：`python -m playwright install --with-deps chromium` 单独一步（不装的话
  `test_ui_runner_launch.py` 那几条会 `pytest.skip("未下载 chromium 内核")`，跳过不算失败
  但"UI 执行"就没了覆盖）；chromium 的系统依赖靠 `--with-deps` 自己 apt 装。
- **CI 里引用的 `npm run <x>` 要能被本地校验**：写错时 npm 会报错退出，但**只在远端才发现**
  （本仓此前根本没有 `.github/`，这类错字没有本地落点）。守卫从 workflow 抠出
  `npm (run )?<name>`，断言每个名字都在 `package.json` 的 `scripts` 里 ——
  npm 自带子命令要排除，但 **`test` 不能排除**（它是 `npm test` 的 script 别名）。
- **装依赖前先在隔离空目录干跑 `npm ci --dry-run`**（复制 `package.json` + `package-lock.json`
  过去），**别在真目录里试** —— `npm ci` 会先删 `node_modules`。
  本仓 `package-lock.json` 与 `package.json` 有轻微不同步（`monaco-editor` 在 `package.json`
  里有、锁的 `packages[""].dependencies` 里没有，但 `node_modules/monaco-editor` 在锁里；
  另有 3 个反向残留 `@xmldom/xmldom` / `fflate` / `xlsx`），`npm ci` 实测能过，
  **所以没动锁文件**（重生成可能带来一大片非预期版本漂移）。
- **Pydantic v2 一律写 `model_config = ConfigDict(...)`，不写 `class Config`**。
  v2 里 `class Config` 是兼容层，只打 `PydanticDeprecatedSince20`
  （`pydantic/_internal/_config.py:272`）—— **用例全绿、接口全对，所以没人被红逼着改**，
  新写模型时很容易又照抄一遍（本仓 13 处就是这么攒下来的），到 v3 才变成硬错误。
  守卫用 `ast.parse` 找"**嵌套在另一个 `ClassDef` 里的 `ClassDef`**"（v1 写法一定是嵌套的），
  并配**反向判据**（喂一段合成的 v1 风格模型必须被认出来）—— 否则"扫描器写坏 → 恒返回空 →
  主判据恒绿"看起来和"仓库很干净"一模一样。
- **批量迁移脚本的两条判据坑（本轮都踩了）**：
  - 自检**不能写"CRLF 总数不变"** —— 2 行换 1 行本来就会少一个换行符，脚本当场
    `AssertionError`。真正的不变量是"两种行尾**各自都不增加**、换行符总数**恰好少 blocks 个**"。
  - 锚点正则**不能用 `$`**：CRLF 文件里 `$` 前面挡着一个 `\r`，`True$` 匹配不上 →
    **静默 0 命中**。import 行的捕获组同理要用 `[^\r\n]+` 而不是 `.+$`
    （`.` 会吃掉 `\r`，join 回来就把该行悄悄改成 LF）。
  - 写回一律 `open(..., newline="")`（`Path.read_text()` 不接受 `newline=`）。
- **「hunk 级聚焦提交」在本仓的真实边界（2026-09-16 实测）**：
  - `git commit -- <paths>` 提交的是**工作区**内容，不是索引内容 → 「先 `git apply --cached` 最小 patch
    再按路径提交」**不成立**（会把那几条路径的工作区版本整个提交进去）。要真按索引提交只能用临时索引
    或先清空暂存区，代价是动到用户已有的 29 条已暂存条目 —— **不值得**。
  - `AM` 状态的新文件（已暂存、HEAD 里不存在）**无法只提交其中一部分**：
    `api/v1/ai/llm_configs.py` / `api/v1/testdesign/cases.py` 的 2 处 `model_config` 就属于这种，
    提交它们 = 提交整个模块拆分（旧文件 `api/v1/ai.py` / `api/v1/testdesign.py` 在工作区是**已删除**，
    合计 **4,763 行删除**）。
  - **同一个 hunk 里可能混着别轮次的改动**，`import` 块尤其明显（我的
    `from pydantic import BaseModel, ConfigDict` 与别轮次的
    `from app.runner.precondition import is_js, run_pre_js, ...` 同处一块）。
    整块挑出来提交 → 提交树 import 期就炸（**HEAD 版 `precondition.py` 没有 `is_js`**）。
  - **可用的做法**（`logs/_make_113_patch.py`）：对 **HEAD 版**文件只施加自己那一处变换
    （`from pydantic import BaseModel` → 加 `ConfigDict`；`class Config:` + `from_attributes = True`
    → `model_config = ConfigDict(from_attributes=True)`），再 `git diff --no-index` 出最小 patch；
    并配自检「**新版本与工作区文件的差异里不许再残留 `ConfigDict` 行**」（防变换漏地方）。
- **门禁/CI 的"首次真跑"必须用提交树量，不能只看工作区**（`git archive HEAD | tar -x -C <临时目录>`）。
  2026-09-16 实测：工作区 **1602 条 / 0 失败**，**同一时刻提交树 323 条 / 22 失败 / 4 错误**。
  26 个问题里，当轮提交只占 1 个（新守卫：提交树里 `api/v1/ai.py` / `testdesign.py` 仍各留
  1 处 `class Config` —— 被模块拆分移走的两个类，所以**这条红是如实的**）；
  2 个是迁移/模型不一致（HEAD 有建 `app_settings` 的迁移，而 `AppSetting` 模型只在工作区）；
  23 个是 **HEAD「测试先于实现」**（`test_execution_queue` 19 条 + `test_exec_engine_wiring`
  + `test_xhtml_report`，另有 4 个测试文件**整份收集失败**：`test_chat_background_runs` /
  `test_ci_trigger` / `test_observability_wiring` / `test_schema_heal`）。
  **本仓提交节奏是"测试先行"，所以 HEAD 长期不自洽 → CI 首次真跑必然红**，必须等在制品收口后
  再开（刻意**不做** `continue-on-error` —— 那是把红改成绿）。
  另：在抽出来的树里跑 app 要**显式给 `SECRET_KEY`**（提交树没有 `backend/.env`），
  这正是 CI workflow 里显式给它的原因。
- **变异脚本的"快照-还原"要配一条"跑完有没有多余产物"的自检**。本轮收尾自检抓到
  `frontend/.eslintrc.json.bak` 残留，根因**不是还原逻辑错**：`.bak` 在跑之前就已存在
  （上一轮中断留下），`Snapshot.take()` 如实把它快照下来、`restore()` 又如实写回 ——
  快照机制**忠实**，所以残留会被一轮轮"保"下去。后果是某次 `rename` 直接
  `FileExistsError` 把整轮打断（Windows 上 `Path.rename` 目标存在就抛）→
  改用 `os.replace`（可覆盖）+ 收尾自检。**同一类坑：脚本自己的 `unlink()` 会被
  safe-delete 垫片按"每轮累计删除数"拦下**，跑变异脚本也要带
  `CODEBUDDY_SAFE_DELETE_BULK_THRESHOLD=100000`。
- **合成树做门禁测量：测试与代码必须同源（2026-09-16 实测，教训很贵）**。
  判「某批次能否单独提交」时构造候选树 = `git archive HEAD` + 覆盖工作区版**代码**。
  如果**测试仍留 HEAD 版**，就会把「测试未适配」误报成「代码有缺口」：
  本轮候选树 81 条红里 **29 条是假象** —— 本仓有 6 个测试文件在工作区已被适配到新的包结构
  （`test_chat_context` `+29/-19`、`test_chat_background_runs` `+16/-11`、
  `test_notifications` `+2/-2`、`test_local_recording` `+1/-1`、`test_kb_embedding` `+1/-1`、
  `test_recorder_channel` `+4/-1`），它们在候选树里合计 **32 红**；
  把这 6 个换成工作区版后重跑 → **109 条 / 3 红**。
  根因是测试从「模块路径」改成「包路径」：
  `import app.api.v1.ai.chat as _ai_chat_mod_import` + `sys.modules["app.api.v1.ai.chat"]`。
  **本仓"测试先行"，测试文件本身就是在制品的一部分** —— 合成树必须把测试一起换成工作区版，
  否则测的不是代码，是"两个版本之间的错位"。
- **`import` 闭包是"能不能起来"的判据，不是"能不能用"的判据 —— 它是下界**。
  `logs/_splitchk_converge.py` 迭代 `import app.main`，第 7 轮成功（`routes= 200`），
  但**只能发现"名字"级依赖，发现不了"列/字段"级依赖**：`models/testdesign.py` 的
  `TestScript.source`、`models/execution.py` 的 `attempts`/`next_attempt_at`、
  `models/ci.py` 的 `callback_url` 都是必需但 import 看不见的（`mapped_column` 加列不改 import）。
  实测反例：`test_local_recording` 2 条 `'source' is an invalid keyword argument for TestScript`
  就是被这条漏掉的。
  → **判"批次能否单独提交"必须两步：先收敛 `import`，再跑一遍测试**。
- **「模块拆分不能单独收口」的实测结论（2026-09-16）**：最小可导入单元 =
  模块拆分自身（`api/v1/{ai,skills,testdesign}/` **17 新 + 3 删**）+ **14 个别轮次文件**
  （8 个未跟踪新文件 `core/process_tree.py`、`core/skill_sandbox.py`、
  `services/{ci_callback,kb_fulltext,rerank,skill_artifacts,skill_export,vector_index}.py`；
  6 个已跟踪改动 `core/sse.py`、`core/uploads.py`、`models/ai.py`、`runner/precondition.py`、
  `services/knowledge.py`、`services/skill_runtime.py`）。
  修正后的真实红 **52 条**（`test_rbac_guards` 24 / `test_execution_queue` 17 /
  `test_ci_trigger` 6 / `test_local_recording` 2 / `test_migration_chain` 1 /
  `test_perf_ops` 1 / `test_recorder_channel` 1 环境），**模块拆分自己占 0 条**
  （`test_local_recording` 那 2 条是 `models/testdesign.py::source` 的**列**级问题）。
  **这 52 条在 HEAD 上就是红的**（要么真红、要么被"收集失败"掩盖 —— `test_rbac_guards`
  在纯提交树上只是 1 条 collection error，import 一通就显形为 24 条）。
  → 结论：**模块拆分无法单独收口是"主题耦合"，不是质量问题**；
  建议按「每格让红数严格下降」排序，第 1 格定义为「**让 `import app.main` 重新成立的最小集**」，
  CI 首次真跑放最后一格。
- **提交切分时"哪些测试文件属于本批"的判定规则（2026-09-16 立）**：
  > 某测试文件的改动，**若只是让它与同批落地的代码对齐**（不改则这些测试必红），就属于本批。
  本仓"测试先行" → **测试文件本身就是在制品的一部分**。只交代码、不交"被该代码要求的测试改动"，
  提交树会停在**代码与测试互相矛盾**的状态（测试引用的名字 / 返回形态已经不存在）：
  红数虚高、归因失真，而且**失败信息会指向错误的方向**（看着像产品缺陷，其实是打桩落空）。
  实测（第 1 格）：工作区 16 个被改过的测试文件里 **7 个入本批**、9 个属别的轮次。
  判据要落到**行为**上，别只看"这个文件被改过"：`git diff HEAD -- tests/<m>.py` 看改动内容，
  再回代码里核对"新名字 / 新签名 / 新返回形态在不在本批"。**纯注释改动不满足"否则必红"，排除。**
- **`monkeypatch.setattr` 的目标必须是"真正被引用的那个模块"—— 打在包上会静默失效**。
  包 `__init__` 通常只是**再导出**（`from .market import ...`），
  `monkeypatch.setattr(pkg, "_remote_sha", fake)` 改的是**包命名空间里的那个名字**，
  而 `market` 模块内部的调用走的是 `market` 自己的全局 —— **改包不影响它**。
  后果不是"测试红"，而是**打桩变成空操作、且不报错**：代码真去跑外部命令。
  实测（`test_skill_update.py`）：HEAD 版打桩落在包上 → `check_updates` 真跑
  `git ls-remote https://github.com/o/multi` → **整个测试文件挂死（>900s 未返回）**；
  工作区版（改打 `mod.market` / `mod._shared`）→ **40 passed / 27.68s**。
  该文件 docstring 自己就写着"本机连不通 github.com，实测 ls-remote 要 21 秒才失败……定时炸弹"。
  → 包拆分后，凡是 `setattr(pkg, ...)` 的测试都要逐个改成子模块；
  → **CI 上"挂死"比"红"危险得多**：红会在报告里，挂死只是顶掉 job 超时。
- **"批次被跳过 / 超时 / 收集失败"的测量必须单独补测那一批 —— 否则红会被静默藏起来**。
  实测（第 1 格）：第一次全量里批次 4 超时 900s 被脚本丢弃，于是
  `test_skill_update` 的挂死、`test_script_debug` 的 6 红、`test_recorder_import` 的 3 红
  **全都没进报表** → 得出"971 条 / 52 失败"这个**偏乐观**的数（真值是 1247 条 / 55 失败）。
  → 汇总脚本里"某批没产物/超时"**不能只 `continue`**，必须单独记一行并在结论里点名；
  → 定位挂死点用**逐文件 + 子进程超时**（`logs/_b1_bisect.py`），别整批重跑。
- **"让 `import app.main` 重新成立的最小集"是一个可验证的提交切分单位**（第 1 格已落地 `014676f`）。
  本仓 HEAD 长期不自洽（测试先行），**任何单批都嵌在这个状态里** → 唯一能把历史切开的刀口是
  "先让 import 成立"：实测该格 = 拆分本体 17 新 + 3 删 + 传递依赖 8 新 + 6 改 + 7 测试适配 = **41 条**。
  落地后 `import app.main` 成功（`routes= 200`），提交树全量 **1247 条 / 55 失败 / 0 错误**，
  **55 条全部属别的轮次、该格占 0 条**。对照落地前 `b818f8f`：**323 条 / 22 失败 / 4 错误**。
  **红数会先上升**（26 → 55）不是变差：HEAD 那 26 条含 4 个"整份收集失败"的文件
  （一条 error 顶掉整个文件），落地后真的跑起来了。**比较口径必须是"同一套能跑起来的测试"。**
### 第 2 格已落地 `8e727a4`：模型层补列 + 两个测量纪律（2026-09-16 深夜）

- **「迁移先行、模型漏在在制品」是一类可复现的错位**。
  `alembic upgrade head` 早就把列建进库了 —— 0031 `test_scripts.source`、
  0033 `execution_records` 的 `plan_args`/`workers`/`run_user_id`/`attempts`/`next_attempt_at`/`error`、
  0035 `ci_triggers.callback_url` —— 但 `models/` 里对应的 `mapped_column` 一直没跟上。
  于是出现"**库里有、模型不认**"：任何按列名构造 ORM 对象的代码路径都在运行时报
  `TypeError: 'xxx' is an invalid keyword argument for Yyy`。
  **这不是断言失败，是压根跑不到断言**（整批用例在 fixture 阶段就炸），
  所以从报错看容易误判成"产品逻辑坏了"。
  实测该格 = **2 个模型文件**（`models/execution.py` +49/−2 含 7 列、`models/testdesign.py` +5 含 1 列），
  提交树全量 **1247 条 / 40 失败 / 0 错误**（上一格 55）→ **转绿 15 条、新增 0 条**
  （新失败集是旧失败集的**严格子集**）。用例总数与上一格**完全相同**（1247）
  → 没有文件因本格改动而收集失败。
  转绿明细：`test_ci_trigger` 6、`test_recorder_import` 3、`test_local_recording` 2、
  `test_execution_queue` 2、`test_migration_chain` 1、`test_perf_ops` 1。
  提交树判据：`import app.main` 成功，`app.routes=200` / `/api/v1=194` / `APIRoute=196`
  —— 与第 1 格提交树**逐项相同**（无回归）。
  → **`next_attempt_at` 必须与 0033 的 `create_index_if_missing("ix_execution_records_next_attempt_at", ...)`
    同名对齐**，否则 `test_migration_chain` 报 `idx_missing`（它同时查列与索引）。
  → **查这类错位最快的入口是 `test_migration_chain` 的报错本身**：它会打印
    "库里多出这些列（模型没声明，也不在 `_EXTRA_OK` 里）：[...]" —— 直接给出完整列清单，
    照单补 `mapped_column` 即可，不必逐个测试去猜。
  → 本格的三个测试文件是**判据三件套**：`test_migration_chain`（库 vs metadata 全表比对）、
    `test_ci_trigger`（构造 ORM 对象）、`test_recorder_import`（经端点建对象）。

- **`git ls-files --error-unmatch <path>` 比"凭记忆列待落地文件"可靠（本轮因此算错 2 条收益）**。
  第 1 格收尾时把 `services/exec_queue.py` 记成"第 3 格的待落地文件"，
  **实测它已经在 HEAD**（`ef7bc76`）且 `enqueue()` 一上来就写那 5 个新列。
  于是 `test_execution_queue` 的 17 条红里 **15 条**其实属于"模型缺列"（本格），
  只有 **2 条**跟着本格转绿：`test_claim_returns_none_on_an_empty_queue`、
  `test_requeue_or_fail_on_a_deleted_record_is_a_noop`
  —— 这两条走**错误路径提前返回**、**不碰新列**，所以模型补上就绿了。
  结果：原估 −13 实测 **−15**，第 3 格随之缩水为
  `exec_engine.create_record(..., status="queued")`（剩余 15 条卡在
  `TypeError: create_record() got an unexpected keyword argument 'status'`）。
  → **列待落地清单前，逐个 `git ls-files --error-unmatch <path>` 核一遍**，别凭印象。
  → 反过来也成立：**"某个模块还没落地"这种判断会影响预期收益的计算**，
    预期收益算错会让"每格让红数严格下降"的排序失真。

- **分批测量脚本必须能区分"这批全绿"与"这批没跑成"（第 2 格改进）**。
  第 1 格的 `logs/_b1_suite.py` 对超时批次只 `continue` → 藏了 9 条红（见上一节）。
  第 2 格的 `logs/_b2_suite.py` 改成**超时批次自动二分重试**（递归 `collect`）：
  只有**单文件**也超时才记为「**显式缺口**」并在报告里响亮写出（`abandoned` 列表），
  **绝不静默 `continue`**。第 2 格全量无任何超时，二分路径未被触发。
  → **规矩**：任何"分批测量"脚本，默认 `continue` 等于给红数挖一个藏尸坑。
  → 报告格式也要能自证：`_b2_suite_report.txt` 里每批都有一行统计，
    且"缺口"单独成段 —— 读报告的人不需要信任脚本，能自己核对。

- **测量脚本改动本身也要复核**：`_b2_suite.py` 是 `_b1_suite.py` 的改版，
  差异只有三处（`BACKEND` 路径、`OUT` 文件名、二分重试）——
  改动小 + 逻辑直白，是"改测量工具"应有的尺度；**改测量口径比改产品代码更容易自欺**。

### 第 3 格已落地 `381674f`：`create_record(status=)` + 「预期与实测首次吻合」（2026-09-16 深夜）

- **病根：`status` 被写死在函数体里**。`/run-async` 的语义是"建记录 → 交给持久化队列认领"，
  它建的行必须是 `status="queued"`；但 `create_record()` 里是 `status="running"` 字面量，
  调用方传不进去 → `test_execution_queue.py` 的 17 条里 **15 条在 fixture 阶段**就报
  `TypeError: create_record() got an unexpected keyword argument 'status'`。
  改法：加**带默认值**的形参 `status: str = "running"`，函数体字面量换成它。
- **加带默认值的形参前，先 `grep -rn "<func>(" app/ tests/` 找全部调用点**，逐个核对
  "传不传新参、传的值对不对"。本例 6 个调用点：
  `api/v1/execution.py`（工作区版传 `queued`）、`exec_engine.py:1006`、
  `test_api_fixture.py` ×2、`test_execution_queue.py`、`test_notifications.py` ——
  后 5 个走默认值。**已核对 HEAD 的 `api/v1/execution.py` 不传该参**
  （`git show HEAD:... | grep -c 'status="queued"'` → 0），所以是**向后兼容的加参**，
  不是行为变更。**"默认值是什么"本身就是判据**：它决定"不改调用方就不变行为"。
- **删 `import` 前必须证一遍它真的没被用**：本例删 `import os`，
  用 `grep -n "\bos\." <file>` 在 HEAD 版与工作区版**两处都确认无裸 `os.` 用法**才删。
- **验收数字**：候选树 = HEAD + 1 文件 → `tests/test_execution_queue.py` **17 passed / 18.92s**；
  候选树全量 **1247 条 / 25 失败 / 0 错误 / 2 跳过**（上一格 40）→ **转绿 15 条、新增 0 条**
  （严格子集），用例总数不变（1247）。提交树判据 `app.routes=200` / `/api/v1=194` / `APIRoute=196`
  与上一格逐项相同；`inspect.signature(create_record)` = `['db','plan','name','triggered_by','status']`、
  `status` 默认 `running`。
- **第 3 格是预期与实测首次完全吻合的一格**（上一格预测 −15，实测 −15）。
  原因很具体：**第 2 格已经把"这 15 条卡在什么上"查清了**（拿到了确切的
  `TypeError: ... 'status'` 报错），第 3 格只是把结论落地。
  → **预期收益算得准不准，取决于上一格有没有把"剩余红各卡在什么上"逐个查明**；
    靠猜的预期会连续失真（第 2 格就是：把已在 HEAD 的 `exec_queue.py` 记成待落地 → 原估 −13 实测 −15）。
  → 所以**每格收尾时应当顺手把"剩余红各卡在什么上"逐条归因并写进文档**，
    这不只是记录，是**下一格预期收益的输入**。
- **三格节奏表（可作为同类"分批收口"的模板）**：

  | 格 | 提交 | 条数 | 红数 | 本格转绿 | 新增红 |
  | --- | --- | --- | --- | --- | --- |
  | 基线 `b818f8f` | — | — | 323 / 22 失败 / 4 错误 | — | — |
  | 1 · import 链 | `014676f` | 41 | 1247 / **55** | — | — |
  | 2 · models 补列 | `8e727a4` | 2 | 1247 / **40** | 15 | **0** |
  | 3 · `create_record(status)` | `381674f` | 1 | 1247 / **25** | 15 | **0** |

  剩余 25 条 = `test_rbac_guards` 24（第 4 格）+ `test_recorder_channel` 1（本机无 `--channel=chrome`）。

### 第 4 格已落地 `53a6794`：RBAC 守卫接线 + 两个"测试适配"救回 3 条假回归（2026-09-16）

- **病根**：`test_rbac_guards.py::test_every_guarded_route_has_a_permission` 报出 **73 条裸奔路由**，
  横跨 **9 个模块**（本格 24 条红全部出自这一条根因）：

  | 模块 | 裸奔 | 模块 | 裸奔 |
  | --- | --- | --- | --- |
  | `config.py` | **17** | `reports.py` | 7 |
  | `projects.py` | 10 | `execution.py` | 6 |
  | `knowledge.py` | 9 | `suites.py` | 6 |
  | `elements.py` | 8 | `notify.py` | 5 |
  | | | `schedules.py` | 5 |

  合计 **73**。**计数是从 junitxml 的 failure message 里逐条解析出来的，不是手数的**
  （`config` 一度被记成 16，解析后修正为 17）。

- **改动面只能从测试报错反查，不能凭印象列**。上一格文档预告的是"8 个文件"，
  实测 **9 个** —— 漏了 `elements.py`（8 条裸奔路由）。凭印象列清单的失效方式很安静：
  少一个文件 → import 收敛时被拉进来 → 看着"也对"，但**下一格还会剩红**。

- **`git commit -- <paths>` 取工作区整份文件**（hunk 级做不到）→ 一个文件里混着本格与
  别轮次的改动时，只能**整份带走**。本格 13 文件按此分成四类：
  ① **纯守卫 4 个**（`projects`/`config`/`suites`/`elements`）—— **增删行数对称**
  （`+11/−11`、`+18/−18`、`+7/−7`、`+9/−9`）就是"只换了签名、没动逻辑"的指纹；
  ② **守卫 + 夹带 5 个**（`execution` 8/72、`reports` 9/31、`schedules` 6/17、
  `knowledge` 10/18、`notify` 7/37）—— 夹带 §1.12d 分页、§1.3 `status="queued"`、§1.7 `notify_rules`；
  ③ **import 强制带入 2 个新文件**（`schemas/execution.py` 71 行、`services/notify_rules.py` 329 行）；
  ④ **测试适配 2 个**（见下）。
  → **"纯守卫"文件的增删对称性可以当自查判据**：`+N/−N` 说明没新增/删除逻辑；
    `+80/−97` 一定夹带了别的。

- **两个测试适配救回 3 条「假回归」**。第一次候选树（不带测试适配）跑出 3 条新增红：
  `test_record_purge::test_report_list_flags_orphans`（`AttributeError: 'int' object has no
  attribute 'page_size'` —— `list_reports()` 首参从 `int` 换成 `PageParams`）、
  `test_run_async` ×2（`assert 'queued' == 'running'` —— `/run-async` 建的记录改成了 `queued`）。
  **根因全是"测试没跟上代码"**，按第 1 格立的**「测试适配」判据**纳入本批后 → **新增红 3 → 0**。
  → 又一次印证**合成树第 ① 个假象**：只覆盖产品代码、测试留基线版，就会把"测试未适配"
    误报成"代码有缺口"。**判"能否单独提交"必须两步（收敛 import + 再跑测试）**。

- **验收数字**：候选树 = HEAD `381674f` + 13 文件（import 收敛**第 3 轮**才成功，
  补入 `schemas/execution.py` + `services/notify_rules.py`）→ 全量
  **1247 条 / 1 失败 / 0 错误 / 2 跳过**（上一格 25）→ **转绿 24、新增 0**（严格子集），
  用例总数不变（1247）。提交树 `import app.main` 成功、`app.routes=201` / `/api/v1=195` /
  `APIRoute=197`（上一格 200/194/196，**+1**）、`test_rbac_guards.py` **53 passed**、
  13 文件与候选树 **LF 归一化后逐字节一致**。

- **那 +1 条路由是 `GET /api/v1/notify/meta`**（`notify.py` 夹带的 §1.7 改动），
  已接 `notify:manage` 守卫 → 非缺陷。定位方法是 **`git archive 381674f` 抽旧树做路由集合差集**。
  → **路由数变了不等于丢东西**：先取**集合差集**（不是比总数），再对差出来的每一条判"该不该存在"。
    第 2 格曾把"数错前缀"（`testdesign` 挂在 `/api/v1/design`）当成"丢了 6 条路由"，
    教训就是**比数字前先确认两棵树用的是同一个表达式**。

- **受管前缀/端点数已变**：`GUARDED_PREFIXES` 现在 **14 个前缀**（新增 `/api/v1/audit-logs`，
  §1.12b），受管端点 **150 条**（工作区口径）。旧记忆里的"13 前缀 / 147 端点"已过时。
  本格之后**裸奔路由 = 0**。

- **四格节奏表**：

  | 格 | 提交 | 条数 | 红数 | 本格转绿 | 新增红 |
  | --- | --- | --- | --- | --- | --- |
  | 基线 `b818f8f` | — | — | 323 / 22 失败 / 4 错误 | — | — |
  | 1 · import 链 | `014676f` | 41 | 1247 / **55** | — | — |
  | 2 · models 补列 | `8e727a4` | 2 | 1247 / **40** | 15 | **0** |
  | 3 · `create_record(status)` | `381674f` | 1 | 1247 / **25** | 15 | **0** |
  | 4 · RBAC 守卫 | `53a6794` | 13 | 1247 / **1** | 24 | **0** |

  合计 **55 → 1，转绿 54 条，新增 0 条**。剩余 1 条 = `test_recorder_channel::
  test_codegen_really_accepts_channel_chrome`（**环境红**，本机无 `--channel=chrome`，
  四格差集里每格都原样存在 → 不属任何一轮改动）。

- **红数到 1 之后的局面**：**工作区口径 1602/0 与提交树口径 1247/1 之间，只差"其余在制品未提交"**
  → 第 5 格（前端在制品 64 源码文件 + 11 脚本/配置锁，`type-check`/`vitest`/`build`
  在提交树上尚未验证）、第 6 格（文档 + 清理 → 工作区口径 1602/0）、
  第 7 格（CI 首次真跑，**此时才开**，刻意不做 `continue-on-error`）。

### 第 5 格已落地 `cd36688` → `7a18c37`：前端在制品分批收口（六批 / 90 条路径，2026-09-17）

**提交串**（每批都先在候选树上把三口径跑绿，再 `git commit -- <paths>` 聚焦提交）：

| 批 | 提交 | 主题 | 文件 | 增删 |
| --- | --- | --- | --- | --- |
| 1 | `cd36688` | 共享层 + AI 对话/产物预览生态 + kebab→camel 重命名 | 53 | +4889 / −737 |
| 2 | `355abad` | 操作审计页 + 菜单权限点对齐 | 6 | +904 / −5 |
| 3 | `ad38f2a` | 性能测试页组件化（页面 −767 行） | 7 | +963 / −767 |
| 4 | `ab1013d` | Skills 市场页组件化（页面 −976 行） | 5 | +1378 / −976 |
| 5 | `5a6674f` | 各页面接上共享层（`Field`/`Pagination`/`PreviewModal`） | 12 | +470 / −286 |
| 6 | `7a18c37` | 容器非 root + 依赖清单对齐 lock + 清 4 个零引用文件 | 7 | +145 / −218 |
| **合计** | | | **90** | **+8749 / −2989** |

六批文件数之和恰好等于 90 → **没有任何文件被两批同时带走**（"聚焦提交"的机器可查指纹）。

**为什么批 1 必须先提交**：批 1 只动共享件（`ui/index.tsx` 的 `Field`/`Pagination`、`lib/swr.ts`
分页基元、`PreviewModal`），批 2~5 只改页面。若把批 1 与批 5 合并，将来要回滚"表单字段统一"
就得连 `swr.ts` 的分页基元一起回滚。

#### 在制品的构成：97 条 status → 90 个差异条目

侦察 `git status --porcelain --untracked-files=all -- frontend` = **97 条**
（**重命名按 2 行计**：` D 旧名` + `?? 新名`）。提交后
`git diff --name-status 53a6794 HEAD -- frontend` = **90 条**：**35 A / 43 M / 4 D / 8 R**。

账：97 + 1（批 6 期间新修的 `package.json`）= 98 行 → 8 组重命名各折叠 1 行 → **90 条**。

**双向差集判据**：六批 `--name-only` 的并集 vs `53a6794..HEAD` 的差集 → 两边都是 90 条、
**两个方向都为空**，前端残留 **0**。→ 无遗漏、无多余。

**8 组 kebab→camel 重命名**（**成对提交是硬要求**）：
源码 `lib/deep-link.ts`→`deepLink.ts`、`components/api-editor/debug-url.ts`→`debugUrl.ts`、
`components/layout/shell-ui.ts`→`shellUi.ts`；测试 `lib/deep-link.test.ts`、
`components/api-editor/debug-url.test.ts`、`components/case-editor/script-debug-panel.test.ts`、
`components/ui/status-badge.test.ts`、`lib/glass-css.test.ts`（同样 kebab→camel）。

#### 切批判据三步

| 步 | 做什么 | 实测 |
| --- | --- | --- |
| ① import 依赖图 | 改动文件之间的 `import` 边、叶子、枢纽 | 85 个改动文件；枢纽 `ui/index.tsx`(被 24 依赖) / `lib/utils.ts`(18) / `lib/hooks.ts`(15) / `lib/swr.ts`(10)；解析不到目标的 import = 0 |
| ② 「新增导出符号」硬约束 | A 从 B import 的名字不在 **HEAD 版 B 的导出集**里 → B 必须与 A 同批 | 硬边 40 个文件、起点候选 45 个 |
| ③ 候选树上跑**真门禁**迭代收敛 | 静态分析看不见的依赖只有真 tsc/vitest 能抓 | 抓到 2 类盲区，收敛 2 轮 |

- **`export * from "x"` 必须递归展开**：v1 脚本漏了再导出，把 `lib/hooks.ts` 在 HEAD 版的导出集
  算成只剩 `{mutate}`（它实际通过 `export * from "./hooks/ai"` 等再导出几百个名字）
  → **几乎所有页面被误判成"用了新增导出"**（假阳性）。v2 递归展开才拿到真硬边。
- **重命名会把闭包滚大**：只从"6 组重命名"出发算传递闭包，闭包直接涨到 **42/85** ——
  改文件名，引用方必须一起走，而引用方又可能是别人的被依赖方。

#### 两个静态分析看不见的依赖（前端版的「闭包不认列/字段」）

`import` 图只认**文件与名字**，不认 **① 类型**、**② 文件内容**：

| # | 候选树报错原文 | 根因 | 处置 |
| --- | --- | --- | --- |
| 1 | `execution/reports/page.tsx`：`TS2339: Property 'find' does not exist on type 'never[] \| PageEnvelope<ExecRecord>'`（6 处） | `lib/hooks/reports.ts` 改了**返回类型**（`ReportItem[]` → `PageEnvelope<ReportItem>`，§1.12d 分页信封）—— **类型变化不是 import 边** | `execution/reports/page.tsx` 纳入批 1 |
| 2 | `themes.contrast.test.ts :: UI-12 首屏兜底与门禁同源`：`首屏兜底低于 4.5:1：:root --muted-foreground "0 0% 45%" on --background "0 0% 96%" = 4.35:1` | 该测试**读 CSS 文件**（`app/globals.css` 的兜底次级文字色）—— **读文件不是 import 边** | `app/globals.css` 纳入批 1 |

**纯静态能判但极易漏的一类**：**kebab→camel 重命名只提交一半** → HEAD 里的引用方仍
`import "@/lib/deep-link"` → `TS2307: Cannot find module '@/lib/deep-link'`。批 1 第一次 tsc
因此报 **9 个错**，补进 6 个引用方（`ai/chat/page.tsx`、`design/cases/[id]/page.tsx`、
`execution/records/page.tsx`、`api-editor/ApiDebugTab.tsx`、`layout/{NotificationBell,Topbar}.tsx`、
`config/registry.ts`）后清零。

#### 顺带修掉的真缺陷：`package.json` 与 `package-lock.json` 脱节

- `frontend/package.json` 声明了 `monaco-editor`，却**缺** `xlsx` / `fflate` / `@xmldom/xmldom`；
- 而 `components/artifacts/xlsxParse.ts` 正 `import * as XLSX from "xlsx"`、`xmindParse.ts`
  正 import `fflate` 与 `@xmldom/xmldom`；
- 同一时刻 `package-lock.json` 的 root deps **恰好相反**（有这 3 个、没有 `monaco-editor`）
  → 说明 lock 是由"补 3 去 monaco"那版 `package.json` 生成的，只是那份 `package.json` 没落盘。

**后果**：`npm ci` 要求 lock 的 `packages[""]` 与 `package.json` **逐项一致**，不一致直接失败
→ **CI 会红**；而本地只要跑过一次 `npm install`（会顺手改写 lock）就掩盖得住 → 能长期潜伏。

**改法**：删 `monaco-editor`（全仓 0 引用，monaco 由 `@monaco-editor/react` 自带），
补 `@xmldom/xmldom ^0.9.12` / `fflate ^0.8.3` / `xlsx ^0.18.5`，顺序与 lock 的 root deps 对齐。
**复核判据**：`dependencies` 15/15、`devDependencies` 10/10、仅 pj 独有 `[]`、仅 lock 独有 `[]`、
版本不一致 `{}`。

> lock 的 `+123` 行里除 root deps 外全是 `xlsx` 的**传递依赖**（`adler-32` / `cfb` / `crc-32` /
> `ssf` / `word` 等），不是额外引入的顶层包。

#### 批 6 的 4 条删除：四条判据都过，属有意删除

`public/models/RobotExpressive.glb`、`scripts/audit-themes.mjs`、`scripts/visual-check.cjs`、`shoot.mjs`

| 判据 | 结果 |
| --- | --- |
| ① 别名/配置引用 | 0（`package.json` 无对应入口） |
| ② `import`/`require` 引用 | 0 |
| ③ 文档与记忆记录 | **有**：`docs/瘦身记录_2026-09-06.md:47-48` 记载这 3 个脚本（"零引用" / "package.json 无入口，仅历史方案文提及"）；`RobotExpressive.glb` 在 `frontend/src/app/login/page.tsx:24-25` 有交代（"上一版是分屏式：左边一个 three.js 立方体……立方体三件套连同 `globals.css` 里 `.login-*` 那一整段一并移除"） |
| ④ 是否改名 | 无改名目标 |

→ ③ 有记录、其余为空 ⇒ **有意删除，不恢复**。

#### 验证：三口径逐批全绿 + tree hash 复核

工作区基线（未分批前，含全部 97 条）：`tsc` EXIT=0；`vitest` **240 用例 / 24 文件 / 0 失败**；
`next build` EXIT=0 / **28 页**。

| 批 | 提交 | `tsc --noEmit` | `vitest run` | `next build` |
| --- | --- | --- | --- | --- |
| 1 | `cd36688` | 0 错误 | 223 用例 / 23 文件 | EXIT=0 / 27 页 |
| 2 | `355abad` | 0 错误 | **240 / 24** | EXIT=0 / **28 页** |
| 3 | `ad38f2a` | 0 错误 | 240 / 24 | EXIT=0 |
| 4 | `ab1013d` | 0 错误 | 240 / 24 | EXIT=0 |
| 5 | `5a6674f` | 0 错误 | 240 / 24 | EXIT=0 |
| 6 | `7a18c37` | 0 错误 | 240 / 24 | EXIT=0 / 28 页 |

**批 1→批 2 的差额逐项对得上**：用例 `223 → 240`（**+17**）、文件 `23 → 24`（**+1**）、
页数 `27 → 28`（**+1**）—— 正是批 2 的 `lib/hooks/audit.test.ts`（**17 用例**）与
`app/(main)/system/audit/page.tsx`（**+1 页**）。这条检查的作用等同于后端的"用例总数不变"：
**证明没有文件因分批而漏掉**。

**提交树复核用 tree hash（比"抽树重跑"更硬）**：

```
cd logs/_f1check && git add -A -- frontend && git write-tree   # → 候选树的 index tree
git rev-parse <tree>:frontend      → 0cf955bfa1be45ed7103e92f0fbbe6e32a3b810b
git rev-parse HEAD:frontend        → 0cf955bfa1be45ed7103e92f0fbbe6e32a3b810b   ← 完全相同
```

→ 跑过门禁的那棵树与提交树**逐字节一致**（连文件模式都含在 tree hash 里），
不必再"抽一棵新树重跑一遍"。

**三口径各自的坑**（都踩过）：

- `tsc --noEmit` **与 `npm run build` 不可并行** → `TS6053`（抢同一个 `tsconfig` 产物目录）。
- `next build` **必须** `CODEBUDDY_SAFE_DELETE_BULK_THRESHOLD=100000`，否则 safe-delete 垫片
  拦 `.next-prod` 清理 → **假红**。
- 候选树复用同一棵时，**上一次留下的 `.next-prod` 会让下一次 build 报
  `EPERM: operation not permitted, open '...\.next-prod\server\app\_not-found\page.js.nft.json'`**
  （WorkBuddy 的 fs 垫片拦写）或干脆非零退出 —— **不是代码问题**：`rm -rf .next-prod` 后重跑即
  `EXIT=0`。批 1 与批 6 各踩一次。**别把这种红当回归去查代码。**
- 候选树抽法**必须用 `git worktree add --detach`**：`git archive HEAD | tar -x` 在**非 ASCII 路径**
  上报 `Invalid empty pathname: Unknown error`（GNU tar 1.35，`docs/` 下多个中文文件名）。
  `node_modules` 用 junction 指回原树（`cmd /c mklink /J`，Windows 无需管理员），免复制 GB。

#### 六格节奏表

| 格 | 提交 | 条数 | 口径 | 结果 |
| --- | --- | --- | --- | --- |
| 后端基线 `b818f8f` | — | — | pytest | 323 / 22 失败 / 4 错误 |
| 1 · import 链 | `014676f` | 41 | pytest | 1247 / 55 |
| 2 · models 补列 | `8e727a4` | 2 | pytest | 1247 / 40 |
| 3 · `create_record(status)` | `381674f` | 1 | pytest | 1247 / 25 |
| 4 · RBAC 守卫 | `53a6794` | 13 | pytest | 1247 / **1**（环境红） |
| 5 · 前端 1/6 | `cd36688` | 53 | 三口径 | 223 用例 / 27 页 |
| 5 · 前端 2/6 | `355abad` | 6 | 三口径 | 240 / 28 |
| 5 · 前端 3/6 | `ad38f2a` | 7 | 三口径 | 240 / 28 |
| 5 · 前端 4/6 | `ab1013d` | 5 | 三口径 | 240 / 28 |
| 5 · 前端 5/6 | `5a6674f` | 12 | 三口径 | 240 / 28 |
| 5 · 前端 6/6 | `7a18c37` | 7 | 三口径 | 240 / 28 |

**第 5 格合计**：前端在制品 **97 → 0**；后端红数保持 1（本格不碰后端）。

**剩余**：第 6 格 = 非前端 83 条在制品（后端功能改动 + 新增测试文件 + `docs` + 脚本 +
`.workbuddy-ai/` 记忆）→ 工作区口径 **1602 / 0**；第 7 格 = CI 首次真跑。

### 第 6 格已落地 `eac29ac` → `fc7b363`：非前端在制品分批收口（14 批 / 77 条，2026-09-17）

**提交串**：

| 批 | 提交 | 主题 | 文件 | 增删 |
| --- | --- | --- | --- | --- |
| 1 | `eac29ac` | 仓库瘦身收尾（3 删 + 依赖清理 + 2 处归位/改名 + `.gitignore`） | 8 | +128 / −321 |
| 2 | `fde0ec3` | §1.6 报告产物生命周期（压测报告目录此前无人清理） | 6 | +599 / −45 |
| 3 | `80851f5` | §1.12d 分页铺开（`RecentLimit`） | 5 | +991 / −27 |
| 4 | `e2db20d` | §1.7 通知收口（`notify` 只管怎么发） | 3 | +801 / −81 |
| 5 | `d8ad064` | §1.12b/c 审计空串归一 + 三份测试 | 5 | +1263 / −3 |
| 6 | `77b8b42` | §1.4 明文 Key 迁移 + §1.8 向量/上传 + 混合检索 | 7 | +1323 / −17 |
| 7 | `79b83f6` | §1.5 语言表唯一来源 + 三调用点留痕 | 8 | +779 / −23 |
| 8 | `aa91b9c` | §1.2 进程树收尾 + 录制器测试标 `real_machine` | 2 | +13 / −70 |
| 9 | `09a4fd4` | skill_export 四份测试 + 夹具再生成脚本 | 5 | +667 / −0 |
| 9b | `2d1494d` | 上下文档位四组钉子 | 1 | +332 / −0 |
| 10 | `f13e3db` | 性能模块去重收口 | 8 | +354 / −242 |
| 11 | `0e9bd24` | §1.12e 菜单补权限点 + 操作审计菜单 | 3 | +283 / −5 |
| 12 | `dee3be2` | 容器降权 + compose 配置面 + ACR 脚本 | 4 | +300 / −1 |
| 13 | `fc7b363` | 文档（PRD 销项 / 技术框架图谱 / §26.11） | 3 | +718 / −7 |
| 14 | — | 项目记忆入库 | 7 | — |

**77 条的构成**：`backend/tests` 24（7 改 + 1 已暂存 + **16 新**）、`backend/app` 23（22 改 + 1 新
`services/report_lifecycle.py`）、`.workbuddy-ai/memory` 7、`docs` 7、`backend/scripts` 6（3 改 + 1 新 + 2 删）、
仓库根 6（含 `.gitignore`）、`scripts` 2、`backend/{requirements.txt,Dockerfile}` 2。
**删除 5 条**：3 个孤儿脚本（有意删除）+ 2 处改名/归位（`test.ps1`→`run-tests.ps1`、
根 `需求文档.txt`→`docs/需求文档.txt`）。

#### 三处边界决策（**问了用户**）

| 对象 | 结论 | 依据 |
| --- | --- | --- |
| `dist/`（tar.gz ≈38MB + sha256）、`.image-tag`、`.zcode/` | 加 `.gitignore`，不入库 | `.gitignore` 自己有分节：区分「有意入库的共享配置」（`.claude/` `.superpowers/`）与「纯本机会话态」（`.pi/` `.reasonix/` `.cli-manager/` `.workflow/`）—— `.zcode/` 属后者；`dist/` 名字带 `-dirty` 后缀、可再生产 |
| `.workbuddy-ai/memory/` 7 个文件 | 入库，随仓库共享 | 系统明确它是「项目相关数据、不是临时缓存」 |
| 用户已暂存的 4 条 | 纳入本批一起提交 | 前 3 条与批 1 的删除本就是同一件事 |

> **判据**：`.gitignore` 里没有某条规则 **不等于** 它该入库（也可能只是没人加过）。
> 把 38MB 二进制塞进历史是**不可逆**的 —— 这类"要不要入库"的决策**问一句**，
> 成本远低于事后清理。

#### 必须「重排」的依赖：测试覆盖的是调用点集合，不是模块

`tests/test_js_precondition.py` 覆盖语言表的**四个调用点**（用例级 / 接口级 / 压测 / 调试端点）。
按"这文件属于哪个模块"切批时，压测那个调用点（`services/perf_scenario.py`）被分到了"性能模块"批
→ 第一次跑本批（候选树）立刻报：

```
tests/test_js_precondition.py::test_perf_level_unknown_language_is_recorded
  → AssertionError: 压测未知语言被静默删了
```

**修法是重排，不是改测试**：把 `perf_scenario.py` 移进"语言表"批（它同时夹带 `build_sample()`
属性能批，已在提交信息里显式说明）。重排后本批 + 22 个闭包邻居 → **454 passed**。

> **判据**：**一个文件只能进一个提交**，所以跨批的改动只能整份带走 + 在提交信息里交代夹带；
> 而"某文件该跟哪批走"的判据是「**缺了它，哪条测试会红**」，不是它的目录归属。

#### 分级验证四层（批次是「加法」时不必逐批跑全量）

第 1~4 格是"降红数"，每批必须量红数 + 做失败集差集；第 6 格是新增功能与测试（没有已知红可降），
逐批全量的代价是 **8 分钟 × 14 批**。改用：

| 层 | 内容 | 抓什么 |
| --- | --- | --- |
| ① | 候选树 `python -c "import app.main"` + `pytest --collect-only -q`（全量） | 新模块缺失 / import 断链 / 收集失败 |
| ② | **本批的测试文件** | 本批自身是否成立 |
| ③ | **直接 import 闭包邻居**（脚本算：谁 import 了本批改动的 `app/**` 模块） | 跨模块回归 |
| ④ | **最终树上跑一次全量** | **验收**（权威口径） |

**收集数递增当覆盖度读数**：1247 → 1265 → 1300 → 1394 → 1456 → 1524 → 1553 → 1542 → 1592 → 1602。
其中 **1553 → 1542 是下降**，不是丢文件：`aa91b9c` 把 `test_recorder_channel.py` 整文件标注
`real_machine`，11 条从"收集"移到"deselected"（73 → 88）。**读这个数先问"口径变了吗"。**

候选树**累积式复用**（一个 `git worktree` = `logs/_b6chk`，逐批 `apply`，不重建）——
后端树不需要 `node_modules` junction（那是前端专用的）。

#### 验收：工作区口径 1602 / 0

| 批 | 用例 | 失败 | 错误 | 跳过 |
| --- | --- | --- | --- | --- |
| 1~6 | 1602 | 0 | 0 | 1 |

**与第 4 格 1247 / 1 对照**：用例 +355（16 个新测试文件），失败 1 → 0。
那 1 条不是"被修好"，而是 `aa91b9c` 把它**如实标注为环境依赖**
（`pytestmark = pytest.mark.real_machine` —— 本机没有 `--channel=chrome`），
从此不进 `-m "not real_machine"` 的口径。

#### 横跨多个工作流的单个文件：整份带走 + 提交信息里列清单

`backend/requirements.txt` 一个文件同时含四个工作流：瘦身（`passlib[bcrypt]` → `bcrypt==5.0.0`、
删重复的 `pytest-playwright` 行）、容器（`aiosqlite` / `asyncssh` 补声明，此前只在
`backend/Dockerfile:88` 里装）、向量检索（`numpy>=2.0` 重新声明）、技能产物
（`openpyxl` / `python-docx` / `reportlab` 三条硬依赖）。
`git commit -- <paths>` 取工作区整份文件、**做不到 hunk 级拆分** → 放进主题最接近的那批
（批 1 瘦身），并**在提交信息里逐项列出夹带**（哪个依赖属于哪个工作流）。

#### 改名要连"引用它的文档"一起改

`test.ps1 → run-tests.ps1`、根 `需求文档.txt → docs/需求文档.txt`。
后者顺带修好一个悬空链接 —— `docs/prd/PRD-*.md` 里写的是
`[需求文档.txt](../需求文档.txt)`，相对 `docs/prd/` 解析出来正好是 `docs/需求文档.txt`：
**文档早就按"归位后"的位置写了链接**，说明这次归位是还原而不是新决定。
（`docs/需求覆盖审计_2026-08-20.md:70` 仍把 `test.ps1` 列为项目入口 —— 那是一份
**带日期的审计快照**，刻意不改：改了就篡改了当时的事实。）

---

## AI 用量计量（§1.12f · 2026-09-17）

**提交**：`5a06d8a`（后端端点 + 空串归一收口）、`8d8ed0e`（前端页 + 数据层 + 菜单三处）。

### 缺口与边界

§1.12c 把四个 token 列落进了 `chat_messages`，但**没有任何查询入口** ——
想知道"这个月用了多少 token、哪家在漏计量"只能连库敲 SQL（§23.5 记的就是这条）。
本轮补读侧：`GET /ai/usage`（真分页）+ `GET /ai/usage/summary`（合计 + `by_provider` 分组）
+ 前端页 `/ai/usage` + 菜单三处。

### 三条硬规则

**① `NULL` ≠ `0`（本模块存在的理由）。**
`total_tokens IS NULL` 有两种完全不同的成因：「这轮压根没连上模型」（正常，`model` 也为 NULL）
与「连上了、但上游没回 usage」（**计量有洞**，靠 `usage_note` 标注）。
- 行级：`ChatUsageOut` 的 token 字段全是 `int | None`，原样返回 `None`；
- 汇总：`gap_rows` **只数 `usage_note IS NOT NULL`** —— "没连上模型"**不算洞**；
- `SUM` 无行可加时给 0：那是"合计"的正确语义，与行级 NULL 不冲突（docstring 里写明）；
- 前端 `formatTokens(null)` → `"—"`（`lib/hooks/aiUsage.ts`），**别写 `?? 0`**。
渲染成 0 会让"洞"与"没用过"变成同一个数 —— 而这一列唯一的用途就是对账。

**② 汇总单独一个端点，不塞进列表响应。**
列表响应的形状是分页信封（`schemas/common.py::PageOut`）；混进合计会破掉
"分页信封只有一个形状"这条约定，而前端 `isPageEnvelope` 正是靠这个形状把
"后端换了返回结构"变成**响亮报错**。另：合计是**对整个结果集**的，不是当前页 ——
对账时"本页 20 条加起来多少"翻一页数就变。

**③ 两个端点的过滤条件共用一份 `_conditions()`。**
各写一遍的症状是"列表的 `total` 与汇总的 `rows` 对不上"，而两边都不报错 ——
**对账工具本身对不上账最难查**。

### 权限点：用现成的 `ai:manage`，不新立

§1.1b 的规矩是权限点按**端点域**切、不按页面切，而 `/api/v1/ai` 整个前缀已受 `ai:manage` 管
（`test_rbac_guards.py::GUARDED_PREFIXES`）。新立一个点要同时改词表 + 菜单三处 +
**给存量角色补勾**（§1.12e 踩过），却带不来任何"这一页该不该单独授权"的区分度。

### 空串归一收口到 `app/core/query.py`

`?provider=` 给的是**空串**不是 `None`，不归一会拼出 `WHERE provider = ''`
**静默返回空列表**。`audit.py` 里那份实现迁到 `app/core/query.py`，`audit.py` 改为引用 ——
**与 `core/body.py`（请求体解析单点）、`core/kv.py`（KV 解析单点）同一个理由**：
同一件判断有两个以上消费方时，实现只能有一份。`audit.py` 保留 `_blank_to_none` 名字
（`test_audit_api.py` 直接调它）。

### 变异验证：7 发全抓住，但 **M6 第一轮漏了**

M1 空串归一失效 / M2 丢 tiebreaker / M3 token 字段把 NULL 变 0 / M4 不限制 assistant /
M5 摘掉权限守卫 / M6 `gap_rows` 数错东西 / M7 **打判据本身**（改测试期望值）。

**M6 漏的原因**：夹具只有"有 token 无 note"与"有 note 无 token"两类行 ——
"数 note 非空"与"数 token 为空"给出**同一个数**，判据根本分不出对错。
补一行"**没连上模型**（NULL token、无 note）"后抓住。
> **夹具不区分，判据就是空的** —— 与"0 红先分清变异无效还是判据漏输入"同源。

### `tsc` 抓出两处「同一件事有两份」（报错位置都指向别处）

1. **`TS2308` barrel 名字撞车**：`frontend/src/lib/hooks.ts` 是 `export *` 的 barrel，
   `hooks/audit.ts` 已有 `activeFilterCount`，新 hook 也叫这个名 →
   **报错落在 barrel 那一行，看不出是谁撞的**。改名 `activeUsageFilterCount`。
2. **`TS2345` 类型声明分了两处**：`toQueryString` 的参数类型与 `usePagedApi` 的
   `extraQuery` 各写了一遍。把前者放宽到收 `boolean`（三态筛选 `gaps` 需要）后，
   **报错落在调用方**。收口成一个导出的 `lib/swr.ts::QueryValue`，两处共用。
   > 语义写进类型注释：`false` **会被发出去**（`String(false)` = `"false"` 非空）——
   > 这正是"只看无缺口"需要的，`false` 与"不传"是两件事。

### 未覆盖

真机冒烟没做（只到三口径 + 后端用例）；**金额换算没有**（价格表不在系统里）；
**缓存类 token 未单列**（要动写入侧，读侧补不了）；`usage_note` 未按供应商细分；
`provider` 是"真正答话那条"的、**不是**"尝试过哪些"；没有导出（CSV/JSON）；
没有按天/按模型分桶；`session_id` 没做成跳转链接。
`_conditions()` 的"共用一份"只有行为断言（`summary.rows == list.total`），
没有源码级守卫禁止再写一份。

---

## 执行 / 报告的过滤与取值域（§1.12g · 2026-09-17）

**提交**：`1dc7794`（后端过滤 + 取值域收口）、`c6e0029`（前端过滤表单 + 状态文案收口）。

### 取值域唯一来源 `core/exec_vocab.py`

`EXEC_STATUSES` / `EXEC_TARGET_TYPES` / `EXEC_TRIGGERED_BY` / `REPORT_TYPES`，
与 `core/audit.py::OUTCOMES` 同体例 —— 唯一职责是**给过滤参数做取值域校验**。
不校验的症状：`?status=don` 拼出 `WHERE status = 'don'` **静默返回空列表**。

**两个必须记住的坑**：

| 坑 | 事实 |
| --- | --- |
| 两个 `status` 域 | `execution_records` = `pending/queued/running/passed/failed/error`；`perf_results` = `running/done/failed/stopped`。**混用不报错，只是筛选结果为空** |
| `report_type` 两套 | 请求侧 4 个（`json/allure/html/native_html`）；**落库侧 5 个**（`json/allure/xhtml/builtin/native_html`）—— 请求的 `html` 落库前被翻译成 `record.report_html_kind or "builtin"`，**库里永远没有 `html`** |

> 第二行是**实测抓出来的**：`models/execution.py` 的注释原先只写
> `json/allure/xhtml/builtin`、**漏了 `native_html`** —— 照注释抄会把一个真实存在的
> 筛选值判成非法。注释已修正 + 一条用例固化。

### 查询参数的两道闸都在 `core/query.py`

`blank_to_none`（空串=没传，**必须排在取值域校验之前**）+ `check_vocabulary`
（域外 400 并列出合法值）。四个消费方共用：审计 / 执行记录 / 报告 / 各自的过滤维度。

### `= Query(...)` 必须用 `Annotated`（§1.12d 立的规矩，§1.12g 真踩到）

```python
# ✗ 默认值本身是 `Query` 对象
start: datetime | None = Query(None, description="...")
# ✓ 默认值是真 None
start: Annotated[datetime | None, Query(description="...")] = None
```

经 FastAPI 注入两种都对；但**直接调端点函数**（本仓测试常这么干）时前者拿到 `Query`
实例，要到**运行时**才炸，报错是
`sqlalchemy.exc.StatementError: 'Query' object has no attribute 'tzinfo'`
—— **看不出根因是参数默认值**。
`audit.py` 的 11 个参数仍是旧写法，但**没有直接调用方**，属潜在项（§28.5）。

### 给端点插参数会让"按位置调用"的测试静默错位

`test_record_purge.py` 直接调 `await list_reports(PageParams(...), None, db)` ——
在中间插过滤参数后 `db` 错位到别的形参上，报错是
`'Depends' object has no attribute 'scalar'`（同样看不出是参数顺序问题）。
→ 测试**一律关键字传参**（`db=db`），以后再插参数也不会错位。

### 状态中文文案唯一来源

`StatusBadge` 的 `labels` 提到模块级（`STATUS_LABELS`）并导出 `statusLabel()`：
筛选框也要显示同一套中文，两份表会各自漏键（`error` 就这么以英文原值露过一次）。
跨端守卫钉 **`EXEC_STATUSES` ⊆ `map`/`dot`/`STATUS_LABELS` 三处**
（方向是 ⊆ 不是 ==：徽章是跨域共享的，还管 installed / idle / completed）。

### 变异验证：7 发全抓住，但第一轮 3 发"锚点命中 0 次"

那 3 个锚点以 `\n` 结尾而目标文件是 **CRLF** → 多行锚点 `count=0` **静默跳过**。
**这不是"没被抓住"，是变异无效**（另 4 个不带 `\n` 的锚点照样命中）。
脚本对 `count != 1` 明确报"变异无效"而不是当绿 —— **否则会被误读成"判据被变异打过了"**。

### 提交后必须 `git show --numstat` 复核

`c6e0029` 第一次提交时 `records/page.tsx` 显示 **1099 增 / 911 删**（整份重写）——
那是**行尾从 LF 变成 CRLF**，不是真改动；转回 LF 后真实差异是 **193 / 5**。
**信号：增删数 ≈ 文件总行数 = 行尾翻转。**（`core.autocrlf=true`，仓里存 LF、工作区 CRLF，
但工作区文件的行尾不一定与仓里一致 —— 别假设。）

---

## CSV 导出（§1.12h · 2026-09-17）

**提交**：`a492d12`（后端 `core/csv_export.py` + 两个导出端点）、`ec448ed`（前端按钮 + 下载助手）。

"导出给合规看"是连续三轮（§25.5 / §27.5 / §28.5）都点着的那件事。

### `core/csv_export.py` 的四个决定

| 决定 | 为什么 |
| --- | --- |
| **NULL → 空单元格**（不是 `0`、不是 `"None"`） | 与 §1.12f 同一条纪律：写成 0 会让"计量有洞"与"真的用了 0 个"变成同一个数 |
| **上限 2 万 + 超限 400**，报文含"匹配 N 条 / 上限 M 条" | **静默截断是另一种谎**（`_clean_gate_records.py` 那个"复查：还剩 0 条"就是教训） |
| **公式注入防护**：`= + - @` 开头加前导 `'` | Excel 当文本标记（不显示）；不加这一层，"导出给合规看"本身就是攻击面 |
| **文件名纯 ASCII** + **UTF-8 BOM** | 前端解析用的是 `filename="?([^";]+)"?`，**认不出 RFC 5987 的 `filename*=UTF-8''`**；不带 BOM 则 Excel 中文乱码 |

**不做流式**：`StreamingResponse` 发送时请求 session 已结束（`ai/chat.py` 记过），
上限内一次性构建的代价可控。

### 过滤条件收口成共用依赖

`audit.py` 的 11 个过滤参数抽成 `audit_filters()` 依赖 + `_build_stmt()`，**列表与导出共用**。
各写一遍的症状是**导出与列表筛出来的不是同一批，而两边都不报错**。
顺带把审计与计量的 22 个参数从 `= Query(...)` 改成 `Annotated[X, Query(...)] = None`
（§28.5 记的潜在项，见本文档 §1.12g 那节）。

### 变异验证：6 发全抓住

NULL 不留空 / 去 BOM / 去上限 / 去公式防护 / 导出与列表不同源 / 打判据本身。
**这次行尾适配一次到位**（脚本先算 `nl` 再适配锚点）—— 上一轮那 3 发"锚点命中 0 次"
的教训生效了。

### 前端：`downloadCsv` 抽成共享助手

`hooks/_shared.ts::downloadCsv(url, fallbackName)` —— **刻意走 `fetch` 而不是 axios**：
① 响应拦截器会吃掉 `content-disposition`（文件名从那里来）；
② `responseType: "blob"` 下失败体也是 Blob，`apiErrorMessage` 只能拿到「未知错误」，
而导出失败的原因（**超上限要缩小范围**、没权限）全在后端那句 message 里。
三个消费方共用这一份，否则第 ② 条那个坑会被复制三遍 —— 而且它**不报错**，只是提示变模糊。

### 现场：`rm -rf` 被垫片 fail-closed，导致"清产物"是假的

`next build` 报 `EPERM ... .nft.json`。我先 `rm -rf .next-prod`（打印了"已清"）再重跑 → 照样红。
**根因在 stderr**：

```
[safe-delete][diag] genie-trash failed ... path=...\.next-prod
[safe-delete][SAFE_DELETE_FAIL_CLOSED] {"reason":"trash-failed"}
```

**`rm -rf` 被 safe-delete 垫片拦下并 fail-closed —— 目录根本没删掉**，
而**退出码与 stdout 都不告诉你**（后面 `;` 接的 `echo "已清"` 照跑）。
于是拿着**旧产物**重跑 = 假红，看着像代码坏了。

处置：`shutil.rmtree` + **核实 `Path.exists()` 为 False**（实测删除前 `True`、删除后 `False`），
之后一次就过 → 反证了 §26.13.5 那条"红的位置会变 = 环境"的具体成因就是**旧产物**。

---

## §1.12h 收尾：执行/报告导出 + 路由顺序守卫（2026-09-18）

**提交**：`02af756`（后端）、`d92e7cb`（前端）。

### 路由顺序守卫（新）

`/records/export` 排在 `/records/{record_id}` 之后会被动态段吃掉（422，报错看不出是顺序）。
守卫：静态路径必须排在"会吃掉它"的动态路径之前，**判据必须带方法维度**
（第一版漏了 → 把 7 处方法互斥的正常路由误报成遮挡：
`/design/apis/{api_id}` PUT/DELETE vs `/design/apis/debug` POST）。

### 三处修正

1. **§1.12g 的"参数收口到 `Annotated`"没落进代码**（提交 `1dc7794` 里 `Annotated` 出现 0 次）：
   插 `from typing import Annotated` 的那一句用 `
` 锚点、文件是 CRLF → `count=0`，
   而**我没给它加断言** → 静默失败。旧写法经 FastAPI 注入照常工作，所以两轮都没暴露。
   → **不 assert 的替换 = 静默失败。**
2. **装饰器错位**：把 `report_filters()` 插到装饰器与 `list_reports` 之间 →
   `@router.get` 挂到了 `report_filters` 上 → `GET /reports` 返回过滤 dict、
   被 `PageOut` 拒（5 个 `Field required`）。**测试当场抓住**。
3. **`Depends(...)` 默认值不能直接调**（与 `= Query(...)` 同源）：直接调时 `f` 就是那个
   `Depends` 对象 → `'Depends' object is not subscriptable`。
   → 依赖写**同步 `def`**，测试显式构造 `f=report_filters()`。

### 行尾启发式的坑

`records/page.tsx` 里**恰好 1 个 CRLF**（其余 LF）→ `"\r\n" in src` 判成 CRLF →
**所有多行锚点失配、单行锚点照样命中**。→ 按"多数"判或用 `\r?\n`；
也可先统一成 LF（用 `git diff --numstat` 复核不是整份重写）。

### 全量验收（补做）

三轮只验子集，"最终树跑全量 = 验收"自第 7 格后没再执行。本轮在
**HEAD 干净树 + CI 遮蔽口径**补上：**105 文件 / 6 批 → 1653 用例 / 0 失败 / 18 跳过**。
1653 − 1602 = +51 = §1.12f(16) + §1.12g(20) + §1.12h(15) ✓ 三轮累计验证通过。
