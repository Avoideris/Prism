"""CI 状态回调（`services/ci_callback.py` + `api/v1/ci.py` 的接线）。

§1.7 的第三块。锁住四件事：

1. **地址只认 http/https 且必须有主机名**：只写 `ci.example.com/hook` 会被
   `httpx` 当成相对路径直接抛，而错误要等到**跑完几分钟的执行之后**才出现在
   `data.callback` 里——写入口挡住才有人当场知道。
2. **可清空、但不会被开关顺手清掉**：`callback_url` 走 `model_fields_set` 判据，
   否则前端那个只发 `{"enabled": false}` 的开关会把回调地址一起抹掉。
3. **回调失败绝不反噬**：`send_ci_callback` 永不抛——配错地址不能把跑完的执行
   变成 500，CI 拿到 5xx 会当成"平台挂了"而不是"用例失败了"。
4. **回调体不带用例日志**：`run_execution` 的 `data` 里挂着 `results`（每条用例的
   完整日志），几 MB 的包打到 CI 接收端只会超时。只挑两个 id 空间各自的主键。
"""
from __future__ import annotations

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.v1.ci import (
    CiTriggerIn,
    CiTriggerUpdate,
    _fire_callback,
    create_trigger,
    list_triggers,
    update_trigger,
)
from app.core.exceptions import BadRequestError
from app.database import Base
from app.models.execution import CiTrigger
from app.services import ci_callback


@pytest_asyncio.fixture
async def session(tmp_path):
    url = f"sqlite+aiosqlite:///{(tmp_path / 'ci_cb.db').as_posix()}"
    engine = create_async_engine(url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


# ==================== 1. 地址校验 ====================
@pytest.mark.parametrize(
    "url",
    [
        None,
        "",
        "   ",
        "https://ci.example.com/hook",
        "http://10.0.0.5:8080/jenkins/notify",
        "https://hooks.slack.com/services/T/B/X",
    ],
)
def test_valid_callback_urls_pass(url):
    assert ci_callback.validate_callback_url(url) is None


@pytest.mark.parametrize(
    "url",
    [
        "ci.example.com/hook",  # 缺 scheme → httpx 会当相对路径
        "ftp://ci.example.com/hook",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "https://",  # 有 scheme 没主机名
    ],
)
def test_invalid_callback_urls_are_rejected_with_a_hint(url):
    err = ci_callback.validate_callback_url(url)
    assert err, f"{url!r} 应该被拒"
    assert "http" in err


# ==================== 2. 回调体 ====================
def _trigger(**kw) -> CiTrigger:
    t = CiTrigger(
        project_id=kw.pop("project_id", 1),
        name=kw.pop("name", "主干冒烟"),
        token="tok",
        target_type=kw.pop("target_type", "case"),
        target_id=kw.pop("target_id", 7),
        callback_url=kw.pop("callback_url", "https://ci.example.com/hook"),
        enabled=1,
    )
    t.id = kw.pop("id", 42)
    return t


def test_payload_identifies_the_trigger_and_the_terminal_state():
    payload = ci_callback.build_payload(
        _trigger(),
        status="failed",
        record_id=99,
        total=10,
        passed=8,
        failed=2,
        skipped=0,
        duration_ms=1234,
        report_html="/reports/record-99.html",
    )
    assert payload["trigger"] == "主干冒烟"
    assert payload["trigger_id"] == 42
    assert payload["target_type"] == "case" and payload["target_id"] == 7
    assert payload["status"] == "failed"
    assert payload["record_id"] == 99
    assert (payload["total"], payload["passed"], payload["failed"]) == (10, 8, 2)
    assert payload["report_html"] == "/reports/record-99.html"


def test_payload_keeps_the_two_id_spaces_apart():
    """用例触发填 record_id、压测触发填 result_id——两者 id 空间无关，不混成一个键。"""
    case_run = ci_callback.build_payload(_trigger(target_type="case"), status="passed", record_id=5)
    perf_run = ci_callback.build_payload(_trigger(target_type="perf"), status="passed", result_id=5)
    assert case_run["record_id"] == 5 and case_run["result_id"] is None
    assert perf_run["result_id"] == 5 and perf_run["record_id"] is None


@pytest.mark.asyncio
async def test_fire_callback_does_not_leak_the_per_case_logs(monkeypatch):
    """`data.results` 是每条用例的完整日志；透传出去就是几 MB 的 POST。"""
    data = {
        "record_id": 1,
        "status": "passed",
        "total": 2,
        "results": [{"case": "a", "logs": "x" * 1000}],
        "session_fixtures": [{"k": "v"}],
        "notes": ["…"],
    }
    sent: list[dict] = []

    async def fake_send(url, payload):
        sent.append(payload)
        return "回调成功（HTTP 200）"

    monkeypatch.setattr(ci_callback, "send_ci_callback", fake_send)
    out = await _fire_callback(_trigger(), data)

    assert out == "回调成功（HTTP 200）"
    assert len(sent) == 1
    assert "results" not in sent[0] and "session_fixtures" not in sent[0] and "notes" not in sent[0]


@pytest.mark.asyncio
async def test_fire_callback_is_a_noop_without_a_url():
    """没配地址 → 返回 None，响应里 `callback` 键缺席（比出现"没配"更诚实）。"""
    assert await _fire_callback(_trigger(callback_url=None), {"status": "passed"}) is None
    assert await _fire_callback(_trigger(callback_url="  "), {"status": "passed"}) is None


# ==================== 3. 发送（httpx 打桩，不走网络） ====================
class _Resp:
    def __init__(self, code: int):
        self.status_code = code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class _FakeClient:
    def __init__(self, *, code: int = 200, boom: Exception | None = None):
        self.code, self.boom, self.calls = code, boom, []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, json=None):
        self.calls.append((url, json))
        if self.boom:
            raise self.boom
        return _Resp(self.code)


def _patch_client(monkeypatch, client: _FakeClient) -> None:
    monkeypatch.setattr(ci_callback.httpx, "AsyncClient", lambda **kw: client)


@pytest.mark.asyncio
async def test_send_posts_the_payload_as_json(monkeypatch):
    client = _FakeClient(code=200)
    _patch_client(monkeypatch, client)
    msg = await ci_callback.send_ci_callback("https://ci.example.com/hook", {"status": "passed"})
    assert "成功" in msg and "200" in msg
    assert client.calls == [("https://ci.example.com/hook", {"status": "passed"})]


@pytest.mark.asyncio
async def test_send_reports_http_error_without_raising(monkeypatch):
    _patch_client(monkeypatch, _FakeClient(code=500))
    msg = await ci_callback.send_ci_callback("https://ci.example.com/hook", {})
    assert msg.startswith("回调失败") and "500" in msg


@pytest.mark.asyncio
async def test_send_swallows_transport_errors(monkeypatch):
    """连接被拒 / DNS 挂了都不能反噬调用方：配错地址不该把执行变成 500。"""
    _patch_client(monkeypatch, _FakeClient(boom=OSError("connection refused")))
    msg = await ci_callback.send_ci_callback("https://ci.example.com/hook", {})
    assert msg.startswith("回调失败") and "OSError" in msg


# ==================== 4. API 接线 ====================
async def _make(session, **kw) -> int:
    payload = {"project_id": 1, "name": "主干冒烟", "target_type": "case", "target_id": 7, **kw}
    res = await create_trigger(data=CiTriggerIn(**payload), _=None, db=session)
    return res["data"]["id"]


@pytest.mark.asyncio
async def test_create_rejects_a_scheme_less_callback_url(session):
    with pytest.raises(BadRequestError) as ei:
        await _make(session, callback_url="ci.example.com/hook")
    assert "http" in str(ei.value.message if hasattr(ei.value, "message") else ei.value)


@pytest.mark.asyncio
async def test_create_accepts_and_echoes_the_callback_url(session):
    tid = await _make(session, callback_url="https://ci.example.com/hook")
    rows = (await list_triggers(project_id=1, _=None, db=session))["data"]
    row = next(r for r in rows if r["id"] == tid)
    assert row["callback_url"] == "https://ci.example.com/hook"


@pytest.mark.asyncio
async def test_blank_callback_url_is_stored_as_null(session):
    """空串归一成 None：库里只该有一种"没配"。"""
    tid = await _make(session, callback_url="   ")
    rows = (await list_triggers(project_id=1, _=None, db=session))["data"]
    assert next(r for r in rows if r["id"] == tid)["callback_url"] is None


@pytest.mark.asyncio
async def test_toggle_does_not_wipe_the_callback_url(session):
    """前端那个只发 `{"enabled": false}` 的开关不能顺手把回调地址抹掉。"""
    tid = await _make(session, callback_url="https://ci.example.com/hook")
    res = await update_trigger(
        trigger_id=tid, data=CiTriggerUpdate(enabled=False), _=None, db=session
    )
    assert res["data"]["enabled"] is False
    assert res["data"]["callback_url"] == "https://ci.example.com/hook"


@pytest.mark.asyncio
async def test_callback_url_can_be_changed_and_cleared(session):
    tid = await _make(session, callback_url="https://a.example.com/hook")
    changed = await update_trigger(
        trigger_id=tid,
        data=CiTriggerUpdate(callback_url="https://b.example.com/hook"),
        _=None,
        db=session,
    )
    assert changed["data"]["callback_url"] == "https://b.example.com/hook"

    cleared = await update_trigger(
        trigger_id=tid, data=CiTriggerUpdate(callback_url=None), _=None, db=session
    )
    assert cleared["data"]["callback_url"] is None


@pytest.mark.asyncio
async def test_update_rejects_a_bad_callback_url(session):
    tid = await _make(session)
    with pytest.raises(BadRequestError):
        await update_trigger(
            trigger_id=tid, data=CiTriggerUpdate(callback_url="ftp://x/y"), _=None, db=session
        )


def test_both_write_models_expose_callback_url():
    """创建与编辑是两个模型；漏掉一个就是"能建不能改"（或反过来）。"""
    assert "callback_url" in CiTriggerIn.model_fields
    assert "callback_url" in CiTriggerUpdate.model_fields
    # 编辑模型必须可缺省，否则开关那个只发 enabled 的请求会 422
    assert CiTriggerUpdate.model_fields["callback_url"].is_required() is False
