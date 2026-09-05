"""「按录制脚本重新生成 UI 步骤」接口的语义单测。

锁定的语义（每一条都对应一个曾经踩到或差点踩到的坑）：
1. 解析器上线前录的用例（script_source 有内容、ui_steps 为空）能被重新生成出步骤 ——
   这是这个接口存在的唯一理由，否则老录制只能重录。
2. 定位器落成 Element 行并在项目内按 (type, value) 去重：同一个按钮点三次只建一个元素。
3. 步骤带 page_id：编辑器的页面下拉靠它回显，漏了打开步骤时下拉是空的。
4. 解析不出任何步骤时**不清空**原有步骤，且回 400 带 warnings。
"""
from __future__ import annotations

import json

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.v1.testdesign import reparse_recorded_steps
from app.database import Base
from app.models.project import Project
from app.models.testdesign import Element, ElementPage, TestCase

RECORDED = '''from playwright.sync_api import Page, expect


def test_example(page: Page) -> None:
    page.goto("https://www.baidu.com/")
    page.get_by_role("textbox", name="搜索").click()
    page.get_by_role("textbox", name="搜索").fill("playwright测试")
    page.get_by_role("button", name="百度一下").click()
    page.locator(".passMod_slide-btn").click()
    page.locator(".passMod_slide-btn").click()
'''


@pytest_asyncio.fixture
async def session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


async def _seed_case(session, script: str, ui_steps=None) -> TestCase:
    session.add(Project(id=1, name="p"))
    case = TestCase(
        project_id=1,
        name="录制 UI 用例",
        case_type="ui",
        url="https://www.baidu.com",
        ui_steps=ui_steps,
        script_source=script,
    )
    session.add(case)
    await session.flush()
    return case


@pytest.mark.asyncio
async def test_reparse_materializes_steps_and_dedupes_elements(session):
    """老录制用例（ui_steps 为空）重新生成出步骤，重复定位器只建一个元素。"""
    case = await _seed_case(session, RECORDED)

    resp = await reparse_recorded_steps(case.id, db=session)

    assert resp["code"] == 200, resp["message"]
    assert resp["data"]["step_count"] == 6
    assert resp["data"]["warnings"] == []

    steps = json.loads(case.ui_steps)
    assert [s["action"] for s in steps] == ["goto", "click", "fill", "click", "click", "click"]
    # 输入内容必须留在步骤里，否则「我输入了什么」在步骤上看不见
    assert steps[2]["value"] == "playwright测试"
    # 同一个 textbox 的 click 与 fill 复用同一个元素；两次点同一个 css 也只有一个元素
    assert steps[1]["element_id"] == steps[2]["element_id"]
    assert steps[4]["element_id"] == steps[5]["element_id"]
    # 元素步骤都带 page_id（编辑器页面下拉靠它回显）
    assert all(s["page_id"] for s in steps if s["element_id"])
    assert steps[0]["element_id"] is None  # goto 是页面级动作

    elements = (await session.execute(select(Element))).scalars().all()
    assert len(elements) == 3
    assert {(e.locator_type, e.locator_value) for e in elements} == {
        ("role", 'textbox[name="搜索"i]'),
        ("role", 'button[name="百度一下"i]'),
        ("css", ".passMod_slide-btn"),
    }
    pages = (await session.execute(select(ElementPage))).scalars().all()
    assert [p.name for p in pages] == ["录制 UI 用例（录制）"]


@pytest.mark.asyncio
async def test_reparse_twice_reuses_elements(session):
    """连点两次不该把元素翻倍 —— 项目内按 (type, value) 复用。"""
    case = await _seed_case(session, RECORDED)

    await reparse_recorded_steps(case.id, db=session)
    first = [e.id for e in (await session.execute(select(Element))).scalars().all()]
    await reparse_recorded_steps(case.id, db=session)
    second = [e.id for e in (await session.execute(select(Element))).scalars().all()]

    assert first == second


@pytest.mark.asyncio
async def test_reparse_keeps_existing_steps_when_nothing_parsed(session):
    """脚本里没有可执行动作时保留原有步骤，并把 warnings 带回去。"""
    kept = json.dumps([{"title": "手写步骤", "action": "screenshot", "element_id": None, "value": ""}])
    case = await _seed_case(
        session,
        "def test_example(page):\n    page.mouse.move(10, 20)\n",
        ui_steps=kept,
    )

    resp = await reparse_recorded_steps(case.id, db=session)

    assert resp["code"] == 400
    assert resp["data"]["step_count"] == 0
    assert resp["data"]["warnings"], "翻不了的行必须报出来，不能静默"
    assert case.ui_steps == kept  # 手写步骤没被冲掉


@pytest.mark.asyncio
async def test_reparse_rejects_case_without_script(session):
    """没有录制脚本就没什么可解析的，明确回 400 而不是清空步骤。"""
    case = await _seed_case(session, "", ui_steps="[]")

    resp = await reparse_recorded_steps(case.id, db=session)

    assert resp["code"] == 400
    assert "没有录制脚本" in resp["message"]
