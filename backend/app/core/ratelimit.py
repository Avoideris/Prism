"""登录失败限流与锁定。

没有这一层时 /auth/login 是可无限尝试的口令预言机，弱口令必然被找到。

两个维度同时生效：
- (username, ip)：单账号定点爆破。5 次失败锁 15 分钟。
- ip：一个来源横扫多个用户名（撞库）。5 分钟内 20 次失败锁 15 分钟。

状态存哪儿：进程内为主，Redis 可用时自动升级。只写 Redis 不行（默认部署不启动 redis，限流会静默失效）；
只写进程内则多 worker 下各算一份（阈值放大 N 倍），故 Redis 在时用它做跨进程真值。探测/回退照抄
services/exec_stream.py：ping 失败即恒定回退不重试。
时间源用 time.monotonic()：time.time() 会被 NTP/改钟往回拨，把记录变成未来时间戳、锁定窗口凭空延长。
"""
from __future__ import annotations

import time
from collections import defaultdict, deque
from typing import Any

from app.config import settings

# 单账号定点爆破：连续失败次数上限
MAX_USER_FAILURES = 5
# 单 IP 撞库：滑动窗口内失败次数上限
MAX_IP_FAILURES = 20
# IP 维度的滑动窗口长度（秒）
IP_WINDOW_SECONDS = 5 * 60
# 触发后的锁定时长（秒）
LOCKOUT_SECONDS = 15 * 60

# 进程内状态。键是 "u:<username>|<ip>" 或 "i:<ip>"，值是失败时刻的 monotonic 秒。
# 用 deque 而不是 list：滑窗淘汰只发生在左端，popleft 是 O(1)。
_failures: dict[str, deque[float]] = defaultdict(deque)
# 锁定到期时刻（monotonic 秒）
_locked_until: dict[str, float] = {}

_redis: Any = None
_redis_checked = False


async def _get_redis() -> Any:
    """惰性获取 redis.asyncio 客户端；不可达返回 None 且不再重试。"""
    global _redis, _redis_checked
    if _redis_checked:
        return _redis
    _redis_checked = True
    url = getattr(settings, "REDIS_URL", "") or ""
    if not url:
        return None
    try:
        import redis.asyncio as aioredis  # noqa: WPS433

        client = aioredis.from_url(url, decode_responses=True)
        await client.ping()
        _redis = client
    except Exception:  # noqa: BLE001
        # Redis 不可达：回退进程内，不阻断登录
        _redis = None
    return _redis


def client_ip(request: Any) -> str:
    """取客户端 IP。

    默认不信任何代理头（X-Forwarded-For 可伪造，信任等于放开限流），仅当 TRUST_PROXY_HEADERS
    声明前面有会重写该头的反代时才读。注意默认 compose 下 peer IP 恒为前端容器，
    此时 IP 维度退化成"整个前端一个桶"，真正起作用的是 username 维度。
    """
    if getattr(settings, "TRUST_PROXY_HEADERS", False):
        xff = (request.headers.get("x-forwarded-for") or "").strip()
        if xff:
            # 链首是最初的客户端；其余是途经的各级代理
            return xff.split(",")[0].strip()
        real = (request.headers.get("x-real-ip") or "").strip()
        if real:
            return real
    client = getattr(request, "client", None)
    return getattr(client, "host", None) or "unknown"


def _user_key(username: str, ip: str) -> str:
    return f"u:{username.lower()}|{ip}"


def _ip_key(ip: str) -> str:
    return f"i:{ip}"


def _prune(key: str, now: float, window: float) -> deque[float]:
    marks = _failures[key]
    cutoff = now - window
    while marks and marks[0] < cutoff:
        marks.popleft()
    return marks


def _retry_after(key: str, now: float) -> int | None:
    """该键还剩多少秒解锁；未锁定返回 None。"""
    until = _locked_until.get(key)
    if until is None:
        return None
    if until <= now:
        # 到期即清理，别让字典无限长
        del _locked_until[key]
        _failures.pop(key, None)
        return None
    return max(1, int(until - now + 0.5))


async def check_login_allowed(username: str, ip: str) -> int | None:
    """登录前检查。返回 None 表示放行，否则返回还需等待的秒数。"""
    now = time.monotonic()
    redis = await _get_redis()
    for key in (_user_key(username, ip), _ip_key(ip)):
        if redis is not None:
            ttl = await redis.ttl(f"prism:lockout:{key}")
            if ttl and ttl > 0:
                return int(ttl)
        wait = _retry_after(key, now)
        if wait is not None:
            return wait
    return None



async def _redis_count(redis: Any, key: str, window: int) -> int:
    """在 Redis 上累计一次失败并返回当前计数；出错返回 0（Redis 掉线不该让登录 500，进程内计数已生效）。"""
    try:
        rkey = f"prism:fail:{key}"
        count = int(await redis.incr(rkey))
        if count == 1:
            await redis.expire(rkey, window)
        return count
    except Exception:  # noqa: BLE001
        return 0


async def _redis_lock(redis: Any, key: str) -> None:
    try:
        await redis.setex(f"prism:lockout:{key}", LOCKOUT_SECONDS, "1")
        await redis.delete(f"prism:fail:{key}")
    except Exception:  # noqa: BLE001
        pass


async def record_failure(username: str, ip: str) -> None:
    """记一次登录失败，必要时上锁。"""
    now = time.monotonic()
    redis = await _get_redis()

    for key, limit, window in (
        # 单账号维度不设滑窗：连续 5 次就锁（放慢爆破不换豁免）；成功登录会清零，正常用户不受影响。
        (_user_key(username, ip), MAX_USER_FAILURES, LOCKOUT_SECONDS),
        (_ip_key(ip), MAX_IP_FAILURES, IP_WINDOW_SECONDS),
    ):
        marks = _failures[key]
        if key.startswith("i:"):
            _prune(key, now, IP_WINDOW_SECONDS)
        marks.append(now)
        # 取两者较大值：单 worker 时 Redis 那份等于本地，多 worker 时它才是真值。
        count = len(marks)
        if redis is not None:
            count = max(count, await _redis_count(redis, key, window))
        if count >= limit:
            _locked_until[key] = now + LOCKOUT_SECONDS
            marks.clear()
            if redis is not None:
                await _redis_lock(redis, key)


async def record_success(username: str, ip: str) -> None:
    """登录成功：清掉该账号的失败计数。

    不清 IP 维度：撞库时一次猜中就清零整个 IP，等于给攻击者一个免费重置按钮。
    """
    key = _user_key(username, ip)
    _failures.pop(key, None)
    _locked_until.pop(key, None)
    redis = await _get_redis()
    if redis is not None:
        try:
            await redis.delete(f"prism:fail:{key}", f"prism:lockout:{key}")
        except Exception:  # noqa: BLE001
            pass


def reset_all() -> None:
    """清空全部状态。仅供测试使用。"""
    global _redis, _redis_checked
    _failures.clear()
    _locked_until.clear()
    _redis = None
    _redis_checked = False
