"""种子数据脚本：创建默认管理员 + 示例项目/接口/用例。

用法（在 backend 目录下）：
    ..\venv\Scripts\python.exe -m app.seed
"""
import asyncio
import os
import secrets

from sqlalchemy import select

from app.core.security import hash_password
from app.database import async_session_maker, engine, Base
from app.models.project import Environment, Project
from app.models.system import Menu, User
from app.models.testdesign import Api, TestCase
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
        ("通知配置", "/execution/notifications", "execution.notifications", None),
    ]),
    ("Settings", "系统管理", [
        ("用户管理", "/system/users", "system.users", "user:manage"),
        ("角色管理", "/system/roles", "system.roles", "role:manage"),
        ("菜单管理", "/system/menus", "system.menus", "menu:read"),
    ]),
]


async def _seed_menus(db) -> None:
    """空表才插入默认菜单（幂等）。"""
    exists = (await db.scalar(select(Menu).limit(1))) is not None
    if exists:
        return
    for group_idx, (group_icon, group_title, leaves) in enumerate(DEFAULT_MENUS):
        is_top_level_dashboard = group_title == "数据总览"
        group = Menu(
            parent_id=None,
            title="数据总览" if is_top_level_dashboard else group_title,
            path=leaves[0][1] if is_top_level_dashboard else None,
            page_key=leaves[0][2] if is_top_level_dashboard else None,
            # 数据总览作为顶层叶子链接，给它自身 LayoutDashboard 图标
            icon="LayoutDashboard" if is_top_level_dashboard else group_icon,
            sort_order=group_idx * 10,
            required_permission=None,
            is_visible=True,
        )
        db.add(group)
        await db.flush()
        if is_top_level_dashboard:
            # 数据总览本身即叶子，不再挂子项
            continue
        for leaf_idx, (title, path, page_key, perm) in enumerate(leaves):
            db.add(
                Menu(
                    parent_id=group.id,
                    title=title,
                    path=path,
                    page_key=page_key,
                    icon=None,
                    sort_order=leaf_idx * 10,
                    required_permission=perm,
                    is_visible=True,
                )
            )
        await db.flush()
    print(f"[ok] created default menus ({len(DEFAULT_MENUS)} top groups)")


async def seed() -> None:
    # 确保表存在
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with async_session_maker() as db:
        # 默认管理员：密码取自 ADMIN_INIT_PASSWORD，未设置则随机生成。
        # 不再硬编码 admin123 —— 硬编码密码配合登录页展示等于零门槛接管。
        admin = await db.scalar(select(User).where(User.username == "admin"))
        if not admin:
            init_pwd = os.getenv("ADMIN_INIT_PASSWORD", "").strip()
            generated = False
            if not init_pwd:
                init_pwd = secrets.token_urlsafe(16)
                generated = True
            admin = User(
                username="admin",
                email="admin@atp.local",
                hashed_password=hash_password(init_pwd),
                nickname="系统管理员",
                is_active=True,
                is_superuser=True,
            )
            db.add(admin)
            await db.flush()
            if generated:
                print("=" * 60)
                print("✓ 已创建管理员 admin，随机初始密码（仅此一次显示）：")
                print(f"    {init_pwd}")
                print("  请立即登录并修改。下次可用 ADMIN_INIT_PASSWORD 环境变量指定。")
                print("=" * 60)
            else:
                print("✓ 创建管理员 admin（密码取自 ADMIN_INIT_PASSWORD）")

        # 示例项目
        existing = await db.scalar(select(Project).where(Project.name == "电商平台"))
        if not existing:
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
            print("✓ 创建 3 个示例项目及接口/用例")

        # 默认菜单
        await _seed_menus(db)

        await db.commit()
    print("种子数据完成。")


if __name__ == "__main__":
    asyncio.run(seed())
