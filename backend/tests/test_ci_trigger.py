"""CI 触发器：局部更新 + 停用真生效 + 页面要用的字段。

背景（§5.47）：界面上那个「已启用 / 已停用」开关一直在发 `PUT /ci/triggers/{id}`，
而后端**从来没有这条路由**——405 的 rejection 在 `onChange` 里没人接，开关弹回原位、
页面上一个字都没有。而 `enabled` 在 webhook 端点是真读的，所以缺这条路由等于
「一个已经发出去的 Webhook 地址停不掉」，只能删了重建。

本文件锁住五件事：

1. **局部更新**：开关只发 `{"enabled": false}`，必须不碰 name / target_*。
   （字段若照 `CiTriggerIn` 那样必填，开关会一路 422。）
2. **停用真生效**：`enabled=0` 的触发器调 webhook 回「该触发器已禁用」——
   这条是"缺那条路由是功能缺失、不是洁癖"的证据。
3. **`target_type` 只认 suite / case**：webhook 端点是
   `if target_type == "suite": … else: 按用例跑`，写错值不报错、会拿套件 id
   当用例 id 静默跑错东西，所以在两个写入口都挡。
4. **列表必须回 `webhook_url`**：前端那一列读的就是它，后端不回时页面显示的是
   `undefined`、复制到的是 `http://host` + `undefined`。且它必须等于真实挂载路径
   （由 `settings.API_V1_PREFIX` + `router.prefix` 算出，不是写死的串）。
5. **凭据走请求头**：`X-CI-Token` 是必填 header。页面上印给用户 curl 的那段
   照抄就得能跑，所以这个契约要钉住——它曾经写成 `?token=`（真机 422）。
"""
from __future__ import annotations

import inspect

import pytest
import pytest_asyncio
from pydantic_core import PydanticUndefined
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from starlette.requests import Request

from app.api.v1.ci import (
    WEBHOOK_PATH,
    CiTriggerIn,
    CiTriggerUpdate,
    create_trigger,
    list_triggers,
    update_trigger,
    webhook_trigger,
)


def _fake_request() -> Request:
    """一个最小可用的 `Request`，供直接调端点的用例传参。

    §1.12b 给 `webhook_trigger` 加了 `request: Request` —— 端点要调 `mark_audit`
    把"是哪条流水线在打"记进审计。直接调端点（不走 ASGI 中间件）时
    `mark_audit` 会因为 `request.state.audit` 不是 `AuditMark` 而静默跳过，
    所以这里只要求 scope 里有 `state` 字典。
    """
    return Request({"type": "http", "method": "POST", "path": "/", "headers": [], "state": {}})
from app.config import settings
from app.core.exceptions import BadRequestError, NotFoundError, UnauthorizedError
from app.database import Base
from app.models.execution import CiTrigger


@pytest_asyncio.fixture
async def session(tmp_path):
    url = f"sqlite+aiosqlite:///{(tmp_path / 'ci.db').as_posix()}"
    engine = create_async_engine(url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


async def _make(session, **kw) -> int:
    payload = {
        "project_id": 1,
        "name": "主干冒烟",
        "target_type": "case",
        "target_id": 7,
        **kw,
    }
    res = await create_trigger(data=CiTriggerIn(**payload), _=None, db=session)
    return res["data"]["id"]


@pytest.mark.asyncio
async def test_partial_update_keeps_other_fields(session):
    """开关只发 enabled，name / 目标不许被顺手清掉。"""
    tid = await _make(session)
    res = await update_trigger(
        trigger_id=tid, data=CiTriggerUpdate(enabled=False), _=None, db=session
    )
    assert res["data"]["enabled"] is False
    assert res["data"]["name"] == "主干冒烟"
    assert (res["data"]["target_type"], res["data"]["target_id"]) == ("case", 7)

    back = await update_trigger(
        trigger_id=tid, data=CiTriggerUpdate(enabled=True), _=None, db=session
    )
    assert back["data"]["enabled"] is True


@pytest.mark.asyncio
async def test_update_can_rename_and_retarget(session):
    tid = await _make(session)
    res = await update_trigger(
        trigger_id=tid,
        data=CiTriggerUpdate(name="夜间回归", target_type="suite", target_id=3),
        _=None,
        db=session,
    )
    assert res["data"]["name"] == "夜间回归"
    assert (res["data"]["target_type"], res["data"]["target_id"]) == ("suite", 3)


@pytest.mark.asyncio
async def test_update_rejects_blank_name_and_missing_row(session):
    tid = await _make(session)
    with pytest.raises(BadRequestError):
        await update_trigger(
            trigger_id=tid, data=CiTriggerUpdate(name="   "), _=None, db=session
        )
    with pytest.raises(NotFoundError):
        await update_trigger(
            trigger_id=tid + 999, data=CiTriggerUpdate(enabled=False), _=None, db=session
        )


@pytest.mark.asyncio
async def test_target_type_guarded_on_both_write_paths(session):
    """写错 target_type 不会报错、会静默落到用例分支——所以两个入口都挡。"""
    with pytest.raises(BadRequestError):
        await _make(session, target_type="bogus")
    tid = await _make(session)
    with pytest.raises(BadRequestError):
        await update_trigger(
            trigger_id=tid,
            data=CiTriggerUpdate(target_type="Suite"),  # 大小写也不放过
            _=None,
            db=session,
        )


@pytest.mark.asyncio
async def test_disabled_trigger_refused_by_webhook(session):
    """停用之后 webhook 必须拒——这条让"没有 PUT 路由"成为真实的功能缺失。"""
    tid = await _make(session)
    trigger = await session.get(CiTrigger, tid)
    token = trigger.token

    await update_trigger(
        trigger_id=tid, data=CiTriggerUpdate(enabled=False), _=None, db=session
    )
    with pytest.raises(UnauthorizedError) as ei:
        await webhook_trigger(payload=None, request=_fake_request(), x_ci_token=token, db=session)
    assert "禁用" in str(ei.value.message if hasattr(ei.value, "message") else ei.value)

    with pytest.raises(UnauthorizedError):
        await webhook_trigger(
            payload=None, request=_fake_request(), x_ci_token="不存在的令牌", db=session
        )


@pytest.mark.asyncio
async def test_list_returns_webhook_url_and_it_matches_mount(session):
    """页面那一列读 webhook_url；不回它就显示 undefined。"""
    await _make(session)
    rows = (await list_triggers(project_id=1, _=None, db=session))["data"]
    assert rows and rows[0]["webhook_url"] == WEBHOOK_PATH
    assert rows[0]["token"]  # 含凭据的列表路由由 exec:run 权限保护。
    # 不是写死的串：改了前缀这里跟着变
    assert WEBHOOK_PATH == f"{settings.API_V1_PREFIX}/ci/trigger"
    assert rows[0]["webhook_url"].startswith("/")


def test_webhook_credential_is_a_required_header():
    """界面上印的 curl 照抄要能跑：凭据是必填的 X-CI-Token 请求头，不是 query 参数。"""
    param = inspect.signature(webhook_trigger).parameters["x_ci_token"]
    header = param.default
    assert type(header).__name__ == "Header"
    assert header.alias == "X-CI-Token"
    # FastAPI 把 `Header(...)` 的 `...` 转成 pydantic 的 undefined 哨兵，判"必填"看它
    assert header.default is PydanticUndefined
