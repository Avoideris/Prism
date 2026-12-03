"""项目配置扩展 API：变量(参数化) + 参数化数据集 + 数据库连接。"""
import json

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import require_permission
from app.core.crypto import decrypt, encrypt
from app.core.exceptions import BadRequestError, ConflictError, NotFoundError
from app.database import get_db
from app.models.project import DBConnection, ParamDataset, Variable
from app.models.system import User
from app.models.testdesign import ApiFixture, TestCase
from app.schemas.config import (
    DBConnCreate,
    DBConnOut,
    DBConnUpdate,
    ParamDatasetCreate,
    ParamDatasetListItem,
    ParamDatasetOut,
    ParamDatasetUpdate,
    ParamParseIn,
    ParamPreviewSqlIn,
    VariableCreate,
    VariableOut,
    VariableUpdate,
)
from app.services import param_data
from app.services.dbconn import _DIALECT_DRIVERS, build_url, test_connection as _test_db_conn

router = APIRouter(prefix="/config", tags=["项目配置"])


@router.get("/db-dialects")
async def list_db_dialects(_: User = Depends(require_permission("db:manage"))):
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
    _: User = Depends(require_permission("project:read")),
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
    _: User = Depends(require_permission("project:write")),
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
    _: User = Depends(require_permission("project:write")),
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
    _: User = Depends(require_permission("project:write")),
    db: AsyncSession = Depends(get_db),
):
    """删除变量。"""
    obj = await db.get(Variable, var_id)
    if not obj:
        raise NotFoundError("变量不存在")
    await db.delete(obj)
    return {"code": 200, "message": "已删除", "data": {"id": var_id}}


# ==================== 参数化数据集 ====================
def _dataset_out(obj: ParamDataset) -> dict:
    """ORM → 详情载荷。columns/rows 从 Text 里的 JSON 归一化成对象再回。"""
    columns, rows = param_data.normalize(obj.columns, obj.rows)
    return {
        "id": obj.id,
        "project_id": obj.project_id,
        "name": obj.name,
        "description": obj.description,
        "source": obj.source or "manual",
        "columns": columns,
        "rows": rows,
        "db_conn_id": obj.db_conn_id,
        "sql": obj.sql,
        "max_rows": obj.max_rows,
        "created_at": obj.created_at,
    }


def _dataset_list_item(obj: ParamDataset) -> dict:
    columns, rows = param_data.normalize(obj.columns, obj.rows)
    return {
        "id": obj.id,
        "project_id": obj.project_id,
        "name": obj.name,
        "description": obj.description,
        "source": obj.source or "manual",
        "column_names": [c["name"] for c in columns],
        "row_count": len(rows),
        "enabled_row_count": sum(1 for r in rows if r.get("enabled")),
        "db_conn_id": obj.db_conn_id,
        "max_rows": obj.max_rows,
        "created_at": obj.created_at,
    }


def _check_columns(columns: list | None) -> None:
    """列名必须能当 ${列名} 用，非法直接 400——落库后才发现渲染不出来更难查。"""
    errors = param_data.validate_columns(
        [c if isinstance(c, dict) else c.model_dump() for c in (columns or [])]
    )
    if errors:
        raise BadRequestError("；".join(errors))


async def _check_name_unique(
    db: AsyncSession, project_id: int, name: str, exclude_id: int | None = None
) -> None:
    stmt = select(ParamDataset.id).where(
        ParamDataset.project_id == project_id, ParamDataset.name == name
    )
    if exclude_id is not None:
        stmt = stmt.where(ParamDataset.id != exclude_id)
    if (await db.execute(stmt)).first():
        raise ConflictError(f"数据集「{name}」在本项目中已存在")


async def _dataset_url(db: AsyncSession, db_conn_id: int | None) -> str:
    """取被测库连接串（密码在此解密，不回给前端）。"""
    if not db_conn_id:
        raise BadRequestError("请先选择取数用的数据库连接")
    conn = await db.get(DBConnection, db_conn_id)
    if not conn:
        raise NotFoundError("数据库连接不存在")
    return build_url(
        conn.dialect,
        host=conn.host,
        port=conn.port,
        username=conn.username or "",
        password=decrypt(conn.password) if conn.password else "",
        database=conn.database or "",
    )


@router.get("/param-datasets", response_model=list[ParamDatasetListItem])
async def list_param_datasets(
    project_id: int | None = None,
    _: User = Depends(require_permission("project:read")),
    db: AsyncSession = Depends(get_db),
):
    """参数化数据集列表。只回列名与行数，行数据在详情接口取。"""
    stmt = select(ParamDataset)
    if project_id is not None:
        stmt = stmt.where(ParamDataset.project_id == project_id)
    result = await db.execute(stmt.order_by(ParamDataset.id.desc()))
    return [_dataset_list_item(o) for o in result.scalars().all()]


@router.get("/param-datasets/{ds_id}", response_model=ParamDatasetOut)
async def get_param_dataset(
    ds_id: int,
    _: User = Depends(require_permission("project:read")),
    db: AsyncSession = Depends(get_db),
):
    """数据集详情（含列与全部行）。"""
    obj = await db.get(ParamDataset, ds_id)
    if not obj:
        raise NotFoundError("数据集不存在")
    return _dataset_out(obj)


@router.post("/param-datasets", response_model=ParamDatasetOut)
async def create_param_dataset(
    data: ParamDatasetCreate,
    _: User = Depends(require_permission("project:write")),
    db: AsyncSession = Depends(get_db),
):
    """新建数据集。列名合法性与项目内名称唯一性在此校验。"""
    name = (data.name or "").strip()
    if not name:
        raise BadRequestError("数据集名称不能为空")
    _check_columns(data.columns)
    await _check_name_unique(db, data.project_id, name)

    columns, rows = param_data.normalize(
        [c.model_dump() for c in data.columns], [r.model_dump() for r in data.rows]
    )
    obj = ParamDataset(
        project_id=data.project_id,
        name=name,
        description=data.description,
        source=data.source,
        columns=json.dumps(columns, ensure_ascii=False),
        rows=json.dumps(rows, ensure_ascii=False),
        db_conn_id=data.db_conn_id,
        sql=data.sql,
        max_rows=data.max_rows,
    )
    db.add(obj)
    await db.flush()
    await db.refresh(obj)
    return _dataset_out(obj)


@router.put("/param-datasets/{ds_id}", response_model=ParamDatasetOut)
async def update_param_dataset(
    ds_id: int,
    data: ParamDatasetUpdate,
    _: User = Depends(require_permission("project:write")),
    db: AsyncSession = Depends(get_db),
):
    """更新数据集。columns/rows 一起归一化后落库（新行在此拿到行 id）。"""
    obj = await db.get(ParamDataset, ds_id)
    if not obj:
        raise NotFoundError("数据集不存在")
    payload = data.model_dump(exclude_unset=True)

    if "name" in payload:
        name = (payload["name"] or "").strip()
        if not name:
            raise BadRequestError("数据集名称不能为空")
        await _check_name_unique(db, obj.project_id, name, exclude_id=ds_id)
        payload["name"] = name
    if "columns" in payload:
        _check_columns(payload["columns"])

    # 列与行必须同批归一化：行要按最终列补空串，只改一边会让新列在旧行里缺键
    if "columns" in payload or "rows" in payload:
        columns, rows = param_data.normalize(
            payload["columns"] if "columns" in payload else obj.columns,
            payload["rows"] if "rows" in payload else obj.rows,
        )
        payload["columns"] = json.dumps(columns, ensure_ascii=False)
        payload["rows"] = json.dumps(rows, ensure_ascii=False)

    for k, v in payload.items():
        setattr(obj, k, v)
    await db.flush()
    await db.refresh(obj)
    return _dataset_out(obj)


@router.delete("/param-datasets/{ds_id}")
async def delete_param_dataset(
    ds_id: int,
    _: User = Depends(require_permission("project:write")),
    db: AsyncSession = Depends(get_db),
):
    """删除数据集。仍被用例绑定时拒绝并列出用例名——静默删会让那些用例下次执行整体跳过。"""
    obj = await db.get(ParamDataset, ds_id)
    if not obj:
        raise NotFoundError("数据集不存在")
    bound = (
        await db.execute(
            select(TestCase.name).where(TestCase.param_dataset_id == ds_id).limit(10)
        )
    ).scalars().all()
    if bound:
        raise ConflictError(
            f"数据集「{obj.name}」仍被 {len(bound)} 个用例绑定（{'、'.join(bound)}），请先解绑"
        )
    await db.delete(obj)
    return {"code": 200, "message": "已删除", "data": {"id": ds_id}}


@router.post("/param-datasets/parse")
async def parse_param_data(
    data: ParamParseIn,
    _: User = Depends(require_permission("project:write")),
):
    """CSV / JSON 文本 → 列 + 行预览。只解析不落库，用户确认后再走 PUT 保存。"""
    if data.format == "json":
        columns, rows, notes = param_data.parse_json(data.text)
    else:
        columns, rows, notes = param_data.parse_csv(data.text)
    return {
        "code": 200,
        "message": "解析完成" if rows else "没有解析到数据行",
        "data": {"columns": columns, "rows": rows, "notes": notes},
    }


@router.post("/param-datasets/preview-sql")
async def preview_param_sql(
    data: ParamPreviewSqlIn,
    _: User = Depends(require_permission("db:manage")),
    db: AsyncSession = Depends(get_db),
):
    """SQL 取数预览：连被测库跑一次 SELECT，回列与行。

    只允许 SELECT / WITH（守卫在 param_data.guard_select_only），写操作走后置处理那条明路。
    错误以 data.error 回，不抛 500——SQL 写错是家常事，不该当服务异常。
    """
    from fastapi.concurrency import run_in_threadpool

    url = await _dataset_url(db, data.db_conn_id)
    limit = min(data.limit or param_data.PARAM_MAX_ROWS, param_data.PARAM_MAX_ROWS)
    columns, rows, error = await run_in_threadpool(
        param_data.fetch_sql_rows, url, data.sql, limit
    )
    return {
        "code": 200,
        "message": error or f"取到 {len(rows)} 行",
        "data": {"columns": columns, "rows": rows, "error": error},
    }


# ==================== 数据库连接 ====================
@router.get("/db-connections", response_model=list[DBConnOut])
async def list_db_connections(
    project_id: int | None = None,
    _: User = Depends(require_permission("db:manage")),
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
    _: User = Depends(require_permission("db:manage")),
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
    _: User = Depends(require_permission("db:manage")),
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
    _: User = Depends(require_permission("db:manage")),
    db: AsyncSession = Depends(get_db),
):
    """删除数据库连接。

    被接口夹具的清理 SQL 引用时拒绝删除（409）。夹具是**隐式生效**的：删掉它依赖的库连接
    不会有任何人点开看见，只会在下一次执行的 teardown 里静默跳过清理、脏数据留在库里。
    SQLite 上外键 ondelete 默认不生效，所以只能在应用层拦。

    用例的 `db_conn_id` / `post_db_conn_id` **本轮不拦**（保持既有行为）：那是显式配在用例上
    的、点开用例就能看见的绑定，而且已有存量数据依赖"能删"这个行为。
    """
    obj = await db.get(DBConnection, conn_id)
    if not obj:
        raise NotFoundError("连接不存在")
    used_by = (
        await db.execute(
            select(ApiFixture.name).where(ApiFixture.teardown_db_conn_id == conn_id).limit(10)
        )
    ).scalars().all()
    if used_by:
        raise ConflictError(
            f"连接「{obj.name}」仍被 {len(used_by)} 个接口夹具的清理 SQL 引用"
            f"（{'、'.join(used_by)}），请先在「接口管理 → 夹具」里改掉或删除这些夹具"
        )
    await db.delete(obj)
    return {"code": 200, "message": "已删除", "data": {"id": conn_id}}


@router.post("/db-connections/{conn_id}/test")
async def test_db_connection(
    conn_id: int,
    _: User = Depends(require_permission("db:manage")),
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
            # 实际连上的库名（留空时是探测默认库）与验证范围/环境提示。note 讲环境或验证范围而非失败原因，与 message 分开以免误导排查
            "database": res.get("database"),
            "note": res.get("note"),
        },
    }
