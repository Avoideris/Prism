"""种子数据脚本：创建默认管理员 + 示例项目/接口/用例。

用法（在 backend 目录下）：
    ..\\venv\\Scripts\\python.exe -m app.seed

启动期也会幂等自举默认菜单 + 默认 admin（见 app.main lifespan → _bootstrap_defaults）；
本脚本额外补示例项目/接口/用例演示数据。
"""
import asyncio
import json
import os

from sqlalchemy import select

from app.core.security import hash_password
from app.database import async_session_maker, engine, Base
from app.models.project import Environment, Project
from app.models.system import Menu, User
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
    ]),
    ("FlaskConical", "测试设计", [
        ("接口管理", "/design/apis", "design.apis", "api:manage"),
        ("元素管理", "/design/elements", "design.elements", None),
        ("用例管理", "/design/cases", "design.cases", "case:manage"),
        ("用例套件", "/design/suites", "design.suites", "suite:manage"),
    ]),
    ("Bot", "AI 生态", [
        ("AI 对话", "/ai/chat", "ai.chat", None),
        ("Skills 市场", "/ai/skills-market", "ai.skills-market", None),
        ("Skills 产物库", "/ai/skills-artifacts", "ai.skills-artifacts", None),
        ("知识库管理", "/ai/knowledge", "ai.knowledge", None),
    ]),
    ("PlayCircle", "测试执行", [
        ("执行记录", "/execution/records", "execution.records", "exec:view"),
        ("性能测试", "/execution/performance", "execution.performance", "perf:run"),
        ("报告管理", "/execution/reports", "execution.reports", None),
        ("CI 触发", "/execution/ci", "execution.ci", None),
        ("定时任务", "/execution/schedules", "execution.schedules", None),
        ("通知配置", "/execution/notifications", "execution.notifications", None),
    ]),
    ("Settings", "系统管理", [
        ("用户管理", "/system/users", "system.users", "user:manage"),
        ("角色管理", "/system/roles", "system.roles", "role:manage"),
        ("菜单管理", "/system/menus", "system.menus", "menu:read"),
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
    admin 初始密码优先取 ADMIN_INIT_PASSWORD 环境变量，否则用固定默认值 admin123，
    避免随机密码"开箱不能登录"的问题；超管首次登录后可自行改密。
    """
    await _seed_admin(db)
    await _seed_menus(db)


async def _seed_admin(db) -> None:
    """幂等创建默认 admin（未存在时）。"""
    admin = await db.scalar(select(User).where(User.username == "admin"))
    if admin:
        return
    init_pwd = os.getenv("ADMIN_INIT_PASSWORD", "").strip() or "admin123"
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
    print("[ok] created default admin (username=admin, password from ADMIN_INIT_PASSWORD or admin123)")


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
