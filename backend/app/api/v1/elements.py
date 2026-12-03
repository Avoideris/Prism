"""元素管理 API：页面（树节点）+ 元素定位器 CRUD。

用于 UI 自动化：用例步骤引用元素后，页面改版只需改这里的定位器，
所有引用它的用例在下次执行时自动使用新定位器。
"""
from fastapi import APIRouter, Depends
import json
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
class ApiExtractor(BaseModel):
    name: str
    jsonpath: str


class ApiMatch(BaseModel):
    url_pattern: str = ""
    method: str = ""  # 空=任意方法


class ElementIn(BaseModel):
    page_id: int
    name: str
    # 元素种类：element=普通 UI 定位器；api=抓取接口（匹配+提取）
    element_kind: str = "element"
    locator_type: str = "xpath"  # xpath / css / id / name / text
    locator_value: str = ""      # api 类型可留空
    description: str | None = None
    api_match: ApiMatch | None = None
    api_extractors: list[ApiExtractor] | None = None


class ElementUpdate(BaseModel):
    name: str | None = None
    element_kind: str | None = None
    locator_type: str | None = None
    locator_value: str | None = None
    description: str | None = None
    api_match: ApiMatch | None = None
    api_extractors: list[ApiExtractor] | None = None

def _parse_json(raw: str | None, fallback):
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return fallback


def _element_out(e: Element) -> dict:
    """统一的元素序列化：接口类型把 api_match/api_extractors 解析成结构返回。"""
    return {
        "id": e.id,
        "page_id": e.page_id,
        "name": e.name,
        "element_kind": getattr(e, "element_kind", "element") or "element",
        "locator_type": e.locator_type,
        "locator_value": e.locator_value,
        "description": e.description,
        "api_match": _parse_json(getattr(e, "api_match", None), None),
        "api_extractors": _parse_json(getattr(e, "api_extractors", None), []),
    }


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
        "data": [_element_out(e) for e in result.scalars().all()],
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
    payload = data.model_dump()
    # api_match / api_extractors 以 JSON 文本落库（模型里是 Text 列）
    payload["api_match"] = json.dumps(payload["api_match"], ensure_ascii=False) if payload.get("api_match") else None
    payload["api_extractors"] = (
        json.dumps(payload["api_extractors"], ensure_ascii=False) if payload.get("api_extractors") else None
    )
    e = Element(**payload)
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
    changes = data.model_dump(exclude_unset=True)
    for k, v in changes.items():
        if k in ("api_match", "api_extractors"):
            setattr(e, k, json.dumps(v, ensure_ascii=False) if v else None)
        else:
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
