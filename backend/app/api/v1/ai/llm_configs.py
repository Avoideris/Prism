"""大模型供应商/配置：预设反查、远端探针、CRUD、排序、置默认、模型发现、cc-switch 导入。"""
import os
import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from urllib.parse import urlparse
import httpx
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.v1.auth import require_permission
from app.core.exceptions import BadRequestError, NotFoundError
from app.core.httpclient import host_of, is_local_host, is_metadata_host
from app.database import get_db
from app.models.ai import LLMConfig
from app.models.system import User
from app.services.ccswitch_import import SUPPORTED_APP_TYPES as _CCS_APP_TYPES, mask_key as _mask_key, parse_legacy_json as _parse_ccswitch_json, parse_rows as _parse_ccswitch_rows
from app.services.llm_credentials import has_api_key, read_api_key, store_api_key
from app.services.llm_presets import LLM_PROVIDER_PRESETS, PRESETS_BY_VALUE as _PRESETS_BY_VALUE, preset_for
router = APIRouter()
# ==================== 供应商预设 ====================
# 预设数据与取预设的纯函数已下沉到 app/services/llm_presets.py，避免 services 反向 import 路由成环。
# custom（兜底预设）是通用形态（bearer + chat/completions），反查时一律视为"没给出有效线索"。
_GENERIC_AUTH_HEADER = _PRESETS_BY_VALUE["custom"]["auth_header"]
_GENERIC_API_FORMAT = _PRESETS_BY_VALUE["custom"]["api_format"]

# 参与反查的候选集：排除 custom（兜底）与 matchable=False（地址由用户自己给、无指纹）的预设，
# 后者放进来只会削弱已有唯一匹配
_MATCH_CANDIDATES = [
    p for p in LLM_PROVIDER_PRESETS if p["value"] != "custom" and p.get("matchable", True)
]


def _host_of(base_url: str) -> str:
    """提取 base_url 的主机名。判据已抽到 app/core/httpclient.py 与出网代理判定共用。"""
    return host_of(base_url)


def match_provider_by_input(
    base_url: str = "",
    api_key: str = "",
    auth_header: str = "",
    api_format: str = "",
) -> dict:
    """按用户输入反查供应商预设（§3.1 新能力）。

    优先级：base_url 域名 → api_key 前缀指纹 → auth_header+api_format 联合 → 单标识唯一命中 → OpenAI 兼容兜底。
    返回预设副本并附 matched_by。api_key 只读前缀、不回显、不外发。
    """
    bh = _host_of(base_url)
    ah = (auth_header or "").strip().lower()
    af = (api_format or "").strip().lower()

    # 1) base_url 域名命中
    if bh:
        for p in _MATCH_CANDIDATES:
            ph = _host_of(p["base_url"])
            # bh.endswith("."+ph)：用户填子域、预设是父域；ph.endswith("."+bh)：反过来，
            # 但要求 bh 至少带一个点（是真实域名而非裸 TLD），否则 "com" 会命中 api.openai.com。
            if ph and (
                bh == ph
                or bh.endswith("." + ph)
                or ("." in bh and ph.endswith("." + bh))
            ):
                out = dict(p)
                out["matched_by"] = "base_url"
                return out

    # 2) api_key 前缀指纹：只认形态足够独特、不会误伤其它供应商的前缀
    if (api_key or "").strip().lower().startswith("sk-ant-"):
        out = dict(_PRESETS_BY_VALUE["claude"])
        out["matched_by"] = "api_key"
        return out

    # 3) auth_header + api_format 联合命中（都是通用形态时不算线索，否则会把自建网关误判成官方）
    if ah and af and not (ah == _GENERIC_AUTH_HEADER and af == _GENERIC_API_FORMAT):
        for p in _MATCH_CANDIDATES:
            if p["auth_header"] == ah and p["api_format"] == af:
                out = dict(p)
                out["matched_by"] = "auth+format"
                return out

    # 4) 单标识唯一命中
    if ah and ah != _GENERIC_AUTH_HEADER:  # bearer 太通用，不单独用它命中
        hits = [p for p in _MATCH_CANDIDATES if p["auth_header"] == ah]
        if len(hits) == 1:
            out = dict(hits[0])
            out["matched_by"] = "auth_header"
            return out
    if af and af != _GENERIC_API_FORMAT:  # chat/completions 太通用，不单独命中
        hits = [p for p in _MATCH_CANDIDATES if p["api_format"] == af]
        if len(hits) == 1:
            out = dict(hits[0])
            out["matched_by"] = "api_format"
            return out

    # 5) 兜底：OpenAI 兼容通用形态
    fallback = dict(_PRESETS_BY_VALUE["custom"])
    fallback["value"] = "custom"
    fallback["matched_by"] = "fallback"
    return fallback


class ProviderMatchIn(BaseModel):
    base_url: str = ""
    api_key: str = ""  # 仅读前缀指纹（sk-ant- → Anthropic），不回显、不外发
    auth_header: str = ""  # "bearer" / "x-api-key"
    api_format: str = ""  # "chat/completions" / "v1/messages"


# ==================== 大模型配置 ====================
class LLMConfigBaseIn(BaseModel):
    name: str
    provider: str  # openai / claude / deepseek
    model: str
    base_url: str
    user_agent: str | None = None
    enabled: bool = True
    is_default: bool = False
    # 故障转移优先级：小的先试。老前端不传时保持 100，行为与加字段前一致。
    priority: int = 100
    # 单轮生成上限。None = 未配置：Anthropic 调用层仍发 2048，OpenAI 兼容不传该字段。
    max_tokens: int | None = Field(default=None, ge=1, le=200000)
    # 计价单价（每 100 万 token 的金额，货币无关数字）。None = 没配价，用量统计费用算 0。
    price_input: float | None = Field(default=None, ge=0)
    price_output: float | None = Field(default=None, ge=0)


class LLMConfigCreateIn(LLMConfigBaseIn):
    api_key: str = ""

class LLMConfigUpdateIn(LLMConfigBaseIn):
    api_key: str | None = None


def _viewer_permissions(user: User) -> set[str]:
    """用户所绑角色的权限点并集（逗号分隔串），供出参与写守卫对齐。"""
    owned: set[str] = set()
    for role in getattr(user, "roles", None) or []:
        for p in (role.permissions or "").split(","):
            p = p.strip()
            if p:
                owned.add(p)
    return owned


def _to_llm_out(
    c: LLMConfig, *, viewer: User | None = None, creator_name: str | None = None
) -> dict:
    """序列化配置。viewer 给了就按归属脱敏：非 admin 且非创建人的行 base_url 置 None。

    `creator_name` 由调用方查好传入（列表批量查、单条直查），避免这里逐行回表。
    """
    is_admin = viewer is not None and bool(getattr(viewer, "is_superuser", False))
    owner_id = getattr(c, "created_by", None)
    # 写接口要 llm:manage（已断 ai:manage 兼容别名）：没有这个点的人即便碰上系统配置
    # （created_by=NULL）也改不动。出参必须与守卫对齐，否则前端会渲染一个点了必然 403 的按钮。
    holds_llm_manage = viewer is not None and (
        is_admin or bool({"llm:manage"} & _viewer_permissions(viewer))
    )
    can_see_url = viewer is None or is_admin or owner_id is None or owner_id == viewer.id
    can_manage = viewer is None or is_admin or owner_id in (None, viewer.id)
    return {
        "id": c.id,
        "name": c.name,
        "provider": c.provider,
        "model": c.model,
        # 归属脱敏：系统配置（created_by=NULL）与本人配置可见；他人配置对普通用户隐藏地址
        "base_url": c.base_url if can_see_url else None,
        "user_agent": c.user_agent if can_see_url else None,
        "enabled": c.enabled,
        "is_default": c.is_default,
        "priority": c.priority if c.priority is not None else 100,
        "has_key": has_api_key(c.api_key),
        "source": c.source,
        "max_tokens": c.max_tokens,
        "price_input": c.price_input,
        "price_output": c.price_output,
        "created_by": owner_id,
        "created_by_name": creator_name,
        # editable＝写接口守卫的镜像（归属 + llm:manage），前端据此禁用编辑/删除按钮；
        # can_manage 保持旧语义（只读归属维度）不删，避免任何存量消费者行为改变。
        "editable": viewer is None or (can_manage and holds_llm_manage),
        "can_manage": can_manage,
    }


async def _creator_name(db: AsyncSession, user_id: int | None) -> str | None:
    """created_by → 用户名；系统配置（None）返回 None。单条出参用它。"""
    if user_id is None:
        return None
    row = await db.get(User, user_id)
    return row.username if row else None


class LLMRemoteProbeIn(BaseModel):
    config_id: int | None = None
    provider: str = "custom"
    base_url: str
    api_key: str | None = None
    user_agent: str | None = None



# ==================== 自动检测（参考 pi-model-sync 的 fetch_models 思路） ====================

def _auto_detect_endpoints(base_url: str) -> list[str]:
    """从 base_url 推导所有值得一试的 /models 端点（pi-model-sync list_endpoints 同思路）。"""
    import re as _re

    base = base_url.strip().rstrip("/")
    out: list[str] = []
    m = _re.search(r"/v\d+(?:beta)?$", base, flags=_re.IGNORECASE)
    if m:
        out.append(f"{base}/models")
        # 已带版本号的再试一次「补 /v1」的变体（oneapi 常见 /v1/models）
        out.append(f"{base[: m.start()]}/v1/models")
    else:
        out.append(f"{base}/v1/models")
        out.append(f"{base}/models")
    # 去重保序
    seen: set[str] = set()
    uniq = [u for u in out if not (u in seen or seen.add(u))]
    return uniq


def _auto_detect_header_variants(api_key: str, user_agent: str) -> list[tuple[str, dict]]:
    """鉴权头候选：Bearer（OpenAI 兼容系）→ x-api-key+version（Anthropic 系）→ 双头并上。

    无 Key 时只发裸头——很多网关 /models 不设防，照样能探出形态。
    """
    base = {"Accept": "application/json", "User-Agent": user_agent}
    variants: list[tuple[str, dict]] = []
    if api_key:
        variants.append(("bearer", {**base, "Authorization": f"Bearer {api_key}"}))
        variants.append(
            ("x-api-key", {**base, "x-api-key": api_key, "anthropic-version": "2023-06-01"})
        )
    else:
        variants.append(("anonymous", dict(base)))
    return variants


def _guess_provider_from_probe(
    endpoint: str, auth_style: str, models: list[str], base_url: str
) -> tuple[str, str]:
    """从探测结果反推供应商 value + 依据（pi-model-sync guess_api_type 同思路）。

    判据按可靠性排：命中端点域名（预设表内）> 认出的鉴权头 > 模型名指纹（claude 系）。
    都不中就回 custom（OpenAI 兼容网关兜底）。
    """
    # 1) 地址命中预设（直接复用既有反查：它已处理子域/父域两种方向）
    by_url = match_provider_by_input(base_url=base_url)
    if by_url.get("matched_by") == "base_url":
        return by_url["value"], "base_url"
    # 2) 模型名指纹：模型列表里有 claude 系且 x-api-key 通了 → Anthropic 形态
    joined = " ".join(models).lower()
    has_claude = "claude" in joined
    if has_claude and auth_style == "x-api-key":
        return "claude_compatible", "models+auth"
    if has_claude:
        return "claude_compatible", "models"
    # 3) x-api-key 通而 bearer 不通 → Anthropic 兼容网关
    if auth_style == "x-api-key":
        return "claude_compatible", "auth_style"
    # 4) OpenAI 兼容网关兜底
    return "custom", "endpoint"

def _validated_remote_base(base_url: str) -> str:
    value = base_url.strip().rstrip("/")
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise BadRequestError("API 地址必须是有效的 http/https URL")
    # 云实例元数据端点（169.254.169.254 等）绝不放行：SSRF 头号目标，能换取实例 IAM 凭证
    if is_metadata_host(parsed.hostname or ""):
        raise BadRequestError("API 地址不能指向云实例元数据端点")
    return value


def _clean_user_agent(value: str | None) -> str | None:
    cleaned = (value or "").strip()
    if "\r" in cleaned or "\n" in cleaned:
        raise BadRequestError("User-Agent 不能包含换行符")
    return cleaned or None


_DEFAULT_PORTS = {"http": 80, "https": 443}


def _origin_of(url: str) -> tuple[str, str, int] | None:
    """(scheme, host, port) 三元组；端口按 scheme 补默认值，便于同源比较。"""
    try:
        p = urlparse((url or "").strip())
    except ValueError:
        return None
    host = (p.hostname or "").lower()
    if p.scheme not in _DEFAULT_PORTS or not host:
        return None
    try:
        port = p.port or _DEFAULT_PORTS[p.scheme]
    except ValueError:  # 端口写成非数字
        return None
    return p.scheme, host, port


def _same_remote_origin(candidate: str, stored: str) -> bool:
    """探测目标是否就是这条配置自己的地址（主机与端口必须完全一致）。

    路径可不同；scheme 只放行 http→https 升级（两侧都在默认端口），反向降级绝不放行以免 Key 明文外发。
    """
    a, b = _origin_of(candidate), _origin_of(stored)
    if not a or not b:
        return False
    if a[1] != b[1]:  # 主机不同（含子域、同名后缀域）一律不算同源
        return False
    if a[0] == b[0]:
        return a[2] == b[2]
    return (a[0], a[2], b[0], b[2]) == ("https", 443, "http", 80)


async def _remote_probe_values(
    data: LLMRemoteProbeIn, db: AsyncSession
) -> tuple[str, str, str, str]:
    cfg = await db.get(LLMConfig, data.config_id) if data.config_id else None
    if data.config_id and not cfg:
        raise NotFoundError("配置不存在")

    base_url = _validated_remote_base(data.base_url or (cfg.base_url if cfg else ""))
    requested_key = (data.api_key or "").strip()
    api_key = requested_key or read_api_key(cfg.api_key if cfg else "")
    provider = (data.provider or (cfg.provider if cfg else "custom")).strip().lower()
    if not api_key and preset_for(provider).get("requires_key", True):
        raise BadRequestError("API Key 不能为空")
    # 复用库里已存 Key 时只允许探测这条配置自己的地址：不锁同源会被人探到自己的收集端点。想换地址探测就自己带 Key。
    if api_key and not requested_key and not _same_remote_origin(base_url, cfg.base_url if cfg else ""):
        raise BadRequestError(
            "使用已保存的 API Key 时只能探测该配置自身的 API 地址；换成其他地址请一并填写 API Key"
        )
    user_agent = _clean_user_agent(
        data.user_agent or (cfg.user_agent if cfg else None)
    ) or "Prism/1.0"
    return base_url, api_key, provider, user_agent


def _remote_probe_headers(provider: str, api_key: str, user_agent: str) -> dict:
    headers = {"Accept": "application/json", "User-Agent": user_agent}
    if not api_key:
        return headers
    protocol = _PRESETS_BY_VALUE.get(provider, {}).get("protocol", "openai")
    if protocol == "anthropic":
        headers["x-api-key"] = api_key
        headers["anthropic-version"] = "2023-06-01"
    else:
        headers["Authorization"] = f"Bearer {api_key}"
    return headers


def _probe_header_variants(
    provider: str, api_key: str, user_agent: str
) -> list[tuple[str, dict]]:
    """探测用的认证头候选：先按供应商预设那种，认证被拒时再退到另一种。

    中转网关"看起来像谁"与"认哪种头"经常不一致：one-hub 这类网关同时暴露
    `/v1/messages` 与 `/v1/chat/completions`，但只认 `Authorization: Bearer`，
    收到 `x-api-key` 回的是 **401「无效的令牌」**。只试预设那一种时，用户看到的是
    "令牌无效"—— 于是去反复换 Key，而真因是「认证字段」选成了 x-api-key。
    多试一次另一种头，就能把真因从"Key 错"纠正成"形态选错"，并在 `auth_hint` 里说清。

    只在**认证类失败**（401/403）后才退，其它错误照原样报：形态没问题时多打一枪
    只会把同一个错误报两遍，反而更难读。
    """
    primary = _remote_probe_headers(provider, api_key, user_agent)
    if not api_key:
        return [("none", primary)]
    if "x-api-key" in primary:
        alt = {
            "Accept": "application/json",
            "User-Agent": user_agent,
            "Authorization": f"Bearer {api_key}",
        }
        return [("x-api-key", primary), ("bearer", alt)]
    alt = {
        "Accept": "application/json",
        "User-Agent": user_agent,
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
    }
    return [("bearer", primary), ("x-api-key", alt)]


def _is_auth_failure(message: str) -> bool:
    """探测失败的原因是不是"认证被拒"——只有这类才值得换认证头再试一次。"""
    return "HTTP 401" in message or "HTTP 403" in message


_MAX_PROBE_REDIRECTS = 3

# 保留私名转发：tests/test_probe_key_leak.py 从本模块导它，且判据现在与所有出网调用共用
_is_local_host = is_local_host


async def _probe_get(
    client: httpx.AsyncClient, url: str, headers: dict
) -> httpx.Response:
    """带 Key 的 GET：跳转自己跟，且不许跨源跳。

    httpx 自动跟跳转时只剥 Authorization，不认 x-api-key，远端一个 302 就能把 Key 带去别的域名。这里自己跟：同源跳转正常跟，跨源停下报错。
    """
    current = url
    for _ in range(_MAX_PROBE_REDIRECTS + 1):
        response = await client.get(current, headers=headers)
        target = str(response.next_request.url) if response.next_request else ""
        if not target:
            return response
        if not _same_remote_origin(target, current):
            raise BadRequestError(
                f"远端接口跳转到了其它站点（{urlparse(target).netloc or target}），"
                "已中止以免 API Key 外发"
            )
        current = target
    raise BadRequestError("远端接口跳转次数过多")


async def _get_first_remote_json(
    urls: list[str], headers: dict
) -> tuple[str, object]:
    failures: list[str] = []
    # 本机/内网网关直连、不走系统代理：Windows 系统代理会把 127.0.0.1 也代走，httpx 又不认 OS 的 proxy_bypass，只会看到莫名 502
    direct = _is_local_host(_host_of(next((u for u in urls if u), "")))
    async with httpx.AsyncClient(
        timeout=20, follow_redirects=False, trust_env=not direct
    ) as client:
        for url in dict.fromkeys(url for url in urls if url):
            try:
                response = await _probe_get(client, url, headers)
            except httpx.RequestError as exc:
                failures.append(f"{url}: {type(exc).__name__}")
                continue
            if response.status_code in {404, 405}:
                failures.append(f"{url}: HTTP {response.status_code}")
                continue
            if not response.is_success:
                detail = response.text[:300].strip()
                raise BadRequestError(
                    f"远端接口请求失败：HTTP {response.status_code}"
                    + (f"，{detail}" if detail else "")
                )
            try:
                return url, response.json()
            except ValueError:
                # 网关根路径 /models 常是 HTML 首页（200），不能在这里打断；继续试 /v1/models。
                failures.append(f"{url}: 未返回 JSON")
                continue
    raise BadRequestError(
        "远端 API 未提供兼容接口" + (f"（{'；'.join(failures)}）" if failures else "")
    )


def _extract_remote_models(payload: object) -> list[str]:
    items: object = payload
    if isinstance(payload, dict):
        items = (
            payload.get("data")
            or payload.get("models")
            or payload.get("result")
            or []
        )
    if isinstance(items, dict):
        items = items.get("data") or items.get("models") or list(items.values())
    if not isinstance(items, list):
        return []

    model_ids: list[str] = []
    for item in items:
        if isinstance(item, str):
            model_id = item
        elif isinstance(item, dict):
            model_id = item.get("id") or item.get("model") or item.get("name")
        else:
            model_id = None
        if isinstance(model_id, str) and model_id.strip():
            model_ids.append(model_id.strip())
    return sorted(dict.fromkeys(model_ids), key=str.lower)


@router.get("/llm-providers")
async def list_llm_providers(_: User = Depends(require_permission("llm:manage"))):
    """可选供应商预设：前端下拉选项 + 默认 base_url / 模型示例 / 是否必填 key。

    新增 OpenAI 兼容供应商只需改 LLM_PROVIDER_PRESETS，前端自动跟随。
    """
    return {"code": 200, "message": "success", "data": LLM_PROVIDER_PRESETS}


# ==================== 自动获取模型单价（LiteLLM 价格表） ====================
# LiteLLM 社区维护的开源价格表：4000+ 模型的 input/output 每 token 价（美元）。
# GitHub raw 在本服务器被重置连接，走 jsdelivr CDN 镜像（实测可达）。
_PRICE_TABLE_URL = (
    "https://cdn.jsdelivr.net/gh/BerriAI/litellm@main/model_prices_and_context_window.json"
)
# 进程内缓存：{"at": 时间戳, "data": {model: {...}}}。24h 内不重复拉（价格变动很慢）。
_price_cache: dict = {"at": 0.0, "data": None}
_PRICE_TTL_SECONDS = 24 * 3600


async def _load_price_table() -> dict:
    """拉取并缓存 LiteLLM 价格表。拉取失败时若有旧缓存就用旧的，否则抛。"""
    import time as _time

    now = _time.time()
    if _price_cache["data"] is not None and now - _price_cache["at"] < _PRICE_TTL_SECONDS:
        return _price_cache["data"]
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=True) as client:
            resp = await client.get(_PRICE_TABLE_URL)
            resp.raise_for_status()
            data = resp.json()
        if not isinstance(data, dict):
            raise BadRequestError("价格表格式异常")
        _price_cache["data"] = data
        _price_cache["at"] = now
        return data
    except Exception as exc:  # noqa: BLE001
        if _price_cache["data"] is not None:
            return _price_cache["data"]  # 网络抖动时退回旧缓存，别让功能完全不可用
        raise BadRequestError(f"获取价格表失败：{exc}")


def _match_price_entry(table: dict, model: str) -> tuple[str | None, dict | None]:
    """按模型名在价格表里多策略匹配，返回 (命中键, 条目)。

    1) 精确命中；2) 带/不带 provider 前缀互找（deepseek-chat ↔ deepseek/deepseek-chat）；
    3) 大小写不敏感的后缀/子串兜底。都不中返回 (None, None)。
    """
    name = (model or "").strip()
    if not name:
        return None, None
    if name in table:
        return name, table[name]
    # 去掉或补上 provider 前缀再找
    bare = name.split("/", 1)[1] if "/" in name else name
    if bare in table:
        return bare, table[bare]
    for key in table:
        if "/" in key and key.split("/", 1)[1] == bare:
            return key, table[key]
    # 大小写不敏感兜底：键的末段等于模型名
    low = name.lower()
    for key in table:
        tail = key.split("/", 1)[1] if "/" in key else key
        if tail.lower() == low:
            return key, table[key]
    return None, None


@router.get("/llm-configs/resolve-price")
async def resolve_model_price(
    model: str,
    _: User = Depends(require_permission("llm:manage")),
):
    """按模型名从 LiteLLM 价格表查单价，换算成「每 100 万 token 美元」返回。

    匹配不到返回 found=false + 提示；前端据此填入输入/输出单价两格或提示手填。
    """
    model = (model or "").strip()
    if not model:
        raise BadRequestError("请先填模型名再获取单价")
    table = await _load_price_table()
    matched_key, entry = _match_price_entry(table, model)
    if not entry:
        return {
            "code": 200,
            "message": "未在价格表里找到该模型，请手动填写单价",
            "data": {"found": False, "matched": None, "price_input": None, "price_output": None},
        }
    # LiteLLM 的 *_cost_per_token 是「每 token 美元」；×1e6 得「每 100 万 token 美元」。
    in_per_token = entry.get("input_cost_per_token")
    out_per_token = entry.get("output_cost_per_token")
    price_input = round(float(in_per_token) * 1_000_000, 6) if isinstance(in_per_token, (int, float)) else None
    price_output = round(float(out_per_token) * 1_000_000, 6) if isinstance(out_per_token, (int, float)) else None
    return {
        "code": 200,
        "message": "success",
        "data": {
            "found": price_input is not None or price_output is not None,
            "matched": matched_key,
            "price_input": price_input,
            "price_output": price_output,
        },
    }


@router.post("/llm-configs/auto-detect")
async def auto_detect_provider(
    data: LLMRemoteProbeIn,
    _: User = Depends(require_permission("llm:manage")),
    db: AsyncSession = Depends(get_db),
):
    """一键自动检测：多端点 × 多鉴权头轮试，探通后反推供应商并带回模型列表。

    参考 pi-model-sync 的 fetch_models：用户只填 base_url（可带 Key），后端轮试
    `/v1/models`、`/models` × Bearer、x-api-key，谁先 200 谁说了算；再按
    域名/鉴权头/模型名指纹反推供应商（matched_by 说明依据），前端一键套用。
    """
    base_url, api_key, _provider, user_agent = await _remote_probe_values(data, db)
    endpoints = _auto_detect_endpoints(base_url)
    variants = _auto_detect_header_variants(api_key, user_agent)

    errors: list[str] = []
    direct = _is_local_host(_host_of(base_url))
    async with httpx.AsyncClient(timeout=15, follow_redirects=False, trust_env=not direct) as client:
        for style_label, headers in variants:
            for url in endpoints:
                try:
                    response = await _probe_get(client, url, headers)
                except httpx.RequestError as exc:
                    errors.append(f"{url} [{style_label}] {type(exc).__name__}")
                    continue
                except BadRequestError as exc:
                    errors.append(f"{url} [{style_label}] {exc.message}")
                    continue
                if response.status_code != 200:
                    errors.append(f"{url} [{style_label}] HTTP {response.status_code}")
                    continue
                try:
                    payload = response.json()
                except Exception:  # noqa: BLE001
                    errors.append(f"{url} [{style_label}] 响应不是 JSON")
                    continue
                models = _extract_remote_models(payload)
                if not models:
                    errors.append(f"{url} [{style_label}] 模型列表为空")
                    continue
                provider_value, matched_by = _guess_provider_from_probe(url, style_label, models, base_url)
                preset = _PRESETS_BY_VALUE.get(provider_value, {})
                return {
                    "code": 200,
                    "message": "检测成功",
                    "data": {
                        "provider": provider_value,
                        "provider_label": preset.get("label", provider_value),
                        "matched_by": matched_by,
                        "auth_style": style_label,
                        "endpoint": url,
                        "models": models[:200],
                        "probe_errors": errors[-5:],
                    },
                }
    raise BadRequestError("自动检测失败，所有端点都没探通：" + "；".join(errors[-5:]))

@router.post("/llm-providers/match")
async def match_provider(
    data: ProviderMatchIn, _: User = Depends(require_permission("llm:manage"))
):
    """按用户输入反查供应商预设（§3.1 新能力）。

    用户仅填 base_url / api_key / 认证字段 / api 格式时，反查匹配并套用对应预设；
    匹配不到返回 OpenAI 兼容通用形态兜底。返回体含 `matched_by` 说明命中依据。
    """
    matched = match_provider_by_input(
        base_url=data.base_url,
        api_key=data.api_key,
        auth_header=data.auth_header,
        api_format=data.api_format,
    )
    return {"code": 200, "message": "success", "data": matched}


@router.get("/llm-configs")
async def list_llm_configs(
    current: User = Depends(require_permission("llm:manage")), db: AsyncSession = Depends(get_db)
):
    """大模型配置列表（不返回明文 api_key）。

    排序刻意与 `_failover_candidates` 逐字一致（priority asc → is_default desc → id asc）：
    配置页表格把行号当作"故障转移第几个尝试"展示，两边规则一旦分叉，
    同 priority 的配置在 UI 上的次序就会与实际尝试次序不符——序号会撒谎。
    """
    result = await db.execute(
        select(LLMConfig).order_by(
            LLMConfig.priority.asc(),
            LLMConfig.is_default.desc(),
            LLMConfig.id.asc(),
        )
    )
    rows = result.scalars().all()
    # 归属过滤：admin 看全部；普通用户只看自己创建的 + 系统配置（created_by IS NULL）。
    # 注意只过滤**展示**——对话的故障转移序列（_failover_candidates）不受影响，否则 A 建的配置 B 用不了，聊天功能直接破。
    if not current.is_superuser:
        rows = [c for c in rows if c.created_by is None or c.created_by == current.id]
    # 创建人名字批量查一次：列表要渲染"创建人"列，逐行回表在这里最容易变成 N+1
    creator_ids = {c.created_by for c in rows if c.created_by is not None}
    name_map: dict[int, str] = {}
    if creator_ids:
        owner_rows = await db.execute(select(User.id, User.username).where(User.id.in_(creator_ids)))
        name_map = {uid: uname for uid, uname in owner_rows.all()}
    return {
        "code": 200,
        "message": "success",
        "data": [
            _to_llm_out(c, viewer=current, creator_name=name_map.get(c.created_by)) for c in rows
        ],
    }


class LLMReorderIn(BaseModel):
    ids: list[int]  # 按目标顺序排列的配置 id


@router.post("/llm-configs/reorder")
async def reorder_llm_configs(
    data: LLMReorderIn,
    current: User = Depends(require_permission("llm:manage")),
    db: AsyncSession = Depends(get_db),
):
    """按传入顺序重排故障转移优先级。

    一次请求写完整个顺序，而不是让前端为"上移一格"发两条 PUT——后者中间失败会留下
    两个配置同优先级的半成品状态。步长 10，便于以后在中间插入。
    """
    if not data.ids:
        raise BadRequestError("ids 不能为空")
    rows = await db.execute(select(LLMConfig).where(LLMConfig.id.in_(data.ids)))
    by_id = {c.id: c for c in rows.scalars().all()}
    missing = [i for i in data.ids if i not in by_id]
    if missing:
        raise NotFoundError(f"配置不存在：{missing}")
    if not current.is_superuser and any(
        by_id[cfg_id].created_by not in (None, current.id) for cfg_id in data.ids
    ):
        raise NotFoundError("配置不存在")
    for index, cfg_id in enumerate(data.ids):
        by_id[cfg_id].priority = (index + 1) * 10
    await db.commit()
    return {
        "code": 200,
        "message": "顺序已保存",
        "data": [{"id": i, "priority": (n + 1) * 10} for n, i in enumerate(data.ids)],
    }




@router.post("/llm-configs/{cfg_id}/set-default")
async def set_default_llm_config(
    cfg_id: int,
    current: User = Depends(require_permission("llm:manage")),
    db: AsyncSession = Depends(get_db),
):
    """一键把某个配置设为默认。

    单独开端点而不复用 PUT：只想改一个布尔位，PUT 要求带全量字段
    （name/provider/model/base_url），调用方那点上下文凑不出来，也容易误覆盖。
    调用方是大模型配置页的「设为默认」（顶栏那个快速切换已于 2026-08-18 移除）。
    """
    cfg = await db.get(LLMConfig, cfg_id)
    if not cfg:
        raise NotFoundError("配置不存在")
    # 归属守卫：写操作前拦下（先判归属再动默认位）
    if not current.is_superuser and cfg.created_by is not None and cfg.created_by != current.id:
        raise NotFoundError("配置不存在")
    if not cfg.enabled:
        raise BadRequestError("该配置已禁用，请先启用再设为默认")
    rows = await db.execute(
        select(LLMConfig).where(LLMConfig.is_default == 1, LLMConfig.id != cfg_id)
    )
    for other in rows.scalars().all():
        other.is_default = False
    cfg.is_default = True
    await db.commit()
    return {"code": 200, "message": f"已切换到 {cfg.name}", "data": _to_llm_out(cfg, viewer=current, creator_name=await _creator_name(db, cfg.created_by))}


@router.post("/llm-configs")
async def create_llm_config(
    data: LLMConfigCreateIn,
    current: User = Depends(require_permission("llm:manage")),
    db: AsyncSession = Depends(get_db),
):
    """新增大模型配置。设为默认时会取消其他默认项。归属：创建人记为当前用户。"""
    if not data.api_key.strip() and preset_for(data.provider).get("requires_key", True):
        raise BadRequestError("API Key 不能为空")
    if data.is_default:
        rows = await db.execute(select(LLMConfig).where(LLMConfig.is_default == 1))
        for c in rows.scalars().all():
            c.is_default = False

    payload = data.model_dump()
    payload["base_url"] = _validated_remote_base(data.base_url)
    payload["api_key"] = store_api_key(data.api_key)
    payload["user_agent"] = _clean_user_agent(data.user_agent)
    # 归属：谁建的记谁。admin 可以在创建后把配置移交给他人（暂不做移交接口，够用）。
    payload["created_by"] = current.id
    cfg = LLMConfig(**payload)
    db.add(cfg)
    await db.flush()
    await db.refresh(cfg)
    return {"code": 200, "message": "已创建", "data": _to_llm_out(cfg, viewer=current, creator_name=await _creator_name(db, cfg.created_by))}


@router.put("/llm-configs/{cfg_id}")
async def update_llm_config(
    cfg_id: int,
    data: LLMConfigUpdateIn,
    current: User = Depends(require_permission("llm:manage")),
    db: AsyncSession = Depends(get_db),
):
    """更新大模型配置。api_key 传空则保留原值。归属：仅创建人或 admin 可改。"""
    cfg = await db.get(LLMConfig, cfg_id)
    if not cfg:
        raise NotFoundError("配置不存在")
    # 归属守卫：他人配置普通用户不可改（系统配置 created_by=NULL 交给 admin 管理）
    if not current.is_superuser and cfg.created_by is not None and cfg.created_by != current.id:
        raise NotFoundError("配置不存在")

    if data.is_default:
        rows = await db.execute(
            select(LLMConfig).where(LLMConfig.is_default == 1, LLMConfig.id != cfg_id)
        )
        for c in rows.scalars().all():
            c.is_default = False

    payload = data.model_dump()
    payload["base_url"] = _validated_remote_base(data.base_url)
    payload["user_agent"] = _clean_user_agent(data.user_agent)
    if not str(payload.get("api_key") or "").strip():
        payload.pop("api_key", None)  # 不覆盖已存的 key
    else:
        payload["api_key"] = store_api_key(payload["api_key"])
    for k, v in payload.items():
        setattr(cfg, k, v)
    await db.flush()
    await db.refresh(cfg)
    return {"code": 200, "message": "已更新", "data": _to_llm_out(cfg, viewer=current, creator_name=await _creator_name(db, cfg.created_by))}


@router.post("/llm-configs/discover-models")
async def discover_llm_models(
    data: LLMRemoteProbeIn,
    _: User = Depends(require_permission("llm:manage")),
    db: AsyncSession = Depends(get_db),
):
    """使用配置中的 API 凭据读取远端 OpenAI/Anthropic 兼容模型列表。"""
    base_url, api_key, provider, user_agent = await _remote_probe_values(data, db)
    # 模型清单端点两种协议共用 /models（缺 /v1 时补一次）
    model_urls = [
        f"{base_url}/models",
        f"{base_url}/v1/models" if not base_url.endswith("/v1") else "",
    ]

    variants = _probe_header_variants(provider, api_key, user_agent)
    auth_hint = ""
    endpoint, payload = "", None
    for idx, (label, headers) in enumerate(variants):
        try:
            endpoint, payload = await _get_first_remote_json(model_urls, headers)
        except BadRequestError as exc:
            # 认证被拒才换头重试；其它失败（地址不通、跳转跨源、非 JSON）原样报出
            if idx + 1 < len(variants) and _is_auth_failure(exc.message):
                continue
            raise
        if idx:
            auth_hint = (
                f"该地址用 {label} 认证成功，而按当前供应商形态发的 "
                f"{variants[0][0]} 被拒 —— 说明「认证字段」选错了。"
                + (
                    "它是 OpenAI 兼容网关，供应商请改为「自定义 OpenAI 兼容网关」、"
                    "API 格式选 chat/completions，否则对话仍会失败。"
                    if label == "bearer"
                    else "请把「认证字段」改为 x-api-key。"
                )
            )
        break

    models = _extract_remote_models(payload)
    if not models:
        raise BadRequestError("远端接口返回了空的模型列表")
    return {
        "code": 200,
        "message": "模型列表获取成功",
        "data": {"models": models, "endpoint": endpoint, "auth_hint": auth_hint},
    }


@router.delete("/llm-configs/{cfg_id}")
async def delete_llm_config(
    cfg_id: int,
    current: User = Depends(require_permission("llm:manage")),
    db: AsyncSession = Depends(get_db),
):
    """删除大模型配置。归属：仅创建人或 admin 可删。"""
    cfg = await db.get(LLMConfig, cfg_id)
    if not cfg:
        raise NotFoundError("配置不存在")
    if not current.is_superuser and cfg.created_by is not None and cfg.created_by != current.id:
        raise NotFoundError("配置不存在")
    await db.delete(cfg)
    return {"code": 200, "message": "已删除", "data": {"id": cfg_id}}


