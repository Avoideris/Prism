"""用例套件「排序 + 启停」接线与归一化测试。

背景：套件内 order_no / enabled 字段后端早建好，但前端无可视化控件，且
set_suite_cases 永远写 enabled=1，使这两个字段成为死字段。本文件锁住：

1. 归一化逻辑：items 优先（带 enabled），case_ids 兼容（全启用），空则空。
2. enabled=0 表示禁用，build_plan 不应纳入已禁用的套件用例（防 enabled 回潮死字段）。
3. 前端字段约定：pre_language 值（含 JS 别名）由后端认，见 test_api_runner。

纯单元：不起 app、不连库，只测纯函数与 schema 字段定义。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import Integer

from app.api.v1.suites import SuiteItemsIn, _pick_rows, set_suite_cases
from app.core.exceptions import BadRequestError, NotFoundError
from app.models.testdesign import Suite, SuiteItem
from app.services.exec_engine import build_plan


def _payload(**kw) -> SuiteItemsIn:
    return SuiteItemsIn(**kw)


def test_items_priority_over_case_ids():
    """同时提供 items 与 case_ids 时，以 items 为准（带启停）。"""
    p = _payload(
        items=[{"case_id": 1, "enabled": 1}, {"case_id": 2, "enabled": 0}],
        case_ids=[3, 4],
    )
    assert _pick_rows(p) == [(1, 1), (2, 0)]


def test_case_ids_legacy_means_all_enabled():
    """旧版 case_ids：所有项 enabled=1，顺序即 order_no。"""
    p = _payload(case_ids=[7, 8, 9])
    assert _pick_rows(p) == [(7, 1), (8, 1), (9, 1)]


def test_items_disable_flag_honored():
    """enabled 真值传 0 时落库为 0（禁用）。"""
    p = _payload(
        items=[
            {"case_id": 1, "enabled": 1},
            {"case_id": 2, "enabled": 0},
            {"case_id": 3, "enabled": 1},
        ]
    )
    assert _pick_rows(p) == [(1, 1), (2, 0), (3, 1)]


def test_empty_payload_yields_empty():
    """两个都缺省时返回空（路由会清空套件内用例）。"""
    assert _pick_rows(_payload()) == []


def test_explicit_empty_items_wins_over_legacy_case_ids():
    """显式 items=[] 表示清空，不能错误回退到旧 case_ids。"""
    assert _pick_rows(_payload(items=[], case_ids=[7, 8])) == []


def test_enabled_column_is_non_nullable_and_defaults_to_enabled():
    """enabled 必须是非空整数列，且新建套件项默认启用。"""
    col = SuiteItem.__table__.c.enabled
    assert isinstance(col.type, Integer)
    assert col.nullable is False
    assert col.default is not None
    assert col.default.arg == 1


@pytest.mark.asyncio
async def test_build_plan_queries_only_enabled_items_in_order():
    """执行计划查询必须过滤禁用项，并保持套件内顺序。"""

    class EmptyScalarResult:
        def scalars(self):
            return self

        def all(self):
            return []

    class FakeDB:
        def __init__(self):
            self.statements = []

        async def get(self, model, key):
            assert model is Suite
            assert key == 7
            return SimpleNamespace(on_failure="continue", name="smoke", project_id=1)

        async def execute(self, statement):
            self.statements.append(statement)
            return EmptyScalarResult()

    db = FakeDB()
    with pytest.raises(NotFoundError, match="没有可执行的用例"):
        await build_plan(db, suite_id=7)  # type: ignore[arg-type]

    query = db.statements[0]
    sql = str(query)
    params = query.compile().params
    assert "suite_items.enabled" in sql
    assert 1 in params.values()
    assert "suite_items.order_no" in sql


@pytest.mark.asyncio
async def test_set_suite_cases_persists_array_order_and_enabled():
    """保存接口按数组下标写入 order_no，并保留每项启停状态。"""

    class ScalarResult:
        def __init__(self, values):
            self.values = values

        def scalars(self):
            return self

        def all(self):
            return self.values

    class FakeDB:
        def __init__(self):
            self.added: list[SuiteItem] = []

        async def get(self, model, key):
            assert model is Suite
            assert key == 9
            return SimpleNamespace(project_id=1)

        async def execute(self, statement):
            if statement.is_select:
                return ScalarResult(
                    [
                        SimpleNamespace(id=30, project_id=1),
                        SimpleNamespace(id=10, project_id=1),
                        SimpleNamespace(id=20, project_id=1),
                    ]
                )
            return None

        def add(self, item):
            self.added.append(item)

        async def flush(self):
            return None

    db = FakeDB()
    payload = _payload(
        items=[
            {"case_id": 30, "enabled": 1},
            {"case_id": 10, "enabled": 0},
            {"case_id": 20, "enabled": 1},
        ]
    )

    result = await set_suite_cases(9, payload, None, db)  # type: ignore[arg-type]

    assert [(x.case_id, x.order_no, x.enabled) for x in db.added] == [
        (30, 0, 1),
        (10, 1, 0),
        (20, 2, 1),
    ]
    assert result["data"]["case_count"] == 3


@pytest.mark.asyncio
async def test_set_suite_cases_rejects_cross_project_cases():
    class ScalarResult:
        def __init__(self, values):
            self.values = values

        def scalars(self):
            return self

        def all(self):
            return self.values

    class FakeDB:
        async def get(self, model, key):
            return SimpleNamespace(project_id=1)

        async def execute(self, statement):
            assert statement.is_select
            return ScalarResult([SimpleNamespace(id=2, project_id=99)])

    with pytest.raises(BadRequestError, match="同一项目"):
        await set_suite_cases(
            9,
            _payload(items=[{"case_id": 2, "enabled": 1}]),
            None,
            FakeDB(),  # type: ignore[arg-type]
        )
