"""元素管理 API：页面（树节点）+ 元素定位器 CRUD。

用于 UI 自动化：用例步骤引用元素后，页面改版只需改这里的定位器，
所有引用它的用例在下次执行时自动使用新定位器。
"""
from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import require_permission
from app.core.exceptions import NotFoundError
from app.database import get_db
from app.models.system import User
from app.models.testdesign import Element, ElementPage

router = APIRouter(prefix="/elements", tags=["元素管理"])


# ==================== 页面 ====================
class PageIn(BaseModel):
    project_id: int
    name: str


class PageUpdate(BaseModel):
    name: str


@router.get("/pages")
async def list_pages(
    project_id: int | None = None,
    _: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    """页面列表（含元素数）。"""
    stmt = select(ElementPage)
    if project_id is not None:
        stmt = stmt.where(ElementPage.project_id == project_id)
    result = await db.execute(stmt.order_by(ElementPage.id))
    pages = result.scalars().all()

    out = []
    for p in pages:
        rows = await db.execute(select(Element).where(Element.page_id == p.id))
        out.append(
            {
                "id": p.id,
                "project_id": p.project_id,
                "name": p.name,
                "element_count": len(rows.scalars().all()),
            }
        )
    return {"code": 200, "message": "success", "data": out}


@router.post("/pages")
async def create_page(
    data: PageIn,
    _: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    """新建页面。"""
    p = ElementPage(**data.model_dump())
    db.add(p)
    await db.flush()
    await db.refresh(p)
    return {"code": 200, "message": "已创建", "data": {"id": p.id, "name": p.name}}


@router.put("/pages/{page_id}")
async def update_page(
    page_id: int,
    data: PageUpdate,
    _: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    """重命名页面。"""
    p = await db.get(ElementPage, page_id)
    if not p:
        raise NotFoundError("页面不存在")
    p.name = data.name
    await db.flush()
    return {"code": 200, "message": "已更新", "data": {"id": page_id}}


@router.delete("/pages/{page_id}")
async def delete_page(
    page_id: int,
    _: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    """删除页面（级联删除其下元素）。"""
    p = await db.get(ElementPage, page_id)
    if not p:
        raise NotFoundError("页面不存在")
    await db.delete(p)
    return {"code": 200, "message": "已删除", "data": {"id": page_id}}


# ==================== 元素 ====================
class ElementIn(BaseModel):
    page_id: int
    name: str
    locator_type: str = "xpath"  # xpath / css / id / name / text
    locator_value: str
    description: str | None = None


class ElementUpdate(BaseModel):
    name: str | None = None
    locator_type: str | None = None
    locator_value: str | None = None
    description: str | None = None


@router.get("")
async def list_elements(
    page_id: int | None = None,
    _: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    """元素列表（按页面过滤）。"""
    stmt = select(Element)
    if page_id is not None:
        stmt = stmt.where(Element.page_id == page_id)
    result = await db.execute(stmt.order_by(Element.id))
    return {
        "code": 200,
        "message": "success",
        "data": [
            {
                "id": e.id,
                "page_id": e.page_id,
                "name": e.name,
                "locator_type": e.locator_type,
                "locator_value": e.locator_value,
                "description": e.description,
            }
            for e in result.scalars().all()
        ],
    }


@router.post("")
async def create_element(
    data: ElementIn,
    _: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    """新建元素。"""
    page = await db.get(ElementPage, data.page_id)
    if not page:
        raise NotFoundError("页面不存在")
    e = Element(**data.model_dump())
    db.add(e)
    await db.flush()
    await db.refresh(e)
    return {"code": 200, "message": "已创建", "data": {"id": e.id, "name": e.name}}


@router.put("/{element_id}")
async def update_element(
    element_id: int,
    data: ElementUpdate,
    _: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    """更新元素定位器（引用它的用例下次执行自动生效）。"""
    e = await db.get(Element, element_id)
    if not e:
        raise NotFoundError("元素不存在")
    for k, v in data.model_dump(exclude_unset=True).items():
        setattr(e, k, v)
    await db.flush()
    await db.refresh(e)
    return {
        "code": 200,
        "message": "已更新",
        "data": {
            "id": e.id,
            "name": e.name,
            "locator_type": e.locator_type,
            "locator_value": e.locator_value,
        },
    }


@router.delete("/{element_id}")
async def delete_element(
    element_id: int,
    _: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    """删除元素。"""
    e = await db.get(Element, element_id)
    if not e:
        raise NotFoundError("元素不存在")
    await db.delete(e)
    return {"code": 200, "message": "已删除", "data": {"id": element_id}}
