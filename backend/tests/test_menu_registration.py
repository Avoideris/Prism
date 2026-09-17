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


# ==================== required_permission 的一致性（§1.1b）====================
def _seed_perms() -> dict[str, str | None]:
    """DEFAULT_MENUS 的叶子：{path: required_permission}。"""
    return {leaf[1]: leaf[3] for _, _, leaves in DEFAULT_MENUS for leaf in leaves}


def _nav_perms() -> dict[str, str | None]:
    """`navigation.ts` 的叶子：{path: required_permission}。

    只在**同一行**上配对（该文件是每行一个叶子的字面量风格），避免把相邻两行的
    path 与 required_permission 交叉配上。
    """
    out: dict[str, str | None] = {}
    for line in _read("navigation.ts").splitlines():
        m = re.search(r'path:\s*"(/[^"]+)"', line)
        if not m:
            continue
        p = re.search(r'required_permission:\s*"([^"]+)"', line)
        out[m.group(1)] = p.group(1) if p else None
    return out


def test_seeded_required_permission_matches_the_navigation_mirror():
    """`required_permission` 在 seed 与前端镜像两处必须一致。

    `navigation.ts` 是后端 `/system/menus/my-menu` 不可达时的兜底菜单。两处不一致时，
    兜底路径下的**可见性与真实权限相反**：后端说"要 kb:manage"，兜底说"谁都能看"，
    用户点进去全是 403——而正式路径下又看不到这个菜单，现象只在后端不可达时出现。

    此前这个字段三处（seed / navigation / permissions.ts）全靠手工同步、一个测试都没有，
    正是本文件开头抱怨的那件事。
    """
    seeded, mirrored = _seed_perms(), _nav_perms()
    missing = [p for p in seeded if p not in mirrored]
    assert not missing, f"navigation.ts 缺少这些菜单：{missing}"
    diff = {p: (seeded[p], mirrored[p]) for p in seeded if seeded[p] != mirrored[p]}
    assert not diff, f"required_permission 不一致（seed, mirror）：{diff}"


def test_every_seeded_permission_exists_in_the_vocabulary(permission_vocabulary):
    """菜单上的权限点必须在 `permissions.ts` 里，否则角色页配不出来。

    词表缺位的后果不是"403 提示"而是**除超管外所有人都看不到这个菜单**：
    角色管理页没有这一项可勾，管理员想给也给不了，且页面上没有任何线索说明原因。
    """
    if not permission_vocabulary:
        pytest.skip("前端 permissions.ts 不可用，跳过词表校验")
    used = {p for p in _seed_perms().values() if p}
    assert used <= permission_vocabulary, (
        f"菜单用了词表外的权限点：{sorted(used - permission_vocabulary)}"
    )


def test_the_ai_ecosystem_group_is_not_public_any_more():
    """§1.1b 反向锁：AI 生态四页 + 通知配置必须有权限点。

    这条钉住"别把它们改回 `None`"——`None` 在菜单语义里是"登录即可见"，
    而它们的端点已经要权限了，改回去就是"菜单看得见、点进去全 403"。
    """
    seeded = _seed_perms()
    expected = {
        "/ai/chat": "ai:manage",
        "/ai/skills-market": "skill:manage",
        "/ai/skills-artifacts": "skill:manage",
        "/ai/knowledge": "kb:manage",
        "/execution/notifications": "notify:manage",
    }
    for path, perm in expected.items():
        assert seeded.get(path) == perm, f"{path} 的权限点应为 {perm}，实际 {seeded.get(path)!r}"


# ==================== 菜单指向的页面 / 图标真的存在（§1.12e）====================
APP_MAIN = Path(__file__).resolve().parents[2] / "frontend" / "src" / "app" / "(main)"


def test_every_seeded_menu_path_has_a_page():
    """菜单的 `path` 必须在 `app/(main)/` 下有真的 `page.tsx`。

    这是「侧边栏点得进去、点进去 404」的守卫。上面那三条一致性只比对**三个配置
    文件之间**的集合，一个测试都没碰过真实的页面文件 —— 菜单里写了个没有页面的
    path 时，三个配置文件可以全绿。

    `page.tsx` 是 Next App Router 里"这个路由存在"的**唯一**判据：目录存在但
    没有 `page.tsx` 就不构成路由，`next build` 也不会报错（它只编译真实路由）。
    """
    if not APP_MAIN.exists():  # 后端可以脱离前端目录单独部署
        pytest.skip(f"{APP_MAIN} 不存在，跳过页面存在性校验")
    missing = [
        p for p in _seed_leaves() if not (APP_MAIN / p.lstrip("/") / "page.tsx").is_file()
    ]
    assert not missing, f"这些菜单没有对应的 page.tsx：{missing}"


def _icon_allowlist() -> set[str]:
    """`frontend/src/config/icons.tsx` 的 `LUCIDE_ICONS` 名字清单。

    解析的是 `{ name: "X", label: "…", Icon: X }` 这个字面量形态，
    不是"文件里出现过这个词"——后者会被注释与 import 名单骗过。
    """
    return set(re.findall(r'\{\s*name:\s*"([^"]+)"', _read("icons.tsx")))


def test_every_menu_icon_is_in_the_frontend_allowlist():
    """菜单用的图标名必须在 `icons.tsx` 的白名单里。

    为什么值得一条守卫：`IconByName` 对**不认识的名字静默回退成齿轮**
    （`BY_NAME[name] ?? Settings`）。图标名写错一个字，侧边栏不会报错、
    不会留痕，只是那一组换成了 `Settings` 的图标 —— 而这正是本仓最忌讳的
    静默降级。名单是**白名单**（限制 bundle 体积、统一视觉），所以这里不能
    "放宽成任意字符串"，只能把不认识的钉出来。

    覆盖两处来源：`DEFAULT_MENUS` 的组图标 + `navigation.ts` 的 `icon` 字段
    （兜底镜像里也有图标，同样会走 `IconByName`）。
    """
    allowed = _icon_allowlist()
    if not allowed:  # 前端目录不可用 / 解析形态变了
        pytest.skip("icons.tsx 不可用或 LUCIDE_ICONS 解析为空，跳过图标白名单校验")
    used = {icon for icon, _, _ in DEFAULT_MENUS if icon}
    used |= set(re.findall(r'icon:\s*"([^"]+)"', _read("navigation.ts")))
    assert used <= allowed, (
        f"菜单用了图标白名单外的名字（会静默回退成齿轮）：{sorted(used - allowed)}"
    )


def test_audit_page_is_registered_everywhere():
    """§1.12e 新增的操作审计页：三处配置都在，且权限点是 `audit:view`。

    这条是那个缺口的**直接回归锁**：§1.12b 把 `GET /api/v1/audit-logs` 与
    `audit:view` 权限点都做好了，但没有菜单也没有页面 —— 管理员在角色页勾得到
    这个权限，勾完却没有任何入口能点进去，审计数据只能连库敲 SQL 才看得到。
    """
    assert _seed_leaves().get("/system/audit") == "system.audit"
    assert _seed_perms().get("/system/audit") == "audit:view"
    assert 'path: "/system/audit"' in _read("navigation.ts")
    assert 'key: "system.audit"' in _read("registry.ts")
