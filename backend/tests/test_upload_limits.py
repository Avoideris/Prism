"""上传限制的共享助手（`core/uploads.py`）。

§1.8 的第二半。审计说「统一上传限制需补齐」，实际缺口不是"没有上限"（四个入口都读了
`settings.MAX_UPLOAD_SIZE_MB`），而是**上限的实现在两个地方**：

- `core/uploads.read_upload_limited`（读进内存，3 个入口在用）
- `api/v1/ai/uploads.py` 里手写的一份流式循环（落盘用）

两份实现一起改才不会漂移，而"漏改一份"的后果是某个入口的上限形同虚设、且没有任何报错。
本文件锁四件事：

1. **两条路都在共享模块里**（内存版 + 落盘版），且抛同一个异常类型——调用方给用户看的
   "文件超过限制（最大 NMB）"才能只写一次。
2. **边读边判**：超限立刻停，不是"先读满再判"（后者等于没有限制）。
3. **落盘版不留半成品**：盘上留一个截断的文件比直接失败更难查（用户以为传上去了）。
4. **没有第五份实现**：源码守卫挡"端点自己 `await file.read(`"。
"""
from __future__ import annotations

import io
import re
from pathlib import Path

import pytest
from starlette.datastructures import UploadFile

from app.core.uploads import (
    UploadTooLargeError,
    copy_upload_limited,
    read_upload_limited,
)

APP = Path(__file__).resolve().parents[1] / "app"

#: 四个上传入口。新增上传端点时必须同步登记——否则"统一限制"就只是当下这四个的统一。
UPLOAD_ENDPOINTS = (
    "api/v1/ai/uploads.py",
    "api/v1/knowledge.py",
    "api/v1/skills/artifacts.py",
    "api/v1/skills/market.py",
)


def _upload(data: bytes, name: str = "f.bin") -> UploadFile:
    return UploadFile(filename=name, file=io.BytesIO(data))


# ==================== 内存版 ====================
@pytest.mark.asyncio
async def test_read_upload_limited_accepts_file_at_limit():
    assert await read_upload_limited(_upload(b"abcd"), 4, chunk_size=2) == b"abcd"


@pytest.mark.asyncio
async def test_read_upload_limited_rejects_before_reading_unbounded_input():
    with pytest.raises(UploadTooLargeError):
        await read_upload_limited(_upload(b"abcdef"), 4, chunk_size=2)


# ==================== 落盘版 ====================
@pytest.mark.asyncio
async def test_copy_upload_limited_writes_the_file_and_returns_its_size(tmp_path):
    dest = tmp_path / "out.bin"
    written = await copy_upload_limited(_upload(b"abcdef"), dest, 6, chunk_size=2)
    assert written == 6
    assert dest.read_bytes() == b"abcdef"


@pytest.mark.asyncio
async def test_copy_upload_limited_removes_the_half_written_file(tmp_path):
    """超限时盘上不许留半成品——那是"看起来上传成功"的残缺文件，最难查。"""
    dest = tmp_path / "out.bin"
    with pytest.raises(UploadTooLargeError):
        await copy_upload_limited(_upload(b"abcdef"), dest, 4, chunk_size=2)
    assert not dest.exists()


@pytest.mark.asyncio
async def test_copy_upload_limited_cleans_up_on_unexpected_read_error(tmp_path):
    """读流出错（不只是超限）同样要清掉半成品，且原异常要透出去。"""

    class _Boom:
        def __init__(self):
            self.n = 0

        async def read(self, _size: int) -> bytes:
            self.n += 1
            if self.n == 1:
                return b"ab"
            raise OSError("网络断了")

    dest = tmp_path / "out.bin"
    upload = UploadFile(filename="f.bin", file=io.BytesIO(b""))
    upload.read = _Boom().read  # type: ignore[method-assign]
    with pytest.raises(OSError):
        await copy_upload_limited(upload, dest, 1024)
    assert not dest.exists()


@pytest.mark.asyncio
async def test_both_helpers_reject_a_non_positive_limit():
    """上限配成 0/负数（误配）必须当场报错，不能静默放行全部上传。"""
    with pytest.raises(ValueError):
        await read_upload_limited(_upload(b"a"), 0)
    with pytest.raises(ValueError):
        await copy_upload_limited(_upload(b"a"), "unused.bin", 0)


def test_both_helpers_share_one_exception_type():
    """同一种"超限"不该有两个异常类：调用方的可读话术只该写一次。"""
    assert issubclass(UploadTooLargeError, ValueError)
    assert UploadTooLargeError.__module__ == "app.core.uploads"


# ==================== 接线与单一来源守卫 ====================
def test_every_upload_endpoint_goes_through_a_shared_helper():
    for rel in UPLOAD_ENDPOINTS:
        text = (APP / rel).read_text(encoding="utf-8")
        assert "read_upload_limited" in text or "copy_upload_limited" in text, (
            f"{rel} 没有走 core.uploads 的共享助手"
        )


def test_no_endpoint_hand_rolls_its_own_upload_loop():
    """`await file.read(` 就是手写限流循环的指纹——它在端点里出现就是第五份实现。"""
    offenders = []
    for p in (APP / "api").rglob("*.py"):
        text = p.read_text(encoding="utf-8")
        if re.search(r"await\s+\w+\.read\(", text):
            offenders.append(str(p.relative_to(APP)))
    assert offenders == [], (
        f"这些端点自己读了上传流：{offenders}（请用 core.uploads 的 read/copy_upload_limited）"
    )


def test_the_limit_value_has_a_single_knob():
    """上限只有 `MAX_UPLOAD_SIZE_MB` 一个旋钮；别在端点里写死字节数。"""
    from app.config import settings

    assert isinstance(settings.MAX_UPLOAD_SIZE_MB, int) and settings.MAX_UPLOAD_SIZE_MB > 0
    hardcoded = []
    for rel in UPLOAD_ENDPOINTS:
        text = (APP / rel).read_text(encoding="utf-8")
        # 形如 `1024 * 1024 * 50` 的写死上限
        if re.search(r"1024\s*\*\s*1024\s*\*\s*\d+", text):
            hardcoded.append(rel)
    assert hardcoded == [], f"这些端点写死了上限：{hardcoded}"


# ==================== 上限对前端的出口 ====================
FRONTEND_SRC = Path(__file__).resolve().parents[2] / "frontend" / "src"


def _route(method: str, path: str):
    import app.main as main_module
    from fastapi.routing import APIRoute

    for r in _effective_routes(main_module.app):
        if isinstance(getattr(r, "original_route", r), APIRoute) and r.path == path and method in r.methods:
            return r
    return None


def _permissions_of(route) -> list[str]:
    found: list[str] = []
    stack = list(route.dependant.dependencies)
    while stack:
        dep = stack.pop()
        perm = getattr(dep.call, "required_permission", None)
        if perm:
            found.append(perm)
        stack.extend(dep.dependencies)
    return found


def test_upload_limits_endpoint_is_login_only():
    """上限必须有个出口给前端读，且**不能**接权限守卫。

    四个上传入口都只要求登录，消费这个值的也是同一批人；挂上 `user:manage`
    只会把真正要上传的人 403 掉——那比"提示不准"严重得多。
    """
    route = _route("GET", "/api/v1/system/upload-limits")
    assert route is not None, "缺少 GET /api/v1/system/upload-limits（前端无处可读上限）"
    assert _permissions_of(route) == [], (
        f"上传上限端点不该要权限：{_permissions_of(route)}"
    )


@pytest.mark.asyncio
async def test_upload_limits_endpoint_reports_the_configured_value(monkeypatch):
    """改配置，端点跟着变——证明它读的是唯一旋钮，而不是又抄了一份数。"""
    from app.api.v1 import system as system_api
    from app.config import settings

    monkeypatch.setattr(settings, "MAX_UPLOAD_SIZE_MB", 7, raising=False)
    out = await system_api.get_upload_limits(_=None)
    assert out.max_upload_size_mb == 7
    assert out.max_upload_size_bytes == 7 * 1024 * 1024


def test_frontend_does_not_hardcode_the_limit():
    """前端不许自己写死上限。

    这是"上限有两处"的另一半：后端调高上限时，写死的前端会把用户拦住——
    功能性错误，不只是提示不准（用户没法自查，只能以为"这文件不支持"）。
    """
    offenders = []
    for p in FRONTEND_SRC.rglob("*.ts*"):
        if re.search(r"MAX_UPLOAD_MB\s*=\s*\d+", p.read_text(encoding="utf-8")):
            offenders.append(str(p.relative_to(FRONTEND_SRC)))
    assert offenders == [], f"这些前端文件写死了上传上限：{offenders}（请用 useUploadLimits()）"


def test_frontend_actually_reads_the_limit_from_the_backend():
    """反向锁：前端必须真的去读那个端点。

    否则上面那条"没写死"可以靠**把校验整段删掉**达成——那就成了"不拦也不提示"，
    用户白传 200MB 才知道失败。
    """
    chat = (
        FRONTEND_SRC / "app" / "(main)" / "ai" / "chat" / "page.tsx"
    ).read_text(encoding="utf-8")
    assert "useUploadLimits" in chat, "AI 对话页没有从后端读上传上限（预检失效）"
    assert "max_upload_size_bytes" in chat, "AI 对话页读到了上限却没用于预检"

def _effective_routes(router):
    from types import SimpleNamespace
    router = getattr(router, "router", router)
    result = []
    for route in router.routes:
        if hasattr(route, "effective_route_contexts"):
            result.extend(
                SimpleNamespace(
                    path=context.path_format,
                    methods=context.methods,
                    dependant=context.dependant,
                    original_route=context.original_route,
                )
                for context in route.effective_route_contexts()
            )
        else:
            result.append(route)
    return result
