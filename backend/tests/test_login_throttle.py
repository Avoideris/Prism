"""登录失败限流与锁定。

没有这一层，`/auth/login` 就是一个可以无限次尝试的口令预言机——而本项目此前的
默认超管口令还是个公开的固定值。口令改成随机之后无限次尝试依然是问题：它把
"用户选了弱口令"从疏忽变成必然被找到。

四条同等重要，缺一条这个功能就是假的：

1. 到阈值要真的锁上，且回 429（不是 401，前端得能区分"密码错"和"被锁了"）。
2. **没到阈值不许锁**（第 4 次失败仍能用正确口令登录）。限流最常见的坏法是把
   正常用户挡在外面，这条正向对照比"锁上了"更容易回归。
3. 成功登录清零：否则一个人一周内偶尔打错 5 次密码就会被锁，且永远攒着。
4. 锁定是按 (username, ip) 而不是全局：一个账号被爆破不该把其他人一起锁死。

默认 `TRUST_PROXY_HEADERS=False`，所以 X-Forwarded-For 不许影响判定——它是请求方
随手就能伪造的头，认它等于每次换个假 IP 就能绕过限流。这里也钉住这一点。
"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1.auth import router as auth_router
from app.core import ratelimit
from app.core.exceptions import register_exception_handlers
from app.core.security import hash_password
from app.database import get_db

GOOD = "correct-horse-battery"
BAD = "wrong-on-purpose"


class _FakeUser:
    def __init__(self, username: str, password: str, active: bool = True):
        self.id = 1
        self.username = username
        self.hashed_password = hash_password(password)
        self.is_active = active
        self.is_superuser = True


class _FakeDb:
    """只需要 scalar(select(User).where(...))：不值得为这点事起一个真库。"""

    def __init__(self, user: _FakeUser | None):
        self._user = user

    async def scalar(self, _stmt):
        return self._user


@pytest.fixture
def client(monkeypatch):
    # 限流状态是模块级的，用例之间必须互不干扰
    ratelimit.reset_all()
    # 本机可能真跑着 redis：那会让用例走进跨进程分支，与被测逻辑无关且不稳定
    monkeypatch.setattr(ratelimit, "_redis_checked", True)
    monkeypatch.setattr(ratelimit, "_redis", None)

    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(auth_router, prefix="/api/v1")

    user = _FakeUser("alice", GOOD)
    app.dependency_overrides[get_db] = lambda: _FakeDb(user)
    with TestClient(app) as c:
        yield c
    ratelimit.reset_all()


def _login(c: TestClient, password: str, username: str = "alice", **kw):
    return c.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
        **kw,
    )


def test_correct_password_still_works(client):
    res = _login(client, GOOD)
    assert res.status_code == 200
    assert res.json()["access_token"]


def test_lockout_after_repeated_failures(client):
    for i in range(ratelimit.MAX_USER_FAILURES):
        res = _login(client, BAD)
        assert res.status_code == 401, f"第 {i + 1} 次失败应是 401，实际 {res.status_code}"

    res = _login(client, BAD)
    assert res.status_code == 429
    body = res.json()
    assert body["code"] == 429
    # 前端要能告诉用户还得等多久，光说"太频繁"等于让人反复重试
    assert "秒" in body["message"]


def test_lockout_also_rejects_the_correct_password(client):
    """锁定期间正确口令也进不去——否则爆破者猜中的那一次照样放行，锁就是装饰。"""
    for _ in range(ratelimit.MAX_USER_FAILURES):
        _login(client, BAD)
    assert _login(client, GOOD).status_code == 429


def test_below_threshold_never_locks(client):
    """正向对照：差一次到阈值时，正确口令必须照常登录。"""
    for _ in range(ratelimit.MAX_USER_FAILURES - 1):
        assert _login(client, BAD).status_code == 401
    res = _login(client, GOOD)
    assert res.status_code == 200, "没到阈值就锁人，正常用户会被挡在外面"


def test_success_resets_the_counter(client):
    """打错几次再登对就该清零，否则偶尔手滑会一路攒到锁定。"""
    for _ in range(ratelimit.MAX_USER_FAILURES - 1):
        _login(client, BAD)
    assert _login(client, GOOD).status_code == 200

    # 清零后重新用满配额都还不该锁
    for _ in range(ratelimit.MAX_USER_FAILURES - 1):
        assert _login(client, BAD).status_code == 401
    assert _login(client, GOOD).status_code == 200


def test_lockout_is_scoped_to_the_account(client):
    """alice 被锁不该连累 bob：账号维度的锁不能退化成全局开关。"""
    for _ in range(ratelimit.MAX_USER_FAILURES):
        _login(client, BAD)
    assert _login(client, BAD).status_code == 429
    # bob 在这个假库里不存在 → 401（而不是 429）
    assert _login(client, BAD, username="bob").status_code == 401


def test_forged_forwarded_for_cannot_dodge_the_lock(client):
    """默认不信代理头：每次换个假 IP 不该重置计数。"""
    for i in range(ratelimit.MAX_USER_FAILURES):
        res = _login(client, BAD, headers={"X-Forwarded-For": f"10.0.0.{i}"})
        assert res.status_code == 401
    res = _login(client, BAD, headers={"X-Forwarded-For": "10.0.0.250"})
    assert res.status_code == 429, "伪造 XFF 就能绕过限流，等于没有限流"


def test_disabled_account_also_counts(client, monkeypatch):
    """禁用账号的失败同样计数：口令已经猜对了，这条路不该更好走。"""
    app = client.app
    app.dependency_overrides[get_db] = lambda: _FakeDb(
        _FakeUser("alice", GOOD, active=False)
    )
    for _ in range(ratelimit.MAX_USER_FAILURES):
        assert _login(client, GOOD).status_code == 401
    assert _login(client, GOOD).status_code == 429


def test_ip_dimension_catches_username_spraying(client):
    """撞库：换用户名但同一个 IP，到 IP 阈值也要锁。"""
    for i in range(ratelimit.MAX_IP_FAILURES):
        res = _login(client, BAD, username=f"user{i}")
        assert res.status_code == 401, f"第 {i + 1} 次（user{i}）应是 401"
    res = _login(client, BAD, username="user999")
    assert res.status_code == 429


def test_ip_counter_is_not_cleared_by_a_lucky_hit(client):
    """撞库途中猜中一个账号不该重置整个 IP 的计数——那是个免费重置按钮。"""
    for i in range(ratelimit.MAX_IP_FAILURES - 1):
        _login(client, BAD, username=f"user{i}")
    assert _login(client, GOOD).status_code == 200  # 猜中 alice
    # IP 计数只差一次到阈值，再失败一次就该锁
    assert _login(client, BAD, username="userX").status_code == 401
    assert _login(client, BAD, username="userY").status_code == 429
