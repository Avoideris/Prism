"""用例套件 API：套件 CRUD + 套件内用例组装。"""
from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import require_permission
from app.core.exceptions import BadRequestError, NotFoundError
from app.database import get_db
from app.models.system import User
from app.models.testdesign import Suite, SuiteItem, TestCase

router = APIRouter(prefix="/suites", tags=["用例套件"])


class SuiteIn(BaseModel):
    project_id: int
    name: str
    description: str | None = None
    on_failure: str = "continue"  # continue / stop


class SuiteUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    on_failure: str | None = None


class SuiteItemIn(BaseModel):
    """套件内单条用例项：case_id + 是否启用（顺序由数组下标决定，order_no=idx）。"""

    case_id: int
    enabled: int = 1


class SuiteItemsIn(BaseModel):
    """整体覆盖套件内用例列表（按数组顺序设置 order_no）。

    items 为新版（带 enabled 启停），case_ids 为旧版（全 enabled=1）兼容。
    提供其一即可；同时提供时以 items 为准。
    """

    items: list[SuiteItemIn] | None = None
    case_ids: list[int] | None = None


def _pick_rows(payload: "SuiteItemsIn") -> list[tuple[int, int]]:
    """把 payload 归一化为 (case_id, enabled) 有序列表。items 优先，回退 case_ids。"""
    if payload.items is not None:
        return [(it.case_id, 1 if it.enabled else 0) for it in payload.items]
    if payload.case_ids is not None:
        return [(cid, 1) for cid in payload.case_ids]
    return []


@router.get("")
async def list_suites(
    project_id: int | None = None,
    _: User = Depends(require_permission("suite:manage")),
    db: AsyncSession = Depends(get_db),
):
    """套件列表（含用例数）。"""
    stmt = select(Suite)
    if project_id is not None:
        stmt = stmt.where(Suite.project_id == project_id)
    result = await db.execute(stmt.order_by(Suite.id.desc()))
    suites = result.scalars().all()

    out = []
    for s in suites:
        rows = await db.execute(select(SuiteItem).where(SuiteItem.suite_id == s.id))
        items = rows.scalars().all()
        out.append(
            {
                "id": s.id,
                "project_id": s.project_id,
                "name": s.name,
                "description": s.description,
                "on_failure": s.on_failure,
                "case_count": len(items),
                "created_at": s.created_at.isoformat() if s.created_at else None,
            }
        )
    return {"code": 200, "message": "success", "data": out}


@router.post("")
async def create_suite(
    data: SuiteIn,
    _: User = Depends(require_permission("suite:manage")),
    db: AsyncSession = Depends(get_db),
):
    """新建套件。"""
    s = Suite(**data.model_dump())
    db.add(s)
    await db.flush()
    await db.refresh(s)
    return {
        "code": 200,
        "message": "已创建",
        "data": {"id": s.id, "name": s.name, "case_count": 0},
    }


@router.put("/{suite_id}")
async def update_suite(
    suite_id: int,
    data: SuiteUpdate,
    _: User = Depends(require_permission("suite:manage")),
    db: AsyncSession = Depends(get_db),
):
    """更新套件。"""
    s = await db.get(Suite, suite_id)
    if not s:
        raise NotFoundError("套件不存在")
    for k, v in data.model_dump(exclude_unset=True).items():
        setattr(s, k, v)
    await db.flush()
    return {"code": 200, "message": "已更新", "data": {"id": suite_id}}


@router.delete("/{suite_id}")
async def delete_suite(
    suite_id: int,
    _: User = Depends(require_permission("suite:manage")),
    db: AsyncSession = Depends(get_db),
):
    """删除套件（级联删除套件项）。"""
    s = await db.get(Suite, suite_id)
    if not s:
        raise NotFoundError("套件不存在")
    await db.delete(s)
    return {"code": 200, "message": "已删除", "data": {"id": suite_id}}


@router.get("/{suite_id}/cases")
async def list_suite_cases(
    suite_id: int,
    _: User = Depends(require_permission("suite:manage")),
    db: AsyncSession = Depends(get_db),
):
    """套件内用例（按 order_no 排序，含用例信息）。"""
    s = await db.get(Suite, suite_id)
    if not s:
        raise NotFoundError("套件不存在")

    rows = await db.execute(
        select(SuiteItem).where(SuiteItem.suite_id == suite_id).order_by(SuiteItem.order_no)
    )
    items = rows.scalars().all()
    if not items:
        return {"code": 200, "message": "success", "data": []}

    case_ids = [i.case_id for i in items]
    cres = await db.execute(select(TestCase).where(TestCase.id.in_(case_ids)))
    case_map = {c.id: c for c in cres.scalars().all()}

    data = []
    for it in items:
        c = case_map.get(it.case_id)
        if not c:
            continue
        data.append(
            {
                "item_id": it.id,
                "case_id": c.id,
                "name": c.name,
                "method": c.method,
                "url": c.url,
                "order_no": it.order_no,
                "enabled": it.enabled,
            }
        )
    return {"code": 200, "message": "success", "data": data}


@router.put("/{suite_id}/cases")
async def set_suite_cases(
    suite_id: int,
    payload: SuiteItemsIn,
    _: User = Depends(require_permission("suite:manage")),
    db: AsyncSession = Depends(get_db),
):
    """整体设置套件内用例（覆盖式，按数组顺序）。"""
    s = await db.get(Suite, suite_id)
    if not s:
        raise NotFoundError("套件不存在")

    # 归一化：优先 items（带启停），回退 case_ids（全部启用，旧版兼容）
    rows = _pick_rows(payload)
    case_ids = {case_id for case_id, _ in rows}
    if case_ids:
        result = await db.execute(select(TestCase).where(TestCase.id.in_(case_ids)))
        cases = list(result.scalars().all())
        missing = sorted(case_ids - {case.id for case in cases})
        if missing:
            raise NotFoundError(f"用例不存在：{missing}")
        if any(case.project_id != s.project_id for case in cases):
            raise BadRequestError("套件只能包含同一项目下的用例")

    # 清空后重建，保证顺序、启停与选择一致
    await db.execute(delete(SuiteItem).where(SuiteItem.suite_id == suite_id))
    for idx, (cid, enabled) in enumerate(rows):
        db.add(SuiteItem(suite_id=suite_id, case_id=cid, order_no=idx, enabled=enabled))
    await db.flush()

    return {
        "code": 200,
        "message": "已保存",
        "data": {"suite_id": suite_id, "case_count": len(rows)},
    }
