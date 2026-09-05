"""菜单注册的三处一致性。

菜单的正式数据源是库里的 `menus` 表（由 `seed._seed_menus` 灌），
`frontend/src/config/navigation.ts` 只是前端的兜底镜像，`registry.ts` 供菜单管理页的
page_key 下拉。三处都得手工同步、此前**一个测试都没有**——加一个页面只改其中一两处，
症状是「侧边栏有这一项但菜单管理里选不到」或者反过来，全靠肉眼发现。

这里不校验样式与顺序，只校验「三处的集合对得上」：漏一处就红。
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.seed import DEFAULT_MENUS

FRONTEND = Path(__file__).resolve().parents[2] / "frontend" / "src" / "config"


def _seed_leaves() -> dict[str, str]:
    """DEFAULT_MENUS 的叶子：{path: page_key}。"""
    return {leaf[1]: leaf[2] for _, _, leaves in DEFAULT_MENUS for leaf in leaves}


def _read(name: str) -> str:
    path = FRONTEND / name
    if not path.exists():  # 后端可以脱离前端目录单独部署
        pytest.skip(f"{path} 不存在，跳过前后端一致性校验")
    return path.read_text(encoding="utf-8")


def test_every_seeded_menu_exists_in_navigation_mirror():
    nav = _read("navigation.ts")
    missing = [p for p in _seed_leaves() if f'path: "{p}"' not in nav]
    assert not missing, f"navigation.ts 缺少这些菜单：{missing}"


def test_every_seeded_menu_exists_in_page_registry():
    reg = _read("registry.ts")
    missing = [k for k in _seed_leaves().values() if f'key: "{k}"' not in reg]
    assert not missing, f"registry.ts 缺少这些 page_key：{missing}"


def test_navigation_mirror_has_no_extra_menus():
    """反向也要卡：镜像里多出一项，就是侧边栏能点进去但库里没有这条菜单。"""
    nav = _read("navigation.ts")
    seeded = set(_seed_leaves())
    mirrored = set(re.findall(r'path: "(/[^"]+)"', nav))
    assert not (mirrored - seeded), f"navigation.ts 多出这些菜单：{sorted(mirrored - seeded)}"


def test_navigation_sort_order_is_unique_within_each_group():
    """同一组里 sort_order 撞号时排序退化成不确定——插新项时最容易忘记拉齐后面的。"""
    nav = _read("navigation.ts")
    # 按 children 块切分，逐组收集叶子的 sort_order
    for group in re.findall(r"children: \[(.*?)\n    \],", nav, re.S):
        orders = [int(x) for x in re.findall(r"sort_order: (\d+)", group)]
        assert len(orders) == len(set(orders)), f"同组内 sort_order 撞号：{orders}"


def test_schedules_page_is_registered_everywhere():
    """本次新增的定时任务页：三处都在。"""
    assert _seed_leaves().get("/execution/schedules") == "execution.schedules"
    assert 'path: "/execution/schedules"' in _read("navigation.ts")
    assert 'key: "execution.schedules"' in _read("registry.ts")
