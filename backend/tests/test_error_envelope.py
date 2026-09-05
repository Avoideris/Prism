"""未处理异常也要回平台的错误信封（§5.46）。

真实事故链（2026-08-23 那次登录页误诊的后半段）：后端某个请求内部抛了异常，
Starlette 默认回 `500 + 纯文本 "Internal Server Error"`。响应体既不是 JSON、
也没有 `message`，前端 `apiErrorMessage` 一个字都取不到，只能弹兜底的
「登录失败」——看上去像账号密码错。而"后端根本没起"时 Next 代理回的**也是**
这一句纯文本，两者同形，界面上分不清是哪一层。

所以这里锁四件事：
  1. 未处理异常回 `{code, message, data}`，`message` 里带异常**类名** + 日志位置；
  2. `message` 里**不许**出现 `str(exc)`：异常消息常年混着连接串/SQL/密钥参数，
     回给浏览器等于开一个读内部状态的口子（本文件用一个假连接串当探针）；
  3. 兜底处理器不许把 `HTTPException`、`AppException` 一起吞成 500；
  4. 参数校验那条 422 不受影响。
"""
from __future__ import annotations

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.core.exceptions import NotFoundError, register_exception_handlers

# 假连接串：真实异常消息里最常夹带的东西就是这个形状（dbconn/llm 那几条路）。
# 断言的是"这段字不许出现在响应里"，所以它必须是能一眼认出的、且不是本仓真凭证。
LEAKY = "postgres://admin:s3cr3t-not-a-real-pw@10.0.0.9/prod"


class _Body(BaseModel):
    n: int


def _app() -> TestClient:
    app = FastAPI()
    register_exception_handlers(app)

    @app.get("/boom")
    async def boom():
        raise RuntimeError(f"connect failed: {LEAKY}")

    @app.get("/http-exc")
    async def http_exc():
        raise HTTPException(status_code=404, detail="这条用例不存在")

    @app.get("/app-exc")
    async def app_exc():
        raise NotFoundError("项目不存在")

    @app.post("/validate")
    async def validate(_: _Body):  # pragma: no cover - 只用来触发 422
        return {"ok": True}

    # raise_server_exceptions=False 是必须的：ServerErrorMiddleware 调完兜底处理器
    # 还会把异常重新抛出（正是靠这一抛，uvicorn 才会把堆栈打进 backend.error.log）。
    # 默认 True 时 TestClient 会把那个异常继续抛给测试，根本看不到响应。
    return TestClient(app, raise_server_exceptions=False)


def test_unhandled_exception_returns_envelope_not_plain_text():
    res = _app().get("/boom")
    assert res.status_code == 500
    # 纯文本 500 是这次要消灭的形状：Content-Type 必须是 json
    assert res.headers["content-type"].startswith("application/json")
    body = res.json()
    assert body["code"] == 500
    assert body["data"] is None
    # 前端 envelopeLike 认的就是 message 这个键（见 frontend/src/lib/api.ts）
    assert "message" in body
    # 类名要在：它是"我请求写错了 vs 后端有 Bug"的唯一判据
    assert "RuntimeError" in body["message"]
    # 指路要在：堆栈只在日志里，界面上得说清去哪看
    assert "logs/backend.error.log" in body["message"]


def test_envelope_does_not_leak_the_exception_message():
    res = _app().get("/boom")
    raw = res.text
    # 整条响应里都不许有连接串——密码、主机、库名一样都不给
    assert "s3cr3t" not in raw
    assert LEAKY not in raw
    assert "connect failed" not in raw


def test_http_exception_is_not_swallowed_into_500():
    res = _app().get("/http-exc")
    assert res.status_code == 404
    # FastAPI 自己的 HTTPException 处理器仍然生效（回 detail，不是被兜底改写成 500）
    assert res.json()["detail"] == "这条用例不存在"


def test_app_exception_still_wins_over_the_catch_all():
    res = _app().get("/app-exc")
    assert res.status_code == 404
    body = res.json()
    assert body["code"] == 404
    assert body["message"] == "项目不存在"


def test_validation_error_still_422():
    res = _app().post("/validate", json={"n": "不是数字"})
    assert res.status_code == 422
    assert res.json()["message"] == "参数校验失败"
