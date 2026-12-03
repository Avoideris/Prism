"""性能测试被测端指标采集。

服务器 CPU 须在被测端采集（如 node_exporter），平台自身测不到。此处提供可配置采集端点：
PerfPlan.metrics_url 指向返回 `{"cpu": <0~100>, ...}` 的接口，压测结束后拉取一次，
解析成功填入 `cpu_used`，否则保持 None 并如实标注。
"""
from __future__ import annotations

import socket
import time
from ipaddress import ip_address
from typing import Any

import httpx


def _blocked_metrics_address(host: str) -> bool:
    try:
        address = ip_address(host)
    except ValueError:
        return False
    address = getattr(address, "ipv4_mapped", None) or address
    return address.is_link_local or str(address) in {"100.100.100.200", "fd00:ec2::254", "fd20:ce::254"}


def validate_metrics_url(value: str | None) -> httpx.URL | None:
    if not value or not value.strip():
        return None
    value = value.strip()
    if len(value) > 512 or any(ord(char) <= 32 or ord(char) == 127 or char == "\\" for char in value):
        raise ValueError("指标 URL 格式无效")
    try:
        url = httpx.URL(value)
    except httpx.InvalidURL as exc:
        raise ValueError("指标 URL 格式无效") from exc
    host = url.raw_host.decode("ascii").lower().rstrip(".")
    if url.scheme not in {"http", "https"} or not host or url.userinfo or "%" in host:
        raise ValueError("指标 URL 必须是无内嵌凭据的 HTTP(S) 地址")
    if host in {"metadata", "metadata.google.internal", "instance-data", "instance-data.ec2.internal"} or _blocked_metrics_address(host):
        raise ValueError("指标 URL 不允许访问元数据或链路本地地址")
    return url


def collect_cpu(metrics_url: str | None, *, timeout: float = 3.0) -> float | None:
    """从被测端指标接口拉取 CPU 使用率。

    :return: 0~100 的 CPU 使用率；接口未配置 / 不可达 / 字段缺失时返回 None。
    """
    try:
        url = validate_metrics_url(metrics_url)
        if url is None:
            return None
        host = url.raw_host.decode("ascii")
        addresses = socket.getaddrinfo(host, url.port, type=socket.SOCK_STREAM)
        if not addresses or any(_blocked_metrics_address(info[4][0]) for info in addresses):
            return None
        pinned_url = url.copy_with(host=addresses[0][4][0])
        request = httpx.Request(
            "GET",
            pinned_url,
            headers={"Host": url.netloc.decode("ascii")},
            extensions={"sni_hostname": host},
        )
        with httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False) as client:
            resp = client.send(request)
        resp.raise_for_status()
        data: Any = resp.json()
    except Exception:  # noqa: BLE001
        return None
    if isinstance(data, dict):
        cpu = data.get("cpu")
        if isinstance(cpu, (int, float)):
            return round(float(cpu), 2)
    return None


# ==================== SSH 采集通道 ====================
# SSH 版本必须在**子进程/线程池**外小心使用吗？asyncssh 是纯 asyncio 库，
# 放 run_in_threadpool 里跑需要自己的事件循环——见 collect_cpu_ssh 的实现。
def _parse_typeperf(out: str) -> float | None:
    """typeperf CSV 末行取最后一个非空数值列（Windows 被测端的 CPU%）。

    真 typeperf 输出：首行表头 + 数据行，值带引号（`"12.345678"`）。模块级而不是
    _cpu_once 的闭包——解析规则要被单测直接钉住。
    """
    lines = [ln for ln in out.splitlines() if ln.strip()]
    # 从最后一行往前找（最后一条数据是最新采样）；CSV 引号内可能带逗号，从右往左找数字
    for line in reversed(lines):
        for cell in reversed(line.split(",")):
            v = cell.strip().strip('"')
            try:
                val = float(v)
            except ValueError:
                continue
            if 0 <= val <= 100:
                return round(val, 2)
            break  # 最右列就是目标值，非数字则该行无效
    return None


def collect_cpu_ssh(
    *,
    host: str,
    port: int = 22,
    username: str = "root",
    password: str | None = None,
    client_keys: list[str] | None = None,
    timeout: float = 8.0,
    duration: float | None = None,
    interval: float = 2.0,
    on_sample: Any = None,
    on_error: Any = None,
) -> float | None:
    """SSH 到被测服务器取 CPU 使用率（阻塞版，调用方放线程池）。

    :param client_keys: 私钥文件路径列表（传了则走密钥登录，password 可为空）。
    :param duration: 给了就进入**周期采样模式**——每 ``interval`` 秒采一次，
        共采 ``duration`` 秒，结果按时间轴经 ``on_sample(t_offset, cpu)`` 逐点回调
        （压测过程画 CPU 曲线用），返回最后一个采样值；None 则单次采样返回即收。
    :param on_sample: 周期采样模式的回调 ``(t_offset_sec, cpu_percent)``；抛异常只丢点。
    :param on_error: 失败原因回调 ``(reason)``——reason 是**分类摘要**（"连接超时"/"认证
        失败"/"连接被拒"/"命令失败"等，带异常尾行），供 cpu_source 写清楚"为什么拿不到"
        而不是只有四个字；只记最后一次。

    取数命令按可用性逐级回退（Linux 发行版差异）：
      1. `/proc/stat` 两次采样算差值（最准，无外部依赖）——两次采样间隔 0.3s；
      2. `top -bn1` 解析 idle 行；
      3. `uptime` 的 load average 不换算（没有核数就换算不了），不用。

    任何一步失败都返回 None 并**不抛出**（与 collect_cpu 同口径）：CPU 拿不到
    不该让压测本身失败，metrics.cpu_source 会如实写"SSH 不可达"之类的原因。
    """
    import asyncio

    def _parse_proc_stat(out: str) -> tuple[int, int] | None:
        # cpu  user nice system idle iowait irq softirq steal ...
        for line in out.splitlines():
            if line.startswith("cpu "):
                parts = line.split()
                idle = int(parts[4]) + int(parts[5])  # idle + iowait 视为空闲
                total = sum(int(x) for x in parts[1:])
                return (idle, total)
        return None

    def _connect_kwargs() -> dict:
        kw: dict[str, Any] = dict(
            port=port,
            username=username,
            known_hosts=None,  # 内网被测机 known_hosts 不可维护；取舍写在模型注释
            connect_timeout=timeout,
        )
        if client_keys:
            kw["client_keys"] = client_keys  # 密钥登录优先
        elif password:
            kw["password"] = password
        return kw

    async def _cpu_once(conn) -> float | None:
        """单次采样：优先 Linux /proc/stat 差值；失败回退 Windows typeperf。"""
        r1 = await conn.run("cat /proc/stat", timeout=timeout)
        if r1.exit_status == 0:
            snap1 = _parse_proc_stat(r1.stdout or "")
            if snap1 is not None:
                await asyncio.sleep(0.3)
                r2 = await conn.run("cat /proc/stat", timeout=timeout)
                if r2.exit_status == 0:
                    snap2 = _parse_proc_stat(r2.stdout or "")
                    if snap2 is not None:
                        idle_delta = snap2[0] - snap1[0]
                        total_delta = snap2[1] - snap1[1]
                        if total_delta > 0:
                            return round((1 - idle_delta / total_delta) * 100, 2)
        # Linux 路不通（Windows 被测端 / 命令被禁）：回退 Windows typeperf
        # 采样窗口 1s、CPU 计数器；输出 CSV 末行末列就是百分比
        rw = await conn.run(
            r'typeperf "\Processor(_Total)\% Processor Time" -sc 1 -si 1',
            timeout=timeout + 5,
        )
        if rw.exit_status != 0 or not rw.stdout:
            return None
        return _parse_typeperf(rw.stdout or "")

    def _classify(exc: Exception) -> str:
        """异常 → 人话摘要（cpu_source 用）。"""
        name = type(exc).__name__
        text = str(exc)
        if "TimeoutError" in name or "timed out" in text.lower():
            return "连接超时"
        if "PermissionDenied" in name or "auth" in text.lower():
            return "认证失败（账号/密码/密钥不对）"
        if "ConnectionRefused" in name or "refused" in text.lower():
            return "连接被拒（端口没开？）"
        if "getaddrinfo" in text.lower() or "NameOrService" in name:
            return "主机名解析失败"
        return f"{name}: {text[-80:]}"

    async def _run() -> float | None:
        import asyncssh

        try:
            async with asyncssh.connect(host, **_connect_kwargs()) as conn:
                if duration is None:
                    return await _cpu_once(conn)
                # 周期采样模式：整个压测期共用一条连接，每 interval 秒一个点
                last: float | None = None
                started = time.time()
                while time.time() - started < duration:
                    cpu = await _cpu_once(conn)
                    if cpu is not None and on_sample is not None:
                        try:
                            on_sample(round(time.time() - started, 1), cpu)
                        except Exception:  # noqa: BLE001  回调坏了只丢点
                            pass
                    if cpu is not None:
                        last = cpu
                    await asyncio.sleep(max(0.5, interval))
                return last
        except Exception as exc:  # noqa: BLE001  连不上/认证失败/命令失败都归 None
            if on_error is not None:
                try:
                    on_error(_classify(exc))
                except Exception:  # noqa: BLE001  回调坏了不炸采集
                    pass
            return None

    # 同步上下文里跑 async 库：自带独立循环，与外层 uvicorn 循环隔离
    try:
        loop = asyncio.new_event_loop()
        try:
            return loop.run_until_complete(_run())
        finally:
            loop.close()
    except Exception as exc:  # noqa: BLE001
        if on_error is not None:
            try:
                on_error(_classify(exc))
            except Exception:  # noqa: BLE001
                pass
        return None
