"""种子数据脚本：创建默认管理员 + 示例项目/接口/用例。

用法（在 backend 目录下）：
    ..\\venv\\Scripts\\python.exe -m app.seed

启动期也会幂等自举默认菜单 + 默认 admin（见 app.main lifespan → _bootstrap_defaults）；
本脚本额外补示例项目/接口/用例演示数据。
"""
import asyncio
import json
import os
import secrets
from pathlib import Path

from sqlalchemy import select

from app.core.security import hash_password
from app.database import async_session_maker, engine, Base
from app.models.project import Environment, Project
from app.models.system import Menu, Role, User
from app.models.testdesign import Api, Element, ElementPage, TestCase
import app.models  # noqa: F401  注册全部模型

# ==================== 默认菜单（镜像 frontend/src/config/navigation.ts） ====================
# (icon, title, [(子 title, path, page_key, required_permission), ...])
DEFAULT_MENUS: list[tuple[str | None, str, list[tuple[str, str, str, str | None]]]] = [
    (None, "数据总览", [("数据总览", "/dashboard", "dashboard", None)]),
    ("FolderKanban", "项目配置", [
        ("项目管理", "/project/list", "project.list", "project:read"),
        ("环境管理", "/project/environments", "project.environments", "env:manage"),
        ("数据管理", "/project/data", "project.data", None),
        ("数据库连接", "/project/databases", "project.databases", "db:manage"),
        ("SQL 分析", "/project/sql-analysis", "project.sql-analysis", "db:manage"),
    ]),
    ("FlaskConical", "测试设计", [
        ("接口管理", "/design/apis", "design.apis", "api:manage"),
        ("元素管理", "/design/elements", "design.elements", None),
        ("用例管理", "/design/cases", "design.cases", "case:manage"),
        ("用例套件", "/design/suites", "design.suites", "suite:manage"),
        ("AI 测试工坊", "/design/ai-testing", "design.ai-testing", "case:manage"),
    ]),
    ("Bot", "AI 生态", [
        ("AI 对话", "/ai/chat", "ai.chat", "ai:chat"),
        ("Skills 市场", "/ai/skills-market", "ai.skills-market", "skill:manage"),
        ("Skills 产物库", "/ai/skills-artifacts", "ai.skills-artifacts", "skill:manage"),
        ("知识库管理", "/ai/knowledge", "ai.knowledge", "kb:manage"),
        # 用量计量不再单独占菜单：入口挪进 Skills 市场的「大模型配置」页签（用量统计弹窗）。
        # 后端 /ai/usage* 路由仍在、页面 /ai/usage 仍可直接访问，只是不再 seed 侧边栏菜单项。
    ]),
    ("PlayCircle", "测试执行", [
        ("执行记录", "/execution/records", "execution.records", "exec:view"),
        ("性能测试", "/execution/performance", "execution.performance", "perf:run"),
        # 压测机群：后端 /perf/agents（注册/心跳/领任务/掉线清扫）此前只有接口没有入口，
        # 施压机的在线与在跑状态只能靠 docker logs 看 —— 有能力、没页面，等于功能不存在。
        # 权限点沿用 perf:run（与该接口的 require_permission 一致，不新造权限点）。
        ("压测机群", "/execution/performance/agents", "execution.performance.agents", "perf:run"),
        ("报告管理", "/execution/reports", "execution.reports", None),
        ("CI 触发", "/execution/ci", "execution.ci", None),
        ("定时任务", "/execution/schedules", "execution.schedules", None),
        ("通知配置", "/execution/notifications", "execution.notifications", "notify:manage"),
    ]),
    ("Settings", "系统管理", [
        ("用户管理", "/system/users", "system.users", "user:manage"),
        ("部门管理", "/system/departments", "system.departments", "user:manage"),
        ("角色管理", "/system/roles", "system.roles", "role:manage"),
        ("菜单管理", "/system/menus", "system.menus", "menu:read"),
        # §1.12e：操作审计的**读入口**。§1.12b 把后端做完了
        # （`GET /api/v1/audit-logs` + `audit:view` 权限点 + 取值域校验），
        # 但当时**没有菜单也没有页面** —— 后端能查、UI 够不到，等于这个功能不存在：
        # 管理员在角色页勾得到 `audit:view`，勾完却没有任何地方能点进去。
        # 审计页此前只有"连库敲 SQL"一条路，而本仓最忌讳的就是"数据在、没有入口"。
        ("操作审计", "/system/audit", "system.audit", "audit:view"),
    ]),
]


async def _seed_menus(db) -> None:
    """幂等自举默认菜单，并对已存在行的 parent_id/sort_order 做自愈校验。

    仅「表非空即 return」会在脏数据（如编码乱码、叶子被拍平到顶层）时永远跳过、
    无法自愈。改为按 path 匹配：缺则补、parent_id 错则修回、sort_order 错则拉齐。
    按路径匹配而非标题，避开历史标题编码损坏无法比对的坑。
    """
    # 展平为 {leaf path -> (group_title, group_icon, leaf sort, perm)}，便于按 path 对齐
    leaf_index: dict[str, tuple[str, str | None, int, str | None]] = {}
    for group_idx, (group_icon, group_title, leaves) in enumerate(DEFAULT_MENUS):
        is_top_level_dashboard = group_title == "数据总览"
        if is_top_level_dashboard:
            # 数据总览自身即顶层叶子，path=leaves[0][1]
            leaf_index[leaves[0][1]] = ("数据总览", "LayoutDashboard", 0, None)
            continue
        for leaf_idx, (title, path, page_key, perm) in enumerate(leaves):
            leaf_index[path] = (group_title, group_icon, leaf_idx * 10, perm)

    # 已有行按 path 索引（path 唯一标识一个默认叶子菜单）
    existing: dict[str, Menu] = {}
    rows = (await db.execute(select(Menu))).scalars().all()
    for m in rows:
        if m.path:
            existing[m.path] = m

    # 先确保各 group（顶层）存在，拿到 group Menu（按 group_title 唯一定位）
    groups_by_title: dict[str, Menu] = {}
    for m in rows:
        if m.parent_id is None:
            groups_by_title[m.title] = m

    touched = False
    for group_idx, (group_icon, group_title, leaves) in enumerate(DEFAULT_MENUS):
        is_top_level_dashboard = group_title == "数据总览"
        # 顶层组（数据总览顶层即叶子，其它组 parent_id=None）
        if group_title not in groups_by_title:
            group = Menu(
                parent_id=None,
                title="数据总览" if is_top_level_dashboard else group_title,
                path=leaves[0][1] if is_top_level_dashboard else None,
                page_key=leaves[0][2] if is_top_level_dashboard else None,
                icon="LayoutDashboard" if is_top_level_dashboard else group_icon,
                sort_order=group_idx * 10,
                required_permission=None,
                is_visible=True,
            )
            db.add(group)
            await db.flush()
            groups_by_title[group_title] = group
            touched = True
        else:
            group = groups_by_title[group_title]
            # 自愈：顶层组 sort_order 拉齐
            if group.sort_order != group_idx * 10 or (group.title != ("数据总览" if is_top_level_dashboard else group_title)):
                group.sort_order = group_idx * 10
                touched = True
        if is_top_level_dashboard:
            continue
        for leaf_idx, (title, path, page_key, perm) in enumerate(leaves):
            expected_sort = leaf_idx * 10
            if path in existing:
                m = existing[path]
                # 自愈：parent_id / sort_order 错则修回（这是上一轮脏数据把叶子拍平到顶层的根因兜底）
                if m.parent_id != group.id or m.sort_order != expected_sort:
                    m.parent_id = group.id
                    m.sort_order = expected_sort
                    touched = True
                # required_permission 只补「库里还是 None」的那种（§1.1b 存量部署的现场就是 None）：
                # 若只在新插入时写它，改 DEFAULT_MENUS 对存量库完全无效——菜单仍对所有人可见，
                # 而端点已经要权限了，页面点进去全是 403，且库里看不出任何异常。
                # 刻意**不**无条件覆盖：管理员在「菜单管理」里显式配成别的权限点时不动它，
                # 否则那个字段对默认叶子等于失效、每次重启被打回。
                if m.required_permission is None and perm is not None:
                    m.required_permission = perm
                    touched = True
            else:
                db.add(
                    Menu(
                        parent_id=group.id,
                        title=title,
                        path=path,
                        page_key=page_key,
                        icon=None,
                        sort_order=expected_sort,
                        required_permission=perm,
                        is_visible=True,
                    )
                )
                touched = True
        await db.flush()
    if touched:
        print(f"[ok] self-healed default menus ({len(DEFAULT_MENUS)} top groups, by path upsert)")
    else:
        print(f"[ok] default menus intact ({len(DEFAULT_MENUS)} top groups)")


async def seed() -> None:
    # 确保表存在
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with async_session_maker() as db:
        await _bootstrap_defaults(db)
        await _seed_demo_data(db)
        await db.commit()
    print("种子数据完成。")


async def _bootstrap_defaults(db) -> None:
    """启动期幂等自举：默认菜单 + 默认 admin。不含示例数据。

    供 lifespan 调用，保证全新部署开箱即可登录 + 动态菜单生效。
    admin 初始密码取 ADMIN_INIT_PASSWORD 环境变量；未配置则随机生成一次，
    打到启动日志并写入 .secrets/admin_init_password（见 _seed_admin）。
    这里**不留固定默认值**：曾经的 admin123 兜底等于任何知道本项目的人一把超管钥匙。
    """
    await _seed_admin(db)
    await _seed_menus(db)
    await _seed_roles(db)


def _admin_password_path() -> Path:
    """随机初始密码的落盘位置：与 docker-entrypoint.sh 写 SECRET_KEY 的目录一致。

    容器里 SECRET_KEY_FILE 默认 /app/backend/.secrets/secret_key，且该目录被 compose
    bind mount 到宿主 backend/.secrets/ —— 密码跟着密钥放，运维只需要盯一个目录，
    也不会因为容器重建而丢。本机直接跑时退回 <backend>/.secrets/。
    """
    key_file = os.getenv("SECRET_KEY_FILE", "").strip()
    base = (
        Path(key_file).parent
        if key_file
        else Path(__file__).resolve().parent.parent / ".secrets"
    )
    return base / "admin_init_password"


def _announce_generated_password(pwd: str) -> None:
    """把随机初始密码同时送到日志与密码文件；写不进只警告，不阻断建号。

    两个出口都要有：只写文件的话，容器里 `docker compose up -d` 的人看不到；
    只打日志的话，日志一轮转就永久丢失，而这时库里已经有一个谁也登不进的 admin。
    """
    path = _admin_password_path()
    written = False
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # 0o600：这个文件等价于一把超管钥匙，别让同机其他用户读到。
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(pwd + "\n")
        written = True
    except OSError as e:  # noqa: BLE001 —— 落盘失败不该让全新部署起不来
        print(f"[warn] 初始密码写不进 {path}：{e}")

    print("=" * 70)
    print("[ok] 已创建默认超管 admin。未配置 ADMIN_INIT_PASSWORD，初始密码随机生成：")
    print(f"         {pwd}")
    if written:
        print(f"     已写入 {path}（权限 600）。登录后请立即改密，然后删掉该文件。")
    else:
        print("     未能写入文件，上面这一行是唯一副本，现在就抄走。")
    print("=" * 70)


async def _seed_admin(db) -> None:
    """幂等创建默认 admin（未存在时）。"""
    admin = await db.scalar(select(User).where(User.username == "admin"))
    if admin:
        return
    init_pwd = os.getenv("ADMIN_INIT_PASSWORD", "").strip()
    generated = not init_pwd
    if generated:
        # 不再用固定默认值兜底：admin123 是个公开值，等于把超管账号挂在网上。
        # 随机值仍保证"零配置也能开箱登录"，代价只是取一次密码。
        init_pwd = secrets.token_urlsafe(12)
    if len(init_pwd.encode("utf-8")) > 72:
        raise ValueError("ADMIN_INIT_PASSWORD must be at most 72 UTF-8 bytes")
    db.add(
        User(
            username="admin",
            email="admin@atp.local",
            hashed_password=hash_password(init_pwd),
            nickname="系统管理员",
            is_active=True,
            is_superuser=True,
        )
    )
    await db.flush()
    if generated:
        _announce_generated_password(init_pwd)
    else:
        print("[ok] created default admin (username=admin, password from ADMIN_INIT_PASSWORD)")


# ==================== 内置角色（0044，权限矩阵 + 数据域） ====================
# (code, name, description, permissions[], data_scope)
# 权限串逐格对齐 Prism权限体系技术方案.md L424-455；diff 前请先回去看那张表。
BUILTIN_ROLES: list[tuple[str, str, str, list[str], str]] = [
    (
        "superadmin",
        "超级管理员",
        "平台超管：拥有全部权限点（真正判定走 is_superuser 旁路），数据域=全量。",
        [
            "project:read", "project:write", "env:manage", "db:manage",
            "api:manage", "case:manage", "suite:manage",
            "exec:run", "exec:view", "perf:run",
            "ai:chat", "ai:usage", "llm:manage", "mcp:manage", "mcp:use", "skill:manage", "kb:manage",
            "notify:manage", "user:manage", "role:manage",
            "menu:read", "menu:manage", "audit:view",
        ],
        "all",
    ),
    (
        "dept_admin",
        "部门管理员",
        "部门内管理员：业务全点 + 用户管理（限本部门）。数据域=本部门。",
        [
            "project:read", "project:write", "env:manage", "db:manage",
            "api:manage", "case:manage", "suite:manage",
            "exec:run", "exec:view", "perf:run",
            "ai:chat", "ai:usage", "mcp:use", "skill:manage", "kb:manage", "notify:manage",
            "user:manage", "menu:read", "audit:view",
        ],
        "dept",
    ),
    (
        "tester",
        "测试工程师",
        "日常测试：项目/接口/用例/套件/执行 + AI 对话。数据域=本部门。",
        [
            "project:read", "project:write", "env:manage",
            "api:manage", "case:manage", "suite:manage",
            "exec:run", "exec:view", "ai:chat", "mcp:use", "menu:read",
        ],
        "dept",
    ),
    (
        "perf_tester",
        "性能测试工程师",
        "测试工程师 + 性能测试。数据域=本部门。",
        [
            "project:read", "project:write", "env:manage",
            "api:manage", "case:manage", "suite:manage",
            "exec:run", "exec:view", "perf:run", "ai:chat", "mcp:use", "menu:read",
        ],
        "dept",
    ),
    (
        "viewer",
        "只读访客",
        "只读：仅查看项目与执行记录。数据域=仅本人。",
        ["project:read", "exec:view", "menu:read"],
        "self",
    ),
    (
        "ai_owner",
        "大模型管理员",
        "大模型配置与用量治理。数据域=全量（配置是平台级资产，不按部门切）。",
        ["project:read", "ai:usage", "llm:manage", "mcp:manage", "menu:read"],
        "all",
    ),
]


async def _seed_roles(db) -> None:
    """幂等自举 6 个内置角色：缺则补，**绝不修改/删除已存在行**。

    两条纪律：

    1. **存在性判据取 `code 或 name`**：`roles.code` 与 `roles.name` **都是 UNIQUE**。
       只判 code 会在"运营先手工建了同名角色"时撞 name 唯一键 —— 实测线上就有一个
       运营建的 `code=test / name=测试工程师`，与内置 `tester` 同名，INSERT 抛
       IntegrityError，被外层 try/except 吞成 non-fatal，**6 个角色一个都没建成**。
    2. **逐角色 savepoint（begin_nested）**：单个冲突只回滚它自己；否则一条冲突会把
       整批（含已 add 的其它角色）一起炸掉，症状正是上面那个"全没建成"。

    冲突只**告警不改数据**：已存在的行可能是运营资产，本函数无权覆盖它的权限串
    （管理员在角色页调过的点，重启被打回等于"改了没用"）。
    """
    rows = (await db.execute(select(Role.id, Role.code, Role.name))).all()
    by_code = {r.code: r for r in rows}
    by_name = {r.name: r for r in rows}

    created: list[str] = []
    skipped: list[str] = []
    for code, name, desc, perms, data_scope in BUILTIN_ROLES:
        hit_code = by_code.get(code)
        hit_name = by_name.get(name)
        if hit_code is not None or hit_name is not None:
            sk = hit_code or hit_name
            reason = "code 已存在" if hit_code is not None else "name 已被占用"
            print(f"[warn] 内置角色 {code} 跳过（{reason}：已有 id={sk.id} code={sk.code!r} name={sk.name!r}）。"
                  f" 如需启用内置定义，请先在「角色管理」里处理该行。")
            skipped.append(code)
            continue
        # savepoint：这条 INSERT 若仍撞唯一键，只回滚它，不影响已建成的其它角色
        try:
            async with db.begin_nested():
                db.add(
                    Role(
                        name=name,
                        code=code,
                        description=desc,
                        permissions=",".join(perms),
                        data_scope=data_scope,
                        # 内置角色不用 custom 数据域，白名单留空
                        dept_ids=None,
                    )
                )
                await db.flush()
            created.append(code)
        except Exception as exc:  # noqa: BLE001 —— 自举不能因为一行冲突而整体失败
            print(f"[warn] 内置角色 {code} 创建失败已跳过：{exc}")
            skipped.append(code)

    made = ", ".join(created) or "无"
    print(f"[ok] 内置角色自举：新建 {len(created)} 个（{made}），跳过 {len(skipped)} 个"
          f"（{', '.join(skipped) or '无'}），共 {len(BUILTIN_ROLES)} 个定义")


async def _seed_demo_data(db) -> None:
    """示例项目/接口/用例（可选演示数据，仅手动 seed 跑，不在启动期调用）。"""
    admin = await db.scalar(select(User).where(User.username == "admin"))
    if not admin:
        return
    existing = await db.scalar(select(Project).where(Project.name == "电商平台"))
    if existing:
        return
    projects = [
        Project(name="电商平台", description="主站 API 自动化测试", owner_id=admin.id),
        Project(name="支付系统", description="支付网关集成测试", owner_id=admin.id),
        Project(name="用户中心", description="用户相关接口测试", owner_id=admin.id),
    ]
    db.add_all(projects)
    await db.flush()

    p1 = projects[0]
    db.add_all([
        Environment(project_id=p1.id, name="测试环境", base_url="http://test-api.example.com"),
        Environment(project_id=p1.id, name="预发环境", base_url="http://staging-api.example.com"),
    ])
    db.add_all([
        Api(project_id=p1.id, name="用户登录", method="POST", path="/api/auth/login"),
        Api(project_id=p1.id, name="商品列表", method="GET", path="/api/products"),
        Api(project_id=p1.id, name="创建订单", method="POST", path="/api/orders"),
    ])
    db.add_all([
        TestCase(project_id=p1.id, name="登录成功用例", case_type="api", method="POST", url="/api/auth/login"),
        TestCase(project_id=p1.id, name="商品查询用例", case_type="api", method="GET", url="/api/products"),
    ])
    # Playwright UI 示例：百度搜索成功后截图。元素只维护定位器，用例步骤引用元素 ID。
    baidu_page = ElementPage(project_id=p1.id, name="百度首页")
    db.add(baidu_page)
    await db.flush()
    search_input = Element(page_id=baidu_page.id, name="搜索输入框", locator_type="id", locator_value="index-kw", description="百度移动首页搜索输入框")
    search_button = Element(page_id=baidu_page.id, name="百度一下按钮", locator_type="id", locator_value="index-bn", description="百度移动首页搜索提交按钮")
    db.add_all([search_input, search_button])
    await db.flush()
    ui_steps = [
        {"title": "打开百度", "action": "goto", "element_id": None, "value": "https://m.baidu.com"},
        {"title": "输入搜索关键词", "action": "fill", "element_id": search_input.id, "page_id": baidu_page.id, "value": "Prism 自动化测试"},
        {"title": "点击百度一下", "action": "click", "element_id": search_button.id, "page_id": baidu_page.id, "value": "", "assertions": [{"type": "title_contains", "expected": "Prism"}]},
        {"title": "搜索成功后截图", "action": "screenshot", "element_id": None, "value": ""},
    ]
    db.add(TestCase(project_id=p1.id, name="百度搜索并截图", case_type="ui", url="", ui_steps=json.dumps(ui_steps, ensure_ascii=False)))
    print("✓ 创建 3 个示例项目及接口/用例")




if __name__ == "__main__":
    asyncio.run(seed())
