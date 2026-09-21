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
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.v1.auth import require_permission
from app.core.exceptions import BadRequestError, NotFoundError
from app.core.httpclient import host_of, is_local_host
from app.database import get_db
from app.models.ai import LLMConfig
from app.models.system import User
from app.services.ccswitch_import import SUPPORTED_APP_TYPES as _CCS_APP_TYPES, mask_key as _mask_key, parse_legacy_json as _parse_ccswitch_json, parse_rows as _parse_ccswitch_rows
from app.services.llm_credentials import has_api_key, read_api_key, store_api_key
from app.services.llm_presets import LLM_PROVIDER_PRESETS, PRESETS_BY_VALUE as _PRESETS_BY_VALUE, preset_for
router = APIRouter()
# ==================== 供应商预设 ====================
# 预设数据与"取预设"的三个纯函数已下沉到 app/services/llm_presets.py：知识库向量化要按
# 同一套预设解析 base_url 与 protocol，留在这里会让 services 反向 import 路由成环
# （ai.py → services.knowledge → ai.py）。本模块顶部按旧名 import，调用点与既有测试
# 的 import 路径都不变。
#
# custom（兜底预设）的形态就是"通用形态"：bearer + chat/completions 绝大多数供应商都这样，
# 拿它去认某一家纯属瞎猜。反查时单独出现、成对出现都一律视为"没给出有效线索"。
_GENERIC_AUTH_HEADER = _PRESETS_BY_VALUE["custom"]["auth_header"]
_GENERIC_API_FORMAT = _PRESETS_BY_VALUE["custom"]["api_format"]

# 参与反查的候选集：排除 custom（兜底）与 matchable=False 的预设。
# 后者是"地址由用户自己给"的形态（Anthropic 中转、cc-switch 本地代理），没有可识别
# 指纹，放进候选只会**削弱**已有匹配：x-api-key / v1/messages 原本唯一命中 claude，
# 多两条同形态预设后 len(hits)==1 不再成立，会退化成兜底；127.0.0.1 那条还会把
# 本地 Ollama（localhost:11434）的相邻网段误导到 cc-switch 代理上。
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

    匹配优先级：
      1. base_url 域名命中某预设的 base_url 主机 → 最可靠，直接套用该预设。
      2. api_key 前缀指纹命中（`sk-ant-` 是 Anthropic 官方 Key 形态）。
      3. auth_header + api_format 两标识联合命中（如 x-api-key + v1/messages → claude）。
      4. 仅 auth_header 或仅 api_format 单标识命中，且唯一时套用。
      5. 都命中不了 → 返回 OpenAI 兼容通用形态兜底（protocol=openai / chat/completions / bearer）。

    返回的是一个**预设副本**并附带 `matched_by` 说明命中依据，供前端提示或后端套用。
    api_key 只读前缀、不回显、不外发（真正的 Key 外发口子在探测端点，见 _remote_probe_values）。
    """
    bh = _host_of(base_url)
    ah = (auth_header or "").strip().lower()
    af = (api_format or "").strip().lower()

    # 1) base_url 域名命中
    if bh:
        for p in _MATCH_CANDIDATES:
            ph = _host_of(p["base_url"])
            if ph and (bh == ph or bh.endswith("." + ph) or ph.endswith("." + bh)):
                out = dict(p)
                out["matched_by"] = "base_url"
                return out

    # 2) api_key 前缀指纹：只认形态足够独特、不会误伤其它供应商的前缀
    if (api_key or "").strip().lower().startswith("sk-ant-"):
        out = dict(_PRESETS_BY_VALUE["claude"])
        out["matched_by"] = "api_key"
        return out

    # 3) auth_header + api_format 联合命中（两个都是通用形态时不算线索，否则会把
    #    自建 OpenAI 兼容网关误判成 OpenAI 官方——连 base_url 都会被套成官方地址）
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


class LLMConfigCreateIn(LLMConfigBaseIn):
    api_key: str = ""

class LLMConfigUpdateIn(LLMConfigBaseIn):
    api_key: str | None = None


class LLMConfigOut(BaseModel):
    id: int
    name: str
    provider: str
    model: str
    base_url: str | None
    user_agent: str | None
    enabled: bool
    is_default: bool
    priority: int = 100
    # 安全：不返回明文 key，只返回是否已配置
    has_key: bool = False
    # 来源标记（"cc-switch" / None），列表页据此打标，也让"重复导入"看得见
    source: str | None = None
    max_tokens: int | None = None

    model_config = ConfigDict(from_attributes=True)


def _to_llm_out(c: LLMConfig) -> dict:
    return {
        "id": c.id,
        "name": c.name,
        "provider": c.provider,
        "model": c.model,
        "base_url": c.base_url,
        "user_agent": c.user_agent,
        "enabled": c.enabled,
        "is_default": c.is_default,
        "priority": c.priority if c.priority is not None else 100,
        "has_key": has_api_key(c.api_key),
        "source": c.source,
        "max_tokens": c.max_tokens,
    }


class LLMRemoteProbeIn(BaseModel):
    config_id: int | None = None
    provider: str = "custom"
    base_url: str
    api_key: str | None = None
    user_agent: str | None = None


def _validated_remote_base(base_url: str) -> str:
    value = base_url.strip().rstrip("/")
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise BadRequestError("API 地址必须是有效的 http/https URL")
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

    路径可以不同（补 /v1 之类是正常的）；scheme 只放行 http→https 这一个方向的升级，
    且升级要求两侧都在各自默认端口上（与 httpx is_https_redirect 同口径）。反向降级
    绝不放行——那会把 Key 明文发出去。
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
    # 复用库里已存的 Key 时，只允许探测这条配置自己的地址。
    # 已存 Key 从不回显（列表只给 has_key），但探测会把它塞进请求头发给调用方指定的
    # base_url——不锁同源，任何登录用户都能把别人存的 Key 探测到自己的收集端点上去。
    # 想换地址探测就自己带 Key：能提供 Key 的人本来就知道 Key，不构成泄露。
    # 没 Key 可复用时（requires_key=False 的本地网关）同源锁不适用。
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

    httpx 自动跟跳转时只剥 Authorization，不认识 x-api-key（Anthropic 形态）——
    远端一个 302 就能把 Key 带去别的域名，同源校验也就白做了。这里改成自己跟：
    同源跳转（含 http→https 升级）正常跟，跨源直接停下报错；真要探那个域名，
    让用户把 base_url 填成它、Key 自己带。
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
    # 本机/内网网关（Ollama、vLLM、one-api 之类自建的）不能走系统代理：Windows 的系统代理
    # 设置会把 127.0.0.1 一起代走，httpx 又不认 OS 的 proxy_bypass，用户只能看到一个莫名的
    # 502。这类地址直连——OS 自己的 bypass 规则本来也说该直连。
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
async def list_llm_providers(_: User = Depends(require_permission("ai:manage"))):
    """可选供应商预设：前端下拉选项 + 默认 base_url / 模型示例 / 是否必填 key。

    新增 OpenAI 兼容供应商只需改 LLM_PROVIDER_PRESETS，前端自动跟随。
    """
    return {"code": 200, "message": "success", "data": LLM_PROVIDER_PRESETS}


@router.post("/llm-providers/match")
async def match_provider(
    data: ProviderMatchIn, _: User = Depends(require_permission("ai:manage"))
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
    _: User = Depends(require_permission("ai:manage")), db: AsyncSession = Depends(get_db)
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
    return {
        "code": 200,
        "message": "success",
        "data": [_to_llm_out(c) for c in result.scalars().all()],
    }


class LLMReorderIn(BaseModel):
    ids: list[int]  # 按目标顺序排列的配置 id


@router.post("/llm-configs/reorder")
async def reorder_llm_configs(
    data: LLMReorderIn,
    _: User = Depends(require_permission("ai:manage")),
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
    for index, cfg_id in enumerate(data.ids):
        by_id[cfg_id].priority = (index + 1) * 10
    await db.commit()
    return {
        "code": 200,
        "message": "顺序已保存",
        "data": [{"id": i, "priority": (n + 1) * 10} for n, i in enumerate(data.ids)],
    }


# ==================== cc-switch 导入 ====================
# cc-switch 是本机的 Claude Code 供应商切换器，用户的一批 Anthropic 中转都配在它库里。
# 手工往 Prism 抄一遍要抄 name/base_url/model/Key 四个字段 × N 条，抄错一个字符就是
# 一条"配了但调不通"的配置——而调不通的表现是「模型调用失败」文本，看不出是抄错了。
#
# 这里只**读**它的库，一个字节都不写：cc-switch 自己正跑着，写它等于两个进程抢同一个
# SQLite；而且它是用户切模型的命门，我们没有任何理由动。
_CCSWITCH_SUFFIXES = {".db", ".sqlite", ".sqlite3", ".json"}
_CCSWITCH_DEFAULTS = (
    Path.home() / ".cc-switch" / "cc-switch.db",
    Path.home() / ".cc-switch" / "config.json",
)
_CCSWITCH_MAX_JSON_BYTES = 4 * 1024 * 1024
# providers 全表列在不同版本间增删过（现版本 18 列），只取用得上的这几列，
# 且逐列判存在——少一列就整条 SELECT 报错的话，导入会随对方升级而随机失效。
_CCSWITCH_WANTED_COLS = (
    "id",
    "app_type",
    "name",
    "settings_config",
    "meta",
    "in_failover_queue",
    "sort_index",
)


def _ccswitch_path(raw: str) -> Path:
    """把用户给的路径收敛成"可以打开的那一个文件"，越界一律拒。

    这个入参是**服务端本地文件路径**，不校验的话端点就成了任意文件读取 oracle：
    `path=C:/Users/x/.ssh/id_rsa` 被当 SQLite 打开后，报错文本本身就能区分
    "文件不存在"和"文件存在但不是数据库"，等于一个存在性探针。三道闸：
      1. 后缀白名单——只有 SQLite 与 JSON 两种形态能被解析，别的连打开都不必；
      2. 必须是真实存在的**文件**（挡目录、挡 Windows 设备名）；
      3. 绝对化之后必须仍在当前用户主目录内——cc-switch 的数据只可能在那儿。
    第 3 条在 `resolve()` 之后判，所以"主目录里塞一个指向 C:\\Windows 的符号链接"也不行。
    """
    value = (raw or "").strip()
    if not value:
        for candidate in _CCSWITCH_DEFAULTS:
            if candidate.is_file():
                return candidate
        raise BadRequestError(
            f"没找到 cc-switch 的数据文件（默认位置：{_CCSWITCH_DEFAULTS[0]}），请手填路径"
        )
    try:
        path = Path(os.path.expandvars(os.path.expanduser(value))).resolve()
        home = Path.home().resolve()
    except (OSError, ValueError, RuntimeError) as exc:
        raise BadRequestError(f"路径无法解析：{exc}")
    if path.suffix.lower() not in _CCSWITCH_SUFFIXES:
        allowed = "/".join(sorted(_CCSWITCH_SUFFIXES))
        raise BadRequestError(f"只支持读取 {allowed} 文件，收到的是「{path.suffix or '无后缀'}」")
    if path == home or home not in path.parents:
        raise BadRequestError(f"只允许读取当前用户主目录（{home}）下的文件")
    if not path.is_file():
        raise BadRequestError(f"文件不存在或不是普通文件：{path}")
    return path


def _query_ccswitch(conn: sqlite3.Connection) -> tuple[list[dict], list[dict]]:
    """从已打开的连接里取出 (providers 行集, proxy_config 行集)。"""
    cols = [r[1] for r in conn.execute("PRAGMA table_info(providers)").fetchall()]
    if not cols:
        raise BadRequestError("这个 SQLite 文件里没有 providers 表，不像是 cc-switch 的数据库")
    picked = [c for c in _CCSWITCH_WANTED_COLS if c in cols]
    if "app_type" not in picked or "settings_config" not in picked:
        raise BadRequestError("providers 表缺少 app_type / settings_config 列，cc-switch 版本不兼容")
    rows = [
        dict(zip(picked, r))
        for r in conn.execute(f"SELECT {', '.join(picked)} FROM providers").fetchall()
    ]

    # proxy_config 是"金额与故障转移底座"那一半的依据，缺表不算错（老版本没有）
    proxy_cols = [r[1] for r in conn.execute("PRAGMA table_info(proxy_config)").fetchall()]
    proxies: list[dict] = []
    if proxy_cols:
        proxies = [
            dict(zip(proxy_cols, r))
            for r in conn.execute(f"SELECT {', '.join(proxy_cols)} FROM proxy_config").fetchall()
        ]
    return rows, proxies


def _read_ccswitch_db(path: Path) -> tuple[list[dict], list[dict]]:
    """只读打开 cc-switch 的库并取出需要的两张表。全程不写它一个字节。

    先试 `?mode=ro`。WAL 模式的库在只读模式下仍需要能写 `-shm`，cc-switch 正在运行时
    这一步会抛 OperationalError；此时把 db 连同 `-wal`/`-shm` 复制到临时目录再读。
    复制是纯读操作，比 `immutable=1` 安全——后者会无视 WAL 直接读主库文件，
    刚在 cc-switch 里改的配置有可能还只在 WAL 里，读出来是**过期数据**且毫无提示。
    """
    first_error: Exception | None = None
    try:
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as conn:
            return _query_ccswitch(conn)
    except sqlite3.Error as exc:
        first_error = exc  # 必须转存：except 块结束时 as 绑定的名字会被解绑

    with tempfile.TemporaryDirectory(prefix="prism-ccswitch-") as tmp:
        snapshot = Path(tmp) / path.name
        try:
            shutil.copy2(path, snapshot)
            for side in ("-wal", "-shm"):
                origin = path.with_name(path.name + side)
                if origin.is_file():
                    shutil.copy2(origin, snapshot.with_name(snapshot.name + side))
            with closing(sqlite3.connect(f"{snapshot.as_uri()}?mode=ro", uri=True)) as conn:
                return _query_ccswitch(conn)
        except (OSError, sqlite3.Error) as exc:
            raise BadRequestError(
                f"无法读取 cc-switch 数据库（直接只读打开失败：{first_error}；"
                f"复制快照后重试也失败：{exc}）"
            )


def _ccswitch_proxy_view(proxies: list[dict]) -> dict:
    """把 proxy_config 收敛成一条"能不能拿它当底座"的判断。

    只看 app_type=claude 那行：Prism 走的是 Anthropic Messages 形态，codex/gemini
    那几行的监听端口虽然相同，但代理内部是按 app_type 分流上游的。

    `enabled` 与 `proxy_enabled` 是两个开关，必须都看：实测这台机器上
    `proxy_enabled=1` 而 `enabled=0`——只看前者会得出"代理是开的"这个错结论，
    然后用户加完配置一发就是 connect refused，排查方向完全被带偏。
    """
    row = next((p for p in proxies if (p.get("app_type") or "") == "claude"), None)
    if not row:
        return {"available": False, "reason": "cc-switch 库里没有 claude 的 proxy_config 行"}
    host = (row.get("listen_address") or "127.0.0.1").strip() or "127.0.0.1"
    port = row.get("listen_port") or 15721
    running = bool(row.get("enabled")) and bool(row.get("proxy_enabled"))
    return {
        "available": True,
        "base_url": f"http://{host}:{port}",
        "enabled": bool(row.get("enabled")),
        "app_enabled": bool(row.get("proxy_enabled")),
        "auto_failover": bool(row.get("auto_failover_enabled")),
        "running": running,
        "reason": (
            ""
            if running
            else "cc-switch 里的代理开关当前是关的（proxy_config.enabled=0），"
            "现在导进来这条配置一调用就是 connect refused —— 请先在 cc-switch 里打开代理"
        ),
    }


class CCSwitchImportIn(BaseModel):
    source: str = "db"  # "db" = 读 cc-switch.db；"json" = 老版 config.json（或直接贴内容）
    path: str = ""  # 留空按默认位置探测（~/.cc-switch/）
    content: str = ""  # source="json" 时可直接贴内容，不落盘、不读文件
    app_types: list[str] | None = None  # 默认只扫 claude + openclaw
    dry_run: bool = True  # 默认只预览：Key 会被复制进 Prism 库，这一步必须让用户先看清
    selected: list[str] = []  # 真正要导的 ref 清单（dry_run=False 时必填）
    include_proxy: bool = False  # 额外加一条「cc-switch 本地代理」配置
    on_conflict: str = "skip"  # "skip" 跳过已导入过的；"update" 用 cc-switch 的值覆盖


def _ccswitch_name(base: str, taken: set[str]) -> str:
    """重名时加后缀。cc-switch 的备注名（"官方"、"备用"）与 Prism 里已有的很容易撞。"""
    name = base if base not in taken else f"{base}（cc-switch）"
    n = 2
    while name in taken:
        name = f"{base}（cc-switch {n}）"
        n += 1
    taken.add(name)
    return name


@router.post("/llm-configs/import/cc-switch")
async def import_llm_configs_from_ccswitch(
    data: CCSwitchImportIn,
    _: User = Depends(require_permission("ai:manage")),
    db: AsyncSession = Depends(get_db),
):
    """从本机 cc-switch 导入 Anthropic 中转配置（§3.1）。

    两段式：`dry_run=True`（默认）只回预览清单，`dry_run=False` + `selected` 才落库。
    分两段不是为了好看——落库意味着把 cc-switch 里的 API Key 复制进 Prism 的
    `llm_configs.api_key`，这是一次不可逆的凭据扩散，必须让用户先看清导的是哪几条；
    落库时由凭证服务统一加密，响应只返回掩码。

    预览与落库结果里的 Key 一律只有掩码（`key_masked`），任何分支都不回显明文。
    """
    if data.source not in {"db", "json"}:
        raise BadRequestError("source 只能是 db 或 json")
    if data.on_conflict not in {"skip", "update"}:
        raise BadRequestError("on_conflict 只能是 skip 或 update")

    app_types = [t for t in (data.app_types or list(_CCS_APP_TYPES)) if t.strip()]
    if not app_types:
        raise BadRequestError("app_types 不能为空")

    # ---- 取源数据 ----
    proxies: list[dict] = []
    if data.content.strip():
        if len(data.content.encode("utf-8")) > _CCSWITCH_MAX_JSON_BYTES:
            raise BadRequestError("粘贴的内容过大（上限 4MB）")
        rows = _parse_ccswitch_json(data.content)
        source_label = "（粘贴的 JSON 内容）"
    else:
        path = _ccswitch_path(data.path)
        source_label = str(path)
        if path.suffix.lower() == ".json":
            try:
                rows = _parse_ccswitch_json(path.read_text(encoding="utf-8"))
            except OSError as exc:
                raise BadRequestError(f"读取失败：{exc}")
            except UnicodeDecodeError:
                raise BadRequestError("文件不是 UTF-8 文本，可能选错了文件")
        else:
            rows, proxies = _read_ccswitch_db(path)

    items = _parse_ccswitch_rows(rows, app_types)

    # 被 app_types 收窄掉的条目按类型报个数：cc-switch 里通常还躺着 codex/gemini 几条，
    # 一声不响地少列出来，用户只会以为"平台没读全"。这里如实说明有多少条、为什么不列。
    skipped_app_types: dict[str, int] = {}
    for row in rows:
        app_type = (row.get("app_type") or "").strip() or "未知"
        if app_type not in app_types:
            skipped_app_types[app_type] = skipped_app_types.get(app_type, 0) + 1

    # ---- 与库里已有配置比对 ----
    existing = list((await db.execute(select(LLMConfig))).scalars().all())
    by_ref = {c.source_ref: c for c in existing if c.source_ref}
    by_shape = {
        ((c.base_url or "").rstrip("/").lower(), (c.model or "").strip()): c
        for c in existing
    }
    taken_names = {c.name for c in existing}

    out: list[dict] = []
    to_create: list[dict] = []
    to_update: list[tuple[LLMConfig, dict]] = []
    want = set(data.selected)

    for item in items:
        status = "needs_review"
        note = item["reason"]
        hit: LLMConfig | None = None

        if item["importable"]:
            # 地址校验放在这里而不是解析层：解析层是纯函数，不该管 http/https 这类
            # 传输策略；而一条 scheme 都不对的地址导进去必然调不通。
            try:
                _validated_remote_base(item["base_url"])
            except BadRequestError as exc:
                item["importable"] = False
                note = f"{exc.message}（cc-switch 里填的是「{item['base_url']}」）"

        if item["importable"]:
            hit = by_ref.get(item["ref"]) or by_shape.get(
                (item["base_url"].rstrip("/").lower(), item["model"])
            )
            if hit is None:
                status = "new"
            else:
                status = "exists"
                note = (
                    f"Prism 里已有同来源/同地址+模型的配置「{hit.name}」（#{hit.id}）"
                    + ("，将按 cc-switch 的值覆盖" if data.on_conflict == "update" else "，跳过")
                )

        row_out = {
            "ref": item["ref"],
            "app_type": item["app_type"],
            "name": item["name"],
            "provider": item["provider"],
            "model": item["model"],
            "base_url": item["base_url"],
            "key_masked": _mask_key(item["api_key"]),
            "user_agent": item["user_agent"],
            "priority": item["priority"],
            "in_failover_queue": item["in_failover_queue"],
            "status": status,
            "existing_id": hit.id if hit else None,
            "reason": note,
        }
        out.append(row_out)

        if data.dry_run or item["ref"] not in want:
            continue
        if status == "new":
            to_create.append(item)
        elif status == "exists" and data.on_conflict == "update" and hit is not None:
            to_update.append((hit, item))

    proxy = _ccswitch_proxy_view(proxies)
    counts = {
        "total": len(out),
        "new": sum(1 for r in out if r["status"] == "new"),
        "exists": sum(1 for r in out if r["status"] == "exists"),
        "needs_review": sum(1 for r in out if r["status"] == "needs_review"),
        "imported": 0,
        "updated": 0,
    }

    if data.dry_run:
        return {
            "code": 200,
            "message": f"预览：可导入 {counts['new']} 条，已存在 {counts['exists']} 条，"
            f"需处理 {counts['needs_review']} 条",
            "data": {
                "dry_run": True,
                "source": source_label,
                "app_types": app_types,
                "items": out,
                "counts": counts,
                "proxy": proxy,
                "skipped_app_types": skipped_app_types,
            },
        }

    # ---- 落库 ----
    if not want and not data.include_proxy:
        raise BadRequestError("selected 为空：请勾选要导入的条目")

    created_ids: list[int] = []
    for item in to_create:
        cfg = LLMConfig(
            name=_ccswitch_name(item["name"], taken_names),
            provider=item["provider"],
            model=item["model"],
            api_key=store_api_key(item["api_key"]),
            base_url=item["base_url"],
            user_agent=_clean_user_agent(item["user_agent"]),
            enabled=True,
            is_default=False,  # 导入不抢默认项：默认用哪个模型是用户的选择，不是导入的副作用
            priority=item["priority"],
            source="cc-switch",
            source_ref=item["ref"],
        )
        db.add(cfg)
        await db.flush()
        created_ids.append(cfg.id)
    counts["imported"] = len(created_ids)

    for cfg, item in to_update:
        cfg.model = item["model"]
        cfg.base_url = item["base_url"]
        cfg.api_key = store_api_key(item["api_key"])
        cfg.user_agent = _clean_user_agent(item["user_agent"])
        cfg.priority = item["priority"]
        cfg.source = "cc-switch"
        cfg.source_ref = item["ref"]
    counts["updated"] = len(to_update)

    proxy_out: dict | None = None
    if data.include_proxy:
        if not proxy.get("available"):
            raise BadRequestError(f"读不到 cc-switch 的代理配置：{proxy.get('reason')}")
        proxy_ref = "proxy@claude"
        cfg = by_ref.get(proxy_ref)
        if cfg is None:
            cfg = LLMConfig(
                name=_ccswitch_name("cc-switch 本地代理", taken_names),
                provider="ccswitch_proxy",
                model="claude-opus-5",  # 上游模型名由代理转发，用户可在配置页改
                api_key="",  # 代理自己注入上游凭据；requires_key=False 所以不算"没配好"
                base_url=proxy["base_url"],
                user_agent=None,
                enabled=True,
                is_default=False,
                priority=150,  # 排在手工配置（100）之后、导入项（200+）之前
                source="cc-switch",
                source_ref=proxy_ref,
            )
            db.add(cfg)
            await db.flush()
        else:
            cfg.base_url = proxy["base_url"]
        proxy_out = {**_to_llm_out(cfg), "proxy_running": proxy["running"], "hint": proxy["reason"]}

    await db.commit()

    msg = f"已导入 {counts['imported']} 条"
    if counts["updated"]:
        msg += f"，覆盖更新 {counts['updated']} 条"
    if proxy_out:
        msg += "，并添加了 cc-switch 本地代理配置"
        if not proxy["running"]:
            msg += "（注意：cc-switch 里的代理开关当前是关的，需先打开才能调用）"
    return {
        "code": 200,
        "message": msg,
        "data": {
            "dry_run": False,
            "source": source_label,
            "items": out,
            "counts": counts,
            "created_ids": created_ids,
            "proxy": proxy,
            "proxy_config": proxy_out,
            "skipped_app_types": skipped_app_types,
        },
    }


@router.post("/llm-configs/{cfg_id}/set-default")
async def set_default_llm_config(
    cfg_id: int,
    _: User = Depends(require_permission("ai:manage")),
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
    if not cfg.enabled:
        raise BadRequestError("该配置已禁用，请先启用再设为默认")
    rows = await db.execute(
        select(LLMConfig).where(LLMConfig.is_default == 1, LLMConfig.id != cfg_id)
    )
    for other in rows.scalars().all():
        other.is_default = False
    cfg.is_default = True
    await db.commit()
    return {"code": 200, "message": f"已切换到 {cfg.name}", "data": _to_llm_out(cfg)}


@router.post("/llm-configs")
async def create_llm_config(
    data: LLMConfigCreateIn,
    _: User = Depends(require_permission("ai:manage")),
    db: AsyncSession = Depends(get_db),
):
    """新增大模型配置。设为默认时会取消其他默认项。"""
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
    cfg = LLMConfig(**payload)
    db.add(cfg)
    await db.flush()
    await db.refresh(cfg)
    return {"code": 200, "message": "已创建", "data": _to_llm_out(cfg)}


@router.put("/llm-configs/{cfg_id}")
async def update_llm_config(
    cfg_id: int,
    data: LLMConfigUpdateIn,
    _: User = Depends(require_permission("ai:manage")),
    db: AsyncSession = Depends(get_db),
):
    """更新大模型配置。api_key 传空则保留原值。"""
    cfg = await db.get(LLMConfig, cfg_id)
    if not cfg:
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
    return {"code": 200, "message": "已更新", "data": _to_llm_out(cfg)}


@router.post("/llm-configs/discover-models")
async def discover_llm_models(
    data: LLMRemoteProbeIn,
    _: User = Depends(require_permission("ai:manage")),
    db: AsyncSession = Depends(get_db),
):
    """使用配置中的 API 凭据读取远端 OpenAI/Anthropic 兼容模型列表。"""
    base_url, api_key, provider, user_agent = await _remote_probe_values(data, db)
    # 两种协议的模型清单端点是同一个（`/models`，缺 /v1 时补一次），原来按 protocol
    # 分了两支但两支字面完全相同 —— 死分支，合并成一条。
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
    _: User = Depends(require_permission("ai:manage")),
    db: AsyncSession = Depends(get_db),
):
    """删除大模型配置。"""
    cfg = await db.get(LLMConfig, cfg_id)
    if not cfg:
        raise NotFoundError("配置不存在")
    await db.delete(cfg)
    return {"code": 200, "message": "已删除", "data": {"id": cfg_id}}


