"""项目配置扩展 API：变量(参数化) + 数据库连接。"""
from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import get_current_user_dep
from app.core.crypto import decrypt, encrypt
from app.core.exceptions import NotFoundError
from app.database import get_db
from app.models.project import DBConnection, Variable
from app.models.system import User
from app.schemas.config import (
    DBConnCreate,
    DBConnOut,
    DBConnUpdate,
    VariableCreate,
    VariableOut,
    VariableUpdate,
)
from app.services.dbconn import _DIALECT_DRIVERS, test_connection as _test_db_conn

router = APIRouter(prefix="/config", tags=["项目配置"])


@router.get("/db-dialects")
async def list_db_dialects(_: User = Depends(get_current_user_dep)):
    """返回支持的数据库方言列表（供前端下拉渲染）。

    kingdata 已按基线脚注合并到人大金仓 kingbase，不再作为独立方言暴露。
    """
    # 去掉历史笔误 kingdata（归并到 kingbase）
    seen = set()
    out = []
    for d, (_, _, desc) in _DIALECT_DRIVERS.items():
        if d == "kingdata":
            continue
        if d in seen:
            continue
        seen.add(d)
        out.append({"value": d, "label": desc.split(" 经 ")[0].strip(), "description": desc})
    return {"code": 200, "data": out}


# ==================== 变量 / 参数化 ====================
@router.get("/variables", response_model=list[VariableOut])
async def list_variables(
    project_id: int | None = None,
    scope: str | None = None,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """变量列表，可按项目与类型过滤。"""
    stmt = select(Variable)
    if project_id is not None:
        stmt = stmt.where(Variable.project_id == project_id)
    if scope:
        stmt = stmt.where(Variable.scope == scope)
    result = await db.execute(stmt.order_by(Variable.id.desc()))
    return result.scalars().all()


@router.post("/variables", response_model=VariableOut)
async def create_variable(
    data: VariableCreate,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """新建变量。"""
    obj = Variable(**data.model_dump())
    db.add(obj)
    await db.flush()
    await db.refresh(obj)
    return obj


@router.put("/variables/{var_id}", response_model=VariableOut)
async def update_variable(
    var_id: int,
    data: VariableUpdate,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """更新变量。"""
    obj = await db.get(Variable, var_id)
    if not obj:
        raise NotFoundError("变量不存在")
    for k, v in data.model_dump(exclude_unset=True).items():
        setattr(obj, k, v)
    await db.flush()
    await db.refresh(obj)
    return obj


@router.delete("/variables/{var_id}")
async def delete_variable(
    var_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """删除变量。"""
    obj = await db.get(Variable, var_id)
    if not obj:
        raise NotFoundError("变量不存在")
    await db.delete(obj)
    return {"code": 200, "message": "已删除", "data": {"id": var_id}}


# ==================== 数据库连接 ====================
@router.get("/db-connections", response_model=list[DBConnOut])
async def list_db_connections(
    project_id: int | None = None,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """数据库连接列表。"""
    stmt = select(DBConnection)
    if project_id is not None:
        stmt = stmt.where(DBConnection.project_id == project_id)
    result = await db.execute(stmt.order_by(DBConnection.id.desc()))
    return result.scalars().all()


@router.post("/db-connections", response_model=DBConnOut)
async def create_db_connection(
    data: DBConnCreate,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """新建数据库连接（密码加密落库）。"""
    payload = data.model_dump()
    if payload.get("password"):
        payload["password"] = encrypt(payload["password"])
    obj = DBConnection(**payload)
    db.add(obj)
    await db.flush()
    await db.refresh(obj)
    return obj


@router.put("/db-connections/{conn_id}", response_model=DBConnOut)
async def update_db_connection(
    conn_id: int,
    data: DBConnUpdate,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """更新数据库连接（传入新密码则加密落库，空则不变）。"""
    obj = await db.get(DBConnection, conn_id)
    if not obj:
        raise NotFoundError("连接不存在")
    for k, v in data.model_dump(exclude_unset=True).items():
        if k == "password" and v:
            v = encrypt(v)
        setattr(obj, k, v)
    await db.flush()
    await db.refresh(obj)
    return obj


@router.delete("/db-connections/{conn_id}")
async def delete_db_connection(
    conn_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """删除数据库连接。"""
    obj = await db.get(DBConnection, conn_id)
    if not obj:
        raise NotFoundError("连接不存在")
    await db.delete(obj)
    return {"code": 200, "message": "已删除", "data": {"id": conn_id}}


@router.post("/db-connections/{conn_id}/test")
async def test_db_connection(
    conn_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """测试数据库连通性：按 dialect 加载驱动并真连 SELECT 1（非仅 TCP 探测）。

    驱动未安装时诚实回复，不诈称成功。同步 SQLAlchemy 连接放线程池跑。
    """
    from fastapi.concurrency import run_in_threadpool

    obj = await db.get(DBConnection, conn_id)
    if not obj:
        raise NotFoundError("连接不存在")

    password = decrypt(obj.password) if obj.password else ""
    try:
        res = await run_in_threadpool(
            _test_db_conn,
            dialect=obj.dialect,
            host=obj.host,
            port=obj.port,
            username=obj.username or "",
            password=password,
            database=obj.database or "",
        )
    except Exception as exc:  # noqa: BLE001
        return {"code": 200, "message": f"测试失败: {exc}", "data": {"reachable": False}}
    return {
        "code": 200,
        "message": res["message"],
        "data": {
            "reachable": bool(res["ok"]),
            "driver_installed": bool(res.get("driver_installed")),
            "driver": res.get("driver"),
            "stage": res.get("stage"),
        },
    }
