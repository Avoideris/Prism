"""Case folders group cases without changing suite membership or execution order."""

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.api.v1.testdesign.cases import create_case, list_cases, update_case
from app.core.exceptions import BadRequestError, ConflictError
from app.database import Base
from app.models.project import Project
from app.models.testdesign import CaseFolder, TestCase
from app.schemas.testdesign import CaseCreate, CaseUpdate
from app.api.v1.testdesign.case_folders import (
    FolderCreate, FolderUpdate, create_folder, delete_folder, update_folder,
)


@pytest.fixture
async def db(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'folders.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as session:
        yield session
    await engine.dispose()


@pytest.mark.asyncio
async def test_login_goes_under_home_and_parent_includes_descendants(db):
    project = Project(name="shop")
    db.add(project)
    await db.flush()
    case = await create_case(
        CaseCreate(project_id=project.id, name="管理员登录后访问首页", case_type="ui"), db=db,
    )
    folders = (await db.execute(select(CaseFolder).where(CaseFolder.project_id == project.id))).scalars().all()
    home = next(f for f in folders if f.name == "首页")
    login = next(f for f in folders if f.name == "登录认证")
    assert login.parent_id == home.id
    assert case.folder_id == login.id
    assert [c.id for c in await list_cases(project_id=project.id, folder_id=home.id, db=db)] == [case.id]
    assert [c.id for c in await list_cases(project_id=project.id, folder_id=login.id, db=db)] == [case.id]


@pytest.mark.asyncio
async def test_unknown_case_stays_ungrouped_and_can_be_moved(db):
    project = Project(name="shop")
    db.add(project)
    await db.flush()
    case = await create_case(CaseCreate(project_id=project.id, name="smoke-1"), db=db)
    assert case.folder_id is None
    order = await create_folder(FolderCreate(project_id=project.id, name="订单"), db=db)
    await update_case(case.id, CaseUpdate(folder_id=order["data"]["id"]), db=db)
    assert [c.id for c in await list_cases(project_id=project.id, folder_id=0, db=db)] == []
    assert [c.id for c in await list_cases(project_id=project.id, folder_id=order["data"]["id"], db=db)] == [case.id]
    with pytest.raises(ConflictError):
        await delete_folder(order["data"]["id"], db=db)


@pytest.mark.asyncio
async def test_cross_project_and_cycles_are_rejected(db):
    a, b = Project(name="a"), Project(name="b")
    db.add_all([a, b])
    await db.flush()
    root = await create_folder(FolderCreate(project_id=a.id, name="订单"), db=db)
    child = await create_folder(FolderCreate(project_id=a.id, name="退款", parent_id=root["data"]["id"]), db=db)
    case = await create_case(CaseCreate(project_id=b.id, name="other"), db=db)
    with pytest.raises(BadRequestError):
        await update_case(case.id, CaseUpdate(folder_id=root["data"]["id"]), db=db)
    with pytest.raises(BadRequestError):
        await create_folder(FolderCreate(project_id=b.id, name="invalid", parent_id=root["data"]["id"]), db=db)
    with pytest.raises(BadRequestError):
        await update_folder(root["data"]["id"], FolderUpdate(parent_id=child["data"]["id"]), db=db)


@pytest.mark.asyncio
async def test_folder_cannot_be_created_for_missing_project(db):
    from app.core.exceptions import NotFoundError

    with pytest.raises(NotFoundError):
        await create_folder(FolderCreate(project_id=404, name="订单"), db=db)


@pytest.mark.asyncio
async def test_ambiguous_name_does_not_guess_folder(db):
    project = Project(name="shop")
    db.add(project)
    await db.flush()
    case = await create_case(CaseCreate(project_id=project.id, name="订单登录"), db=db)
    assert case.folder_id is None
    assert (await db.execute(select(CaseFolder).where(CaseFolder.project_id == project.id))).scalars().all() == []


@pytest.mark.asyncio
async def test_editable_keywords_route_new_cases_and_duplicate_siblings_fail(db):
    project = Project(name="shop")
    db.add(project)
    await db.flush()
    order = await create_folder(FolderCreate(project_id=project.id, name="订单", keywords=["采购"]), db=db)
    folder_id = order["data"]["id"]
    case = await create_case(CaseCreate(project_id=project.id, name="采购申请"), db=db)
    assert case.folder_id == folder_id
    await update_folder(folder_id, FolderUpdate(keywords=["售后"]), db=db)
    unmatched = await create_case(CaseCreate(project_id=project.id, name="采购申请二"), db=db)
    assert unmatched.folder_id is None
    matched = await create_case(CaseCreate(project_id=project.id, name="售后处理"), db=db)
    assert matched.folder_id == folder_id
    with pytest.raises(ConflictError):
        await create_folder(FolderCreate(project_id=project.id, name="订单"), db=db)


@pytest.mark.asyncio
async def test_overlapping_custom_keywords_remain_ungrouped(db):
    project = Project(name="shop")
    db.add(project)
    await db.flush()
    await create_folder(FolderCreate(project_id=project.id, name="账号", keywords=["登录"]), db=db)
    await create_folder(FolderCreate(project_id=project.id, name="安全", keywords=["成功"]), db=db)
    case = await create_case(CaseCreate(project_id=project.id, name="登录成功"), db=db)
    assert case.folder_id is None


def test_upgrade_classifies_existing_cases_without_changing_unknown_cases(tmp_path, monkeypatch):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, text
    from app.config import settings

    path = tmp_path / "existing.db"
    engine = create_engine(f"sqlite+pysqlite:///{path}")
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO projects (id, name) VALUES (34, 'shop')"))
        conn.execute(text("INSERT INTO test_cases (id, project_id, name, case_type, pre_language, post_language) VALUES (16, 34, '管理员登录后回到首页', 'ui', 'python', 'python'), (17, 34, 'manual', 'ui', 'python', 'python')"))
    engine.dispose()
    monkeypatch.setattr(settings, "DATABASE_URL", f"sqlite+aiosqlite:///{path}")
    cfg = Config()
    cfg.set_main_option("script_location", str(__import__("pathlib").Path(__file__).resolve().parents[1] / "alembic"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite+pysqlite:///{path}")
    command.stamp(cfg, "0049_ai_test_roles_sliders")
    command.upgrade(cfg, "head")
    engine = create_engine(f"sqlite+pysqlite:///{path}")
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT id, folder_id FROM test_cases ORDER BY id")).all()
        folder_names = conn.execute(text("SELECT name FROM case_folders ORDER BY id")).scalars().all()
    engine.dispose()
    assert rows[0].folder_id is not None and rows[1].folder_id is None
    assert folder_names == ["首页", "登录认证"]
