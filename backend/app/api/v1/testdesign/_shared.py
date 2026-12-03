"""测试设计路由内部共享校验件（无路由）：用例引用/模块归属校验与 JSON id 解析。"""
import json
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.exceptions import BadRequestError, NotFoundError
from app.models.project import DBConnection, ParamDataset
from app.models.testdesign import Api, ApiModule, TestCase
def _json_api_ids(raw: str | None) -> set[int]:
    if not raw:
        return set()
    try:
        steps = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise BadRequestError("接口步骤不是有效的 JSON") from exc
    if not isinstance(steps, list):
        raise BadRequestError("接口步骤必须是数组")
    ids: set[int] = set()
    for step in steps:
        if not isinstance(step, dict):
            raise BadRequestError("接口步骤中的每一项必须是对象")
        api_id = step.get("api_id")
        if api_id is not None:
            if not isinstance(api_id, int):
                raise BadRequestError("接口步骤的 api_id 必须是整数")
            ids.add(api_id)
        legacy_ids = step.get("api_ids")
        if legacy_ids is not None and not isinstance(legacy_ids, list):
            raise BadRequestError("接口步骤的 api_ids 必须是整数数组")
        for legacy_id in legacy_ids or []:
            if not isinstance(legacy_id, int):
                raise BadRequestError("接口步骤的 api_ids 必须是整数数组")
            ids.add(legacy_id)
    return ids


async def _validate_case_links(
    db: AsyncSession,
    *,
    project_id: int,
    api_id: int | None,
    api_steps: str | None,
    pre_ref_case_id: int | None,
    db_conn_id: int | None,
    post_db_conn_id: int | None,
    param_dataset_id: int | None,
    current_case_id: int | None = None,
) -> None:
    api_ids = _json_api_ids(api_steps)
    if api_id is not None:
        api_ids.add(api_id)
    if api_ids:
        rows = await db.execute(select(Api).where(Api.id.in_(api_ids)))
        apis = list(rows.scalars().all())
        missing = sorted(api_ids - {api.id for api in apis})
        if missing:
            raise NotFoundError(f"引用的接口不存在：{missing}")
        if any(api.project_id != project_id for api in apis):
            raise BadRequestError("用例引用的接口必须属于当前项目")

    if pre_ref_case_id is not None:
        if pre_ref_case_id == current_case_id:
            raise BadRequestError("用例不能把自己设为前置引用")
        ref_case = await db.get(TestCase, pre_ref_case_id)
        if ref_case is None:
            raise NotFoundError("前置引用用例不存在")
        if ref_case.project_id != project_id:
            raise BadRequestError("前置引用用例必须属于当前项目")

    conn_ids = {value for value in (db_conn_id, post_db_conn_id) if value is not None}
    if conn_ids:
        rows = await db.execute(select(DBConnection).where(DBConnection.id.in_(conn_ids)))
        connections = list(rows.scalars().all())
        missing = sorted(conn_ids - {conn.id for conn in connections})
        if missing:
            raise NotFoundError(f"数据库连接不存在：{missing}")
        if any(conn.project_id not in (None, project_id) for conn in connections):
            raise BadRequestError("数据库连接必须属于当前项目或为全局连接")

    if param_dataset_id is not None:
        dataset = await db.get(ParamDataset, param_dataset_id)
        if dataset is None:
            raise NotFoundError("参数化数据集不存在")
        if dataset.project_id != project_id:
            raise BadRequestError("参数化数据集必须属于当前项目")


async def _validate_module_project(
    db: AsyncSession, module_id: int | None, project_id: int
) -> None:
    if module_id is None:
        return
    module = await db.get(ApiModule, module_id)
    if module is None:
        raise NotFoundError("接口模块不存在")
    if module.project_id != project_id:
        raise BadRequestError("接口模块必须属于当前项目")


# codegen 支持的本机发行版。空串 = Playwright 自带 Chromium（默认，与改动前一致）。
