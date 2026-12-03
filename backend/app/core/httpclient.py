"""出网 HTTP 的统一环境判定。

回答一个问题：**这个地址该不该走系统代理**。两条规则：本机/内网网关一律直连，
外加 `PROXY_BYPASS_HOSTS` 点名的公网主机直连（见 `trust_env_for`）。

Windows 的系统代理设置（注册表 ProxyServer，Clash/v2ray 之类会写它）会被 httpx 通过
`trust_env=True` → `urllib.request.getproxies()` 读到，然后**连 127.0.0.1 也一起代走**。
标准库自己有 `proxy_bypass()` 会放过 localhost，httpx 却只认 `NO_PROXY` 环境变量，
于是在这台机器上：

    httpx.get("http://127.0.0.1:8799/v1/embeddings")   # 服务就在本机跑着
    → 502 Bad Gateway（代理 127.0.0.1:7897 报的，跟目标服务无关）

用户看到的是一句不指向任何东西的 502。而自建网关（Ollama / vLLM / one-api / LM Studio）
在本仓是一等场景 —— `_validated_remote_base` 明确放行私网与回环地址 —— 所以这条判定
必须放在所有出网调用的入口，而不是某一个端点里。

`app/api/v1/ai.py` 的模型探测早先单独修过一次（见那里的注释），本模块把判据抽出来共用，
免得下一个出网调用又踩一遍。
"""

from __future__ import annotations

import ipaddress
from functools import lru_cache
from urllib.parse import urlparse

from app.config import settings

_LOCAL_HOST_SUFFIXES = (".local", ".localhost", ".internal")


def host_of(base_url: str) -> str:
    """提取 base_url 的主机名（去掉 scheme/path），小写无端口——用于域名命中匹配。"""
    try:
        net = urlparse((base_url or "").strip())
    except ValueError:
        return ""
    # urlparse 对无 scheme 的 "api.x.com/v1" 会把 host 放进 path，兼容一下
    host = net.hostname or (net.path.split("/")[0] if net.path else "")
    return (host or "").lower()


def is_local_host(host: str) -> bool:
    """本机 / 内网地址？用于决定出网要不要绕开系统代理。"""
    if not host:
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host == "localhost" or host.endswith(_LOCAL_HOST_SUFFIXES)
    return ip.is_loopback or ip.is_private or ip.is_link_local

# 云厂商实例元数据端点：SSRF 的头号目标，一旦被指过去就能换取实例 IAM 凭证。
# 用户填的 base_url 永远不该指向这些地址 —— 自建网关（Ollama/vLLM/one-api）走
# 回环或私网，不占用 link-local，所以拦掉 link-local + 这几个已知主机名/IP
# 不会误伤「本地网关」这个一等场景。
_METADATA_HOSTNAMES = frozenset({"metadata.google.internal", "metadata"})
_METADATA_IPS = frozenset(
    {
        "169.254.169.254",  # AWS / Azure / GCP / OpenStack / DigitalOcean IMDS
        "100.100.100.200",  # 阿里云
        "fd00:ec2::254",  # AWS IMDSv6
    }
)


def is_metadata_host(host: str) -> bool:
    """是不是云实例元数据端点（应一律拒绝出网到这里）。"""
    h = (host or "").strip().lower()
    if not h:
        return False
    if h in _METADATA_HOSTNAMES:
        return True
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return False
    if str(ip) in _METADATA_IPS:
        return True
    # link-local（169.254.0.0/16、fe80::/10）：各家 IMDS 都落在这一段，
    # 而合法的本地/内网网关用的是回环或私网，不会用 link-local。
    return ip.is_link_local


@lru_cache(maxsize=8)
def _bypass_hosts(raw: str) -> frozenset[str]:
    """把 `PROXY_BYPASS_HOSTS` 的原始配置串解析成可比对的主机集合。

    条目怎么写都认：裸主机名（`api.x.com`）、完整地址（`https://api.x.com/v1`）、
    带端口（`api.x.com:8443`）统一归一到主机名。以点开头（`.x.com`）表示该域名的
    所有子域。宽进的理由：配错了不会报错、只会**静默不生效**，而这个开关存在的
    意义正是排掉一个没有错误文本指向的故障，再让它自己无声失效就白搭了。

    按原始串缓存（settings 是单例，串不变就只解析一次），出网调用每次都会问它。
    """
    out: set[str] = set()
    for item in (raw or "").replace(";", ",").split(","):
        entry = item.strip().lower()
        if not entry:
            continue
        if entry.startswith("."):  # 子域后缀形态，原样留着，比对时用 endswith
            out.add(entry)
            continue
        head, _, tail = entry.rpartition(":")
        if head and tail.isdigit() and "//" not in entry:
            entry = head  # 去掉尾部端口：host_of 会把 "a.com:443" 误读成 scheme
        out.add(host_of(entry) or entry)
    return frozenset(out)


def proxy_bypassed(host: str) -> bool:
    """该主机是否被 `PROXY_BYPASS_HOSTS` 点名要求直连。"""
    h = (host or "").lower()
    if not h:
        return False
    entries = _bypass_hosts(settings.PROXY_BYPASS_HOSTS)
    if h in entries:
        return True
    return any(e.startswith(".") and h.endswith(e) for e in entries)


def trust_env_for(base_url: str) -> bool:
    """该地址建不建议读环境里的代理设置。

    公网地址照旧读（用户配了代理通常就是为了访问它们）；本机/内网地址一律直连——
    OS 自己的 bypass 规则本来也说该直连，httpx 只是不认。

    第三种情形要人工声明：公网地址**被代理搞坏了**。系统代理把某个网关分流到不通
    的节点时，目标和代理都还活着，报出来的却只有 TLS/连接层的一句话，没有任何线索
    指向代理，因此给 `PROXY_BYPASS_HOSTS` 一个白名单让这些主机直连。
    """
    host = host_of(base_url)
    if is_local_host(host):
        return False
    return not proxy_bypassed(host)
