"""接口夹具（ApiFixture，§5.39）：conftest 式共享前后置的 CRUD。"""
import json
from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.v1.auth import require_permission
from app.core.exceptions import BadRequestError, NotFoundError
from app.database import get_db
from app.models.system import User
from app.models.project import DBConnection
from app.models.testdesign import Api, ApiFixture, Suite
from app.schemas.testdesign import ApiFixtureCreate, ApiFixtureOut, ApiFixtureUpdate
router = APIRouter()
# ==================== 接口夹具 ApiFixture ====================
# conftest 式共享前后置：装载后对范围内所有用例隐式生效，按作用域只跑一次并自动倒序收尾。
# 执行侧见 services/exec_engine.py::load_fixtures + runner/fixtures.py。
FIXTURE_SCOPES = ("session", "case")
FIXTURE_SETUP_KINDS = ("api", "script")
FIXTURE_TEARDOWN_KINDS = ("none", "api", "script", "sql")
FIXTURE_APPLY_TO = ("project", "suite")


async def _validate_fixture(db: AsyncSession, *, project_id: int, merged: dict) -> None:
    """校验夹具的枚举取值、体是否配全、以及引用是否同项目。

    刻意在写入时全部拦住：夹具是**隐式生效**的，配错了不会像用例那样"点开就看见"，
    而是在下一次执行时让整个套件红掉。边界上拦住比留到线程池里报便宜得多。
    """
    if merged.get("scope") not in FIXTURE_SCOPES:
        raise BadRequestError(f"夹具作用域只能是 {'/'.join(FIXTURE_SCOPES)}")
    if merged.get("setup_kind") not in FIXTURE_SETUP_KINDS:
        raise BadRequestError(f"夹具 setup 类型只能是 {'/'.join(FIXTURE_SETUP_KINDS)}")
    if merged.get("teardown_kind") not in FIXTURE_TEARDOWN_KINDS:
        raise BadRequestError(f"夹具 teardown 类型只能是 {'/'.join(FIXTURE_TEARDOWN_KINDS)}")
    if merged.get("apply_to") not in FIXTURE_APPLY_TO:
        raise BadRequestError(f"夹具生效范围只能是 {'/'.join(FIXTURE_APPLY_TO)}")

    # 体必须配全，否则装载了却什么都不干（比不装载更难查）
    if merged.get("setup_kind") == "api" and not merged.get("setup_api_id"):
        raise BadRequestError("setup 选「接口」时必须指定接口")
    if merged.get("setup_kind") == "script" and not (merged.get("setup_script") or "").strip():
        raise BadRequestError("setup 选「脚本」时脚本内容不能为空")
    td_kind = merged.get("teardown_kind")
    if td_kind == "api" and not merged.get("teardown_api_id"):
        raise BadRequestError("teardown 选「接口」时必须指定接口")
    if td_kind in ("script", "sql") and not (merged.get("teardown_script") or "").strip():
        raise BadRequestError(
            "teardown 选「脚本」时脚本内容不能为空" if td_kind == "script" else "teardown 选「清理 SQL」时 SQL 不能为空"
        )
    if td_kind == "sql" and not merged.get("teardown_db_conn_id"):
        raise BadRequestError("teardown 选「清理 SQL」时必须指定目标库连接")

    api_ids = {
        value
        for value in (merged.get("setup_api_id"), merged.get("teardown_api_id"))
        if value is not None
    }
    if api_ids:
        rows = await db.execute(select(Api).where(Api.id.in_(api_ids)))
        apis = list(rows.scalars().all())
        missing = sorted(api_ids - {a.id for a in apis})
        if missing:
            raise NotFoundError(f"夹具引用的接口不存在：{missing}")
        if any(a.project_id != project_id for a in apis):
            raise BadRequestError("夹具引用的接口必须属于当前项目")

    conn_id = merged.get("teardown_db_conn_id")
    if conn_id is not None:
        conn = await db.get(DBConnection, conn_id)
        if conn is None:
            raise NotFoundError("夹具引用的数据库连接不存在")
        if conn.project_id not in (None, project_id):
            raise BadRequestError("夹具引用的数据库连接必须属于当前项目或为全局连接")

    suite_ids = merged.get("suite_ids") or []
    if merged.get("apply_to") == "suite":
        if not suite_ids:
            raise BadRequestError("生效范围选「指定套件」时必须至少勾选一个套件")
        rows = await db.execute(select(Suite).where(Suite.id.in_(suite_ids)))
        suites = list(rows.scalars().all())
        missing = sorted(set(suite_ids) - {s.id for s in suites})
        if missing:
            raise NotFoundError(f"夹具指定的套件不存在：{missing}")
        if any(s.project_id != project_id for s in suites):
            raise BadRequestError("夹具指定的套件必须属于当前项目")


def _fixture_payload(payload: dict) -> dict:
    """把 schema 的 `suite_ids: list[int]` 落成库里的 JSON 文本。"""
    out = dict(payload)
    if "suite_ids" in out:
        ids = out["suite_ids"]
        out["suite_ids"] = json.dumps(sorted({int(i) for i in ids})) if ids else None
    return out


@router.get("/api-fixtures", response_model=list[ApiFixtureOut])
async def list_api_fixtures(
    project_id: int | None = None,
    _: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    """接口夹具列表。setup 顺序即 order_no 正序，列表按同一口径排，避免界面顺序与执行顺序不一致。"""
    stmt = select(ApiFixture)
    if project_id is not None:
        stmt = stmt.where(ApiFixture.project_id == project_id)
    stmt = stmt.order_by(ApiFixture.order_no.asc(), ApiFixture.id.asc())
    result = await db.execute(stmt)
    return result.scalars().all()


@router.post("/api-fixtures", response_model=ApiFixtureOut)
async def create_api_fixture(
    data: ApiFixtureCreate,
    _: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    payload = data.model_dump()
    await _validate_fixture(db, project_id=data.project_id, merged=payload)
    obj = ApiFixture(**_fixture_payload(payload))
    db.add(obj)
    await db.flush()
    await db.refresh(obj)
    return obj


@router.put("/api-fixtures/{fixture_id}", response_model=ApiFixtureOut)
async def update_api_fixture(
    fixture_id: int,
    data: ApiFixtureUpdate,
    _: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    obj = await db.get(ApiFixture, fixture_id)
    if not obj:
        raise NotFoundError("接口夹具不存在")
    payload = data.model_dump(exclude_unset=True)
    # 校验对「改完后的整体形态」做：只改 teardown_kind=sql 不带库连接时，得把库里现有值合进来一起判
    merged = {
        "scope": obj.scope,
        "setup_kind": obj.setup_kind,
        "setup_api_id": obj.setup_api_id,
        "setup_script": obj.setup_script,
        "teardown_kind": obj.teardown_kind,
        "teardown_api_id": obj.teardown_api_id,
        "teardown_script": obj.teardown_script,
        "teardown_db_conn_id": obj.teardown_db_conn_id,
        "apply_to": obj.apply_to,
        "suite_ids": ApiFixtureOut.model_validate(obj).suite_ids,
        **payload,
    }
    await _validate_fixture(db, project_id=obj.project_id, merged=merged)
    for k, v in _fixture_payload(payload).items():
        setattr(obj, k, v)
    await db.flush()
    await db.refresh(obj)
    return obj


@router.delete("/api-fixtures/{fixture_id}")
async def delete_api_fixture(
    fixture_id: int,
    _: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    obj = await db.get(ApiFixture, fixture_id)
    if not obj:
        raise NotFoundError("接口夹具不存在")
    await db.delete(obj)
    return {"code": 200, "message": "已删除", "data": {"id": fixture_id}}
