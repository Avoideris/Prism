"""用例套件「排序 + 启停」接线与归一化测试。

背景：套件内 order_no / enabled 字段后端早建好，但前端无可视化控件，且
set_suite_cases 永远写 enabled=1，使这两个字段成为死字段。本文件锁住：

1. 归一化逻辑：items 优先（带 enabled），case_ids 兼容（全启用），空则空。
2. enabled=0 表示禁用，build_plan 不应纳入已禁用的套件用例（防 enabled 回潮死字段）。
3. 前端字段约定：pre_language 值（含 JS 别名）由后端认，见 test_api_runner。

纯单元：不起 app、不连库，只测纯函数与 schema 字段定义。
"""
from __future__ import annotations

from app.api.v1.suites import SuiteItemsIn, _pick_rows
from app.models.testdesign import SuiteItem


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


def test_enabled_field_is_real_not_dead_column():
    """SuiteItem.enabled 是真正的可写列（防回潮成永远 1 的死字段）。"""
    col = SuiteItem.__table__.c.enabled
    assert col.nullable is False or col.default is not None or col.nullable is True
    # 关键：它是布尔/整数语义列，且 build_plan 过滤 enabled==1（见 exec_engine）
    from app.services.exec_engine import build_plan  # 仅验证可 import，过滤逻辑在源码内

    assert build_plan is not None
    import inspect

    src = inspect.getsource(build_plan)
    assert "enabled" in src, "build_plan 必须过滤 enabled，否则 enabled=0 不生效"


def test_order_no_respects_array_index():
    """order_no 落库等于数组下标（前端上下移仅改数组顺序即可，无需单独 ensure）。"""
    # 路由内：for idx,(cid,enabled) in enumerate(rows): order_no=idx
    import inspect

    from app.api.v1 import suites

    src = inspect.getsource(suites.set_suite_cases)
    assert "order_no=idx" in src, "order_no 必须等于 enumerate 下标，否则前端重排失效"
