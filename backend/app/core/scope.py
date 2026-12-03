"""数据域（Data Scope）判定：角色的 `data_scope` 如何在**列表**上收窄可见项目。

## 与 `project._can_view` 的关系（两层正交，取交集）

| 层 | 管什么 | 判据 |
|---|---|---|
| `projects._can_view` (P0.5) | **单行**可见性 | 超管 / owner / 同部门 / `department_id IS NULL`（公共） |
| 本模块 `project_in_scope` | **列表**收窄 | 角色的 `data_scope` |

两者是 **AND**：`列表可见 = _can_view(p, u) and project_in_scope(p, u)`。
`data_scope` 因此**只可能更窄、绝不放宽** —— P0.5 的 IDOR 收口不会被角色配置绕过。

## 五值判定（规格 L459-470）

| 值 | 判定 | 备注 |
|---|---|---|
| `all` | 全部 | 超管旁路亦归此类 |
| `dept` | `p.department_id == user.department_id` | **不含**公共(NULL)项目，见下 |
| `dept_and_sub` | 本部门及下级 | 本期**无部门树**（departments 无 parent_id）→ 退化为 `dept`（比 `all` 保守） |
| `self` | `p.owner_id == user.id` | 仅本人 |
| `custom` | `p.department_id IN dept_ids` | 白名单为空 → 空集（不是"全部"，保守） |
| 未知 / `None`（存量角色） | 退化为 `self` | 向后兼容：加列不让老角色意外看更多 |

## 🔴 `dept` 下「公共项目（department_id IS NULL）」可见吗？——**不可见**

选择收窄，理由三条：
1. 规格 L463 的判定式逐字是 `department_id == user.department_id`；SQL 语义下 `NULL = x`
   不为真，文档本意即不含 NULL。
2. 公共项目是"未分配"的历史存量（实测线上项目 department_id 全为 NULL）。若每个部门
   的列表都放行它们，则"部门收窄"名存实亡 —— 每部门都看到全部历史项目。
3. 治理取向：判定不清时选保守（收窄）。需要跨部门看公共项目时，用 `data_scope=all`
   （超管）或先把项目显式挂到部门。

**注意**：这只影响**列表**。`_can_view` 仍允许通过直读 `GET /projects/{id}` 看到公共项目
（单行语义未变）；收窄发生在列表维度。

## 多角色合并：取**最宽**

角色是**授予**（grant）语义，用户挂多角色 = 权限并集（与 `require_permission` 一致）。
若取最窄，会出现"多挂一个角色反而看得更少"的反直觉结果。
宽度序：`all` > `dept_and_sub` > `custom` / `dept` > `self`。无角色 → `self`。
"""
from __future__ import annotations

import json
from typing import Any, Iterable, Sequence

# 合法取值（供 schema / 角色接口校验；也是前端下拉的同一份清单）
DATA_SCOPES = ("all", "dept", "dept_and_sub", "self", "custom")

# 无角色 / 未知 / NULL 的兜底：最保守
DEFAULT_SCOPE = "self"

# 宽度序：数字越大越宽。多角色合并取最大。
# custom 与 dept 同宽：两者都是"按部门的某个子集"，合并时无法比较宽度，取任一都需另
# 单独合并其部门白名单（见 _merge: custom 的 dept_ids 会被并集保留）。
_WIDTH = {"self": 0, "dept": 1, "custom": 1, "dept_and_sub": 2, "all": 3}


def parse_scope(value: Any) -> str:
    """把角色上的原始值归一成合法 scope；非法 / 空 → DEFAULT_SCOPE（保守）。"""
    if isinstance(value, str):
        v = value.strip()
        if v in DATA_SCOPES:
            return v
    return DEFAULT_SCOPE


def dept_ids_of(value: Any) -> tuple[int, ...]:
    """解析 `dept_ids`（JSON 数组文本 / 已是 list / 逗号串）。坏数据一律当空（保守）。"""
    if value is None or value == "":
        return ()
    raw: Iterable[Any]
    if isinstance(value, (list, tuple)):
        raw = value
    elif isinstance(value, str):
        s = value.strip()
        if not s:
            return ()
        try:
            parsed = json.loads(s)
        except (ValueError, TypeError):
            # 容忍 "1,3" 这种逗号串（历史手填）
            parsed = [x for x in s.split(",")]
        raw = parsed if isinstance(parsed, (list, tuple)) else [parsed]
    else:
        return ()
    out: list[int] = []
    for item in raw:
        try:
            out.append(int(item))
        except (TypeError, ValueError):
            continue  # 坏元素跳过，不放大权限
    # 去重保序
    seen: set[int] = set()
    uniq: list[int] = []
    for i in out:
        if i not in seen:
            seen.add(i)
            uniq.append(i)
    return tuple(uniq)


def _merge(scopes: Sequence[tuple[str, tuple[int, ...]]]) -> tuple[str, tuple[int, ...]]:
    """合并多角色的 (scope, dept_ids)：scope 取最宽，dept_ids 取并集。

    并集白名单只在结果 scope 为 custom 时才被消费；但无条件并集更简单也更可预测
    （不会因合并顺序不同而丢白名单）。
    """
    if not scopes:
        return DEFAULT_SCOPE, ()
    best = max(scopes, key=lambda s: _WIDTH.get(s[0], 0))[0]
    merged: list[int] = []
    seen: set[int] = set()
    for _, ids in scopes:
        for i in ids:
            if i not in seen:
                seen.add(i)
                merged.append(i)
    return best, tuple(merged)


def scope_from_roles(roles: Sequence[Any] | None) -> tuple[str, tuple[int, ...]]:
    """从用户角色列表求有效 (scope, dept_ids)。roles 为 None/空 → (self, ())。"""
    pairs = [
        (parse_scope(getattr(r, "data_scope", None)), dept_ids_of(getattr(r, "dept_ids", None)))
        for r in (roles or [])
    ]
    return _merge(pairs)


def project_in_scope(
    proj: Any,
    user: Any,
    scope: tuple[str, tuple[int, ...]] | None = None,
) -> bool:
    """列表收窄判据：该项目是否落在该用户的数据域内。

    只读 `proj.owner_id` / `proj.department_id` 与 user 的角色，不查库。
    超管直接 True（旁路，等价 all）。
    调用方应已先过 `_can_view`（本函数是叠加的第二层，不是替代）。

    `scope` 可传入预计算的 `scope_from_roles(user.roles)`，供列表循环复用，避免逐行解析角色串；
    不传则内部现算（单行调用用得上）。
    """
    if getattr(user, "is_superuser", False):
        return True

    if scope is None:
        scope = scope_from_roles(getattr(user, "roles", None))
    scope_name, dept_ids = scope

    if scope_name == "all":
        return True

    proj_dept = getattr(proj, "department_id", None)
    if scope_name == "self":
        return getattr(proj, "owner_id", None) == getattr(user, "id", None)
    if scope_name == "dept_and_sub":
        # 本期无部门树（departments 无 parent_id）→ 退化为本部门（保守，不放大到 all）
        scope_name = "dept"
    if scope_name == "dept":
        user_dept = getattr(user, "department_id", None)
        # 用户无部门 → 空集；公共项目(NULL) **不**放行（见模块 docstring 的 🔴 说明）
        return user_dept is not None and proj_dept == user_dept
    if scope_name == "custom":
        # 白名单为空 → 空集（保守）；同样不含公共项目
        return proj_dept is not None and proj_dept in dept_ids
    # 不可达：parse_scope 已归一。防御性返回保守值。
    return False
