"""AI 生态 API：大模型配置 CRUD + 会话/消息 + 对话调用。"""
import asyncio
import json
import os
import shutil
import sqlite3
import tempfile
import time
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends, Query, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import func, select, update as sa_update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import get_current_user_dep
from app.config import settings
from app.core.exceptions import BadRequestError, ConflictError, NotFoundError
from app.core.httpclient import host_of, is_local_host, trust_env_for
from app.core.paths import safe_filename, safe_join
from app.core.sse import SSE_HEADERS
from app.database import get_db
from app.models.ai import ChatMessage, ChatSession, LLMConfig, Skill, SkillArtifact
from app.models.notification import CATEGORY_AI_CHAT, LEVEL_FAILURE, LEVEL_SUCCESS
from app.models.system import User
from app.services import chat_runs
from app.services.ccswitch_import import (
    SUPPORTED_APP_TYPES as _CCS_APP_TYPES,
    mask_key as _mask_key,
    parse_legacy_json as _parse_ccswitch_json,
    parse_rows as _parse_ccswitch_rows,
)
from app.services.inbox import push_notification
from app.services.knowledge import build_rag_context, search_kb
from app.services.llm_credentials import has_api_key, read_api_key, store_api_key
from app.services.llm_presets import (
    LLM_PROVIDER_PRESETS,
    PRESETS_BY_VALUE as _PRESETS_BY_VALUE,
    preset_of as _preset,
    requires_key as _requires_key,
    resolve_base_url as _resolve_base_url,
)
from app.services.skill_runtime import execute_skill, resolve_skill_run

router = APIRouter(prefix="/ai", tags=["AI 生态"])


def _set_generation_state(
    session: ChatSession,
    status: str,
    error: str | None = None,
) -> None:
    session.generation_status = status
    session.generation_error = error[:2000] if error else None
    if status == "processing":
        session.generation_started_at = datetime.now(timezone.utc)


async def _notify_generation(
    session: ChatSession, status: str, error: str | None = None
) -> None:
    """把一次生成的终态送进站内收件箱（右上角铃铛）。

    只认 ``completed`` / ``failed``：``aborted`` 是用户自己按的停止、``idle`` 是手动
    解除卡死状态，都不是"刚发生了一件事"，通知了只会变噪音。启动清扫与列表看门狗
    同理不接——那是把陈旧 processing 抹平的运维动作，不是事件。

    成功走 ``merge``：同一会话反复对话时就地顶替旧条目，所以一个会话在铃铛里最多占
    一行；失败**每次独立成条**，因为每次的 error 都不同、都得单独点开看。

    `session.user_id` 为空（历史无主会话）时由 inbox 广播，不会静默丢掉。
    """
    if status == "completed":
        level = LEVEL_SUCCESS
        title = f"✅ AI 对话已完成：{session.title}"
        # completed 也可能带说明（技能跑了但缺模型解读收口），照实带上
        body = error or "回复已生成"
    elif status == "failed":
        level = LEVEL_FAILURE
        title = f"❌ AI 对话失败：{session.title}"
        body = error or "生成失败"
    else:
        return

    await push_notification(
        user_id=session.user_id,
        category=CATEGORY_AI_CHAT,
        level=level,
        title=title,
        body=body[:1000],
        source_id=session.id,
        merge=status == "completed",
    )


async def _mark_generation_state(
    db: AsyncSession, session_id: int, status: str, error: str | None = None
) -> None:
    session = await db.get(ChatSession, session_id)
    if session is None:
        return
    _set_generation_state(session, status, error)
    await db.commit()
    # 通知放 commit 之后：状态没落库就别去铃铛里宣布它。push_notification 自己开
    # 事务且永不抛异常，所以这一行不可能反噬上面刚提交的终态。
    await _notify_generation(session, status, error)


# 已派出的终态落库任务需要强引用，否则事件循环只持弱引用、可能被 GC 提前回收。
_FINALIZERS: set[asyncio.Task] = set()


async def _write_generation_terminal(
    session_id: int,
    status: str,
    error: str | None,
    partial_text: str | None = None,
    reply_stats: dict | None = None,
) -> None:
    """用独立会话写入生成终态，可选一并保存已生成的部分内容。

    独立会话是关键：调用方的 session 可能正处在被取消/待回滚的中间态，复用它写不进去。
    `reply_stats` 是这一轮的模型/供应商/耗时——中断保存下来的半截回复同样要能回答
    "谁答的、跑了多久"，否则历史里只有它没有出处。
    """
    from app.database import async_session_maker

    async with async_session_maker() as db:
        try:
            session = await db.get(ChatSession, session_id)
            if session is None:
                return
            if partial_text:
                db.add(
                    ChatMessage(
                        session_id=session_id,
                        role="assistant",
                        content=partial_text,
                        **(reply_stats or {}),
                    )
                )
            _set_generation_state(session, status, error)
            await db.commit()
        except Exception:  # noqa: BLE001  终态落库失败不能再往上抛，否则连日志都留不下
            await db.rollback()
            return
        # 通知在 try 之外、commit 之后：终态没落库就不宣布；且它自己开事务，
        # 绝不能把上面那段"唯一能落库的写入"卷进任何回滚。
        await _notify_generation(session, status, error)


def finalize_generation_detached(
    session_id: int,
    status: str,
    error: str | None = None,
    partial_text: str | None = None,
    reply_stats: dict | None = None,
) -> None:
    """脱离当前任务写入生成终态——客户端断连场景下唯一能落库的方式。

    任务一旦进入取消态，同一任务里的**任何** await 都会立刻再抛 CancelledError，
    所以 ``except CancelledError: await db.commit()`` 这种写法永远落不了地，
    会话就永久停在 processing，直到 list_sessions 的看门狗按超时改判——
    这正是"模型调用超过 120 秒"那条误导性提示的来源。

    这里把写库派成事件循环上的独立任务：它与被取消的任务再无父子关系，
    调用方随后 re-raise 也不影响它跑完。不套 shield —— shield 是给"等待方"
    挡取消用的，此处无人 await，套上只会多一层 Future（且 create_task 只收协程）。
    """
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:  # 无运行中的事件循环（单测直调）：放弃，不炸调用方
        return
    task = loop.create_task(
        _write_generation_terminal(
            session_id, status, error, partial_text, reply_stats
        )
    )
    _FINALIZERS.add(task)
    task.add_done_callback(_FINALIZERS.discard)


def _succeeded_provider(diag: dict) -> str | None:
    """取真正答话那条配置的供应商（没连上则 None）。"""
    name = diag.get("succeeded")
    if not name:
        return None
    for attempt in reversed(diag.get("attempts") or []):
        if attempt.get("ok") and attempt.get("name") == name:
            return attempt.get("provider")
    return None


def _reply_stats(diag: dict, duration_ms: int) -> dict:
    """助手消息要落库的「谁答的 + 多久」。

    model 只在真连上时才有值：把"试过的模型名"写成"回答你的模型"，就是给一次
    没调到模型的生成配了张模型的凭证（正文其实是本地降级文案或技能原始输出）。
    耗时无论成败都记——用户问"卡了多久"时那正是唯一有用的数字。
    """
    ok = bool(diag.get("succeeded"))
    return {
        "model": diag.get("model") if ok else None,
        "provider": _succeeded_provider(diag),
        "duration_ms": duration_ms,
    }


def _diag_summary(diag: dict) -> str:
    """把候选尝试记录压成一行可读诊断（谁试了、结果如何）。"""
    attempts = diag.get("attempts") or []
    if not attempts:
        return ""
    parts = []
    for a in attempts:
        label = f"{a.get('name') or '未命名'}({a.get('provider') or '未知供应商'})"
        parts.append(f"{label} → {'已连接' if a.get('ok') else a.get('error') or '未知失败'}")
    return "；".join(parts)


def _generation_error_text(headline: str, diag: dict, collected: list[str]) -> str:
    """拼装写进 generation_error 的诊断串：结论 + 已产出量 + 逐候选结果。

    只陈述已知事实，不猜原因——用户要的是"具体输出有什么"，不是三条硬编码猜测。
    """
    bits = [headline, f"已生成 {sum(len(p) for p in collected)} 字"]
    summary = _diag_summary(diag)
    if summary:
        bits.append(f"供应商尝试：{summary}")
    return " | ".join(bits)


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


class LLMConfigCreateIn(LLMConfigBaseIn):
    api_key: str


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

    class Config:
        from_attributes = True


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
    if not api_key:
        raise BadRequestError("API Key 不能为空")
    # 复用库里已存的 Key 时，只允许探测这条配置自己的地址。
    # 已存 Key 从不回显（列表只给 has_key），但探测会把它塞进请求头发给调用方指定的
    # base_url——不锁同源，任何登录用户都能把别人存的 Key 探测到自己的收集端点上去。
    # 想换地址探测就自己带 Key：能提供 Key 的人本来就知道 Key，不构成泄露。
    if not requested_key and not _same_remote_origin(base_url, cfg.base_url if cfg else ""):
        raise BadRequestError(
            "使用已保存的 API Key 时只能探测该配置自身的 API 地址；换成其他地址请一并填写 API Key"
        )
    provider = (data.provider or (cfg.provider if cfg else "custom")).strip().lower()
    user_agent = _clean_user_agent(
        data.user_agent or (cfg.user_agent if cfg else None)
    ) or "Prism/1.0"
    return base_url, api_key, provider, user_agent


def _remote_probe_headers(provider: str, api_key: str, user_agent: str) -> dict:
    headers = {"Accept": "application/json", "User-Agent": user_agent}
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
            except ValueError as exc:
                raise BadRequestError("远端接口未返回 JSON 数据") from exc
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
async def list_llm_providers(_: User = Depends(get_current_user_dep)):
    """可选供应商预设：前端下拉选项 + 默认 base_url / 模型示例 / 是否必填 key。

    新增 OpenAI 兼容供应商只需改 LLM_PROVIDER_PRESETS，前端自动跟随。
    """
    return {"code": 200, "message": "success", "data": LLM_PROVIDER_PRESETS}


@router.post("/llm-providers/match")
async def match_provider(
    data: ProviderMatchIn, _: User = Depends(get_current_user_dep)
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
    _: User = Depends(get_current_user_dep), db: AsyncSession = Depends(get_db)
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
    _: User = Depends(get_current_user_dep),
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
    _: User = Depends(get_current_user_dep),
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
    _: User = Depends(get_current_user_dep),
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
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """新增大模型配置。设为默认时会取消其他默认项。"""
    if not data.api_key.strip():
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
    _: User = Depends(get_current_user_dep),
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
    _: User = Depends(get_current_user_dep),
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
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """删除大模型配置。"""
    cfg = await db.get(LLMConfig, cfg_id)
    if not cfg:
        raise NotFoundError("配置不存在")
    await db.delete(cfg)
    return {"code": 200, "message": "已删除", "data": {"id": cfg_id}}


# ==================== 会话 ====================
async def _get_owned_session(
    db: AsyncSession, session_id: int, user_id: int
) -> ChatSession:
    """只返回当前用户自己的会话；不存在和越权统一按 404 处理。"""
    session = await db.scalar(
        select(ChatSession).where(
            ChatSession.id == session_id, ChatSession.user_id == user_id
        )
    )
    if session is None:
        raise NotFoundError("会话不存在")
    return session


async def _stale_generation_reason(
    db: AsyncSession, session: ChatSession, elapsed: timedelta
) -> str:
    """给残留的 processing 会话写一段**只有事实**的说明。

    旧文案列了三条硬编码猜测（连接超时/流中断/进程重启），三条都可能不是真因，
    读的人拿不到任何可操作信息。这里只陈述能查到的：等了多久、绑的哪个模型配置、
    有没有落下助手回复。真正的失败原因由 _stream_chat 写进 generation_error，
    走到看门狗说明连那一步都没跑到——通常就是进程被硬杀。
    """
    minutes = int(elapsed.total_seconds() // 60)
    facts = [f"该会话在「处理中」状态停留了约 {minutes} 分钟，期间未记录任何终态"]

    if session.llm_config_id:
        cfg = await db.get(LLMConfig, session.llm_config_id)
        if cfg is not None:
            facts.append(f"绑定模型配置：{cfg.name}（{cfg.provider} / {cfg.model}）")
        else:
            facts.append(f"绑定的模型配置 id={session.llm_config_id} 已被删除")
    else:
        facts.append("未绑定固定模型配置，走的是默认配置 + 故障转移")

    last = await db.scalar(
        select(ChatMessage)
        .where(ChatMessage.session_id == session.id)
        .order_by(ChatMessage.id.desc())
        .limit(1)
    )
    if last is not None and last.role == "assistant":
        facts.append(f"最后一条消息是助手回复（{len(last.content or '')} 字），内容已保留")
    else:
        facts.append("没有落下任何助手回复，模型输出未能保存")

    facts.append(
        "正常的中断/失败现在都会即时写明原因；走到这条说明后端进程在生成期间被强制结束。"
        "状态已解除，可直接重发"
    )
    return " | ".join(facts)


@router.get("/sessions")
async def list_sessions(
    current: User = Depends(get_current_user_dep), db: AsyncSession = Depends(get_db)
):
    """当前用户的会话列表（含消息数）。"""
    result = await db.execute(
        select(ChatSession)
        .where(ChatSession.user_id == current.id)
        .order_by(ChatSession.id.desc())
    )
    sessions = result.scalars().all()
    message_counts = dict(
        (
            await db.execute(
                select(ChatMessage.session_id, func.count(ChatMessage.id))
                .join(ChatSession, ChatSession.id == ChatMessage.session_id)
                .where(ChatSession.user_id == current.id)
                .group_by(ChatMessage.session_id)
            )
        ).all()
    )
    out = []
    repaired_stale = False
    live_ids = chat_runs.live_session_ids()
    for s in sessions:
        generation_status = s.generation_status or "idle"
        generation_error = s.generation_error
        if (
            generation_status == "processing"
            and s.generation_started_at
            # 本进程确实有后台 run 在跑 → 无论跑了多久都不许改判。生成搬到后台之后
            # "超过 10 分钟"不再等于"卡住了"：一次长技能 + 长回答真的能跑那么久，
            # 看门狗在这种情况下改判 failed 是在给一个正常进行中的生成盖假章。
            and s.id not in live_ids
        ):
            started_at = s.generation_started_at
            elapsed = datetime.now(timezone.utc) - started_at
            # 阈值取 10 分钟而非 2 分钟：正常中断/失败/客户端断连现在都会由
            # _stream_chat 与启动清扫立即写终态，看门狗只用来兜"进程被硬杀、
            # 连 lifespan 收尾都没跑"这一种残留。阈值太短会把长回答误判成失败
            # （流式的 read 超时是块间空闲 60s，不限制整段生成时长）。
            if elapsed > timedelta(minutes=10):
                generation_status = "failed"
                generation_error = await _stale_generation_reason(db, s, elapsed)
                s.generation_status = generation_status
                s.generation_error = generation_error
                repaired_stale = True
        out.append(
            {
                "id": s.id,
                "title": s.title,
                "llm_config_id": s.llm_config_id,
                "message_count": message_counts.get(s.id, 0),
                "created_at": s.created_at.isoformat() if s.created_at else None,
                "generation_status": generation_status,
                "generation_error": generation_error,
                "generation_started_at": (
                    s.generation_started_at.isoformat()
                    if s.generation_started_at
                    else None
                ),
                # 本进程内**此刻**有没有后台生成在跑。前端据此决定要不要挂 SSE 补齐输出，
                # 与 generation_status 不是一回事：进程重启后状态位可能还写着 processing，
                # 但那条 run 已经随进程没了（live=False，启动清扫会把状态改判）。
                "live": s.id in live_ids,
            }
        )
    if repaired_stale:
        await db.commit()
    return {"code": 200, "message": "success", "data": out}


class SessionIn(BaseModel):
    title: str = "新对话"
    llm_config_id: int | None = None


@router.post("/sessions")
async def create_session(
    data: SessionIn,
    current: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """新建会话。"""
    s = ChatSession(title=data.title, user_id=current.id, llm_config_id=data.llm_config_id)
    db.add(s)
    await db.flush()
    await db.refresh(s)
    return {
        "code": 200,
        "message": "已创建",
        "data": {
            "id": s.id,
            "title": s.title,
            "message_count": 0,
            "generation_status": "idle",
            "generation_error": None,
            "generation_started_at": None,
            "live": False,
        },
    }


@router.delete("/sessions/{session_id}")
async def delete_session(
    session_id: int,
    current: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """删除会话（级联删除消息，但产物解耦保留：置空 session_id）。"""
    s = await _get_owned_session(db, session_id, current.id)
    if chat_runs.live_run(session_id) is not None:
        raise ConflictError("会话正在生成中，请先停止生成，等待状态收口后再删除")
    # 产物归 Skills，不随会话删除：把产物上的 session_id 置空，
    # 即使外键 SET NULL 未生效（如 SQLite 未开 FK）也保证产物留存。
    await db.execute(
        sa_update(SkillArtifact.__table__)
        .where(SkillArtifact.__table__.c.session_id == session_id)
        .values(session_id=None)
    )
    await db.delete(s)
    return {"code": 200, "message": "已删除", "data": {"id": session_id}}


@router.post("/sessions/{session_id}/reset-generation")
async def reset_generation(
    session_id: int,
    current: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """手动解除会话的「处理中」状态（前端「终止并重置」按钮）。

    存在的意义：即使后端把终态写漏了（进程被硬杀、极端竞态），用户也不必等看门狗
    到点，一键就能继续用这个会话。已生成的消息一律不动，只改状态位。

    生成搬到后台之后，这里**必须先取消 run**：只翻状态位的话，那条后台任务还在跑，
    几秒后它自己的终态又会把 processing/aborted 覆盖回去，用户看到状态自己弹回去。
    """
    s = await _get_owned_session(db, session_id, current.id)
    cancelled = chat_runs.cancel(session_id) is not None
    previous = s.generation_status or "idle"
    if previous != "processing":
        # 已是终态：仅清空状态位，返回原状态供前端提示
        _set_generation_state(s, "idle", None)
        await db.commit()
        return {
            "code": 200,
            "message": "该会话本就不在处理中，已重置",
            "data": {
                "id": session_id,
                "previous_status": previous,
                "cancelled_run": cancelled,
            },
        }

    elapsed = timedelta(0)
    if s.generation_started_at:
        # UTCDateTime 保证出库即带时区，直接减不会 TypeError
        elapsed = datetime.now(timezone.utc) - s.generation_started_at
    if cancelled:
        # 真取消了后台任务：终态由 _stream_chat 的 CancelledError 分支写（它才知道
        # 已经生成了多少字、要不要保留半截回复）。这里绝不能抢着写，否则两边互相覆盖。
        return {
            "code": 200,
            "message": "已终止正在运行的生成",
            "data": {
                "id": session_id,
                "previous_status": previous,
                "elapsed_seconds": round(elapsed.total_seconds()),
                "cancelled_run": True,
                "generation_error": None,
            },
        }
    reason = await _stale_generation_reason(db, s, elapsed)
    _set_generation_state(s, "aborted", f"用户手动终止 | {reason}")
    await db.commit()
    return {
        "code": 200,
        "message": "已终止并重置",
        "data": {
            "id": session_id,
            "previous_status": previous,
            "elapsed_seconds": round(elapsed.total_seconds()),
            "cancelled_run": False,
            "generation_error": s.generation_error,
        },
    }


@router.get("/sessions/{session_id}/stream")
async def attach_session_stream(
    session_id: int,
    from_index: int = Query(0, alias="from", ge=0),
    current: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """重新挂上某会话的后台生成流（切回页面 / 刷新后补齐已产出的内容）。

    `from` 是帧下标：0 = 从头重放（前端切会话时用，最省心且不会漏字），
    大于 0 = 只要增量（网络抖动后续传）。没有 run 时不吊着连接，
    立刻回一帧 ``{"live": false}`` + ``[DONE]``——前端才能把"没在跑"和"在跑"分开，
    而不是靠等超时去猜。
    """
    await _get_owned_session(db, session_id, current.id)
    return StreamingResponse(
        chat_runs.subscribe(session_id, from_index),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


@router.post("/sessions/{session_id}/stop")
async def stop_session_generation(
    session_id: int,
    current: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """停止某会话正在跑的后台生成。

    生成在后台之后，前端 abort 掉 SSE 请求**不再等于**停止生成（那只是退订），
    所以"停止"必须是一个真的服务端动作。已生成的部分照样保留（由 _stream_chat
    的取消分支落库），不做丢弃。
    """
    session = await _get_owned_session(db, session_id, current.id)
    run = chat_runs.cancel(session_id)
    if run is not None:
        return {
            "code": 200,
            "message": "已停止生成（已产出的内容会保留）",
            "data": {"id": session_id, "stopped": True, "run_id": run.run_id},
        }
    # 没有活跃 run。若状态位还挂着 processing，说明那条 run 已随进程重启消失，
    # 顺手解除——不解除的话用户按了停止却什么都没变，只能等看门狗。
    if (session.generation_status or "idle") == "processing":
        _set_generation_state(
            session,
            "aborted",
            "点击停止时后端已没有正在运行的生成任务（后端进程在生成期间重启过），"
            "「处理中」状态已解除，可直接重发",
        )
        await db.commit()
        return {
            "code": 200,
            "message": "后端没有正在运行的生成，已解除「处理中」状态",
            "data": {"id": session_id, "stopped": False, "reset": True},
        }
    return {
        "code": 200,
        "message": "该会话当前没有正在运行的生成",
        "data": {"id": session_id, "stopped": False, "reset": False},
    }


@router.get("/sessions/{session_id}/messages")
async def list_messages(
    session_id: int,
    current: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """会话消息列表。"""
    await _get_owned_session(db, session_id, current.id)
    result = await db.execute(
        select(ChatMessage)
        .where(ChatMessage.session_id == session_id)
        .order_by(ChatMessage.id)
    )
    out = []
    for m in result.scalars().all():
        # 模型字段为 meta（JSON: {"files":[],"kb":[],"skills":[]}）。
        # 同时回 meta（完整）与 attachments（仅 files 的 name，兼容旧前端类型）。
        try:
            meta_obj = json.loads(m.meta) if m.meta else None
        except (TypeError, ValueError):
            meta_obj = None
        out.append(
            {
                "id": m.id,
                "role": m.role,
                "content": m.content,
                "attachments": (
                    [f.get("name") for f in (meta_obj.get("files") or [])]
                    if meta_obj
                    else []
                ),
                "meta": meta_obj,
                # 这一轮真答话的模型与耗时（只有 assistant 消息有值）。
                # model 为 null 表示那一轮没有任何模型连上——前端要照实显示
                #「无模型收口」，不能拿会话绑定的配置名顶上去。
                "model": m.model,
                "provider": m.provider,
                "duration_ms": m.duration_ms,
                "created_at": m.created_at.isoformat() if m.created_at else None,
            }
        )
    return {"code": 200, "message": "success", "data": out}


# ==================== 对话 ====================
class UploadedFileRef(BaseModel):
    """对话引用的文件附件元信息（文件本身已通过 /ai/upload 上传落盘）。"""
    name: str
    url: str  # 相对站点路径，如 /uploads/ai/xxx.bin
    content_type: str | None = None
    size: int = 0


class ChatIn(BaseModel):
    session_id: int | None = None
    content: str
    llm_config_id: int | None = None
    ref_skills: list[str] = []
    ref_kbs: list[int] = []
    files: list[UploadedFileRef] = []  # AI-02：引用已上传的图片/文件
    top_k: int = 5  # 每个引用知识库的检索条数
    stream: bool = False  # True 返回 SSE 流式


@router.post("/upload")
async def upload_chat_file(
    file: UploadFile,
    current: User = Depends(get_current_user_dep),
):
    """AI 对话上传图片/文件（最大 MAX_UPLOAD_SIZE_MB MB，默认 100MB）。

    落盘到 {UPLOAD_DIR}/ai/{uuid前缀}，返回相对 URL 供后续 chat 消息引用。
    大文件分块读取以校验大小，避免一次性 read 占内存。
    """
    max_bytes = settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024
    save_dir = os.path.join(settings.UPLOAD_DIR, "ai")
    os.makedirs(save_dir, exist_ok=True)

    # 生成稳定文件名，保留原始扩展名便于内容类型推断与下载。
    # 扩展名同样先过一遍消毒：Windows 上 ".tx:t" 这种会被当成 NTFS 备用数据流写入。
    ext = os.path.splitext(safe_filename(file.filename, fallback="upload"))[1]
    safe_name = f"{uuid.uuid4().hex}{ext}"
    save_path = safe_join(save_dir, safe_name)

    written = 0
    try:
        with open(save_path, "wb") as f:
            while True:
                chunk = await file.read(1024 * 1024)  # 1MB 块
                if not chunk:
                    break
                written += len(chunk)
                if written > max_bytes:
                    f.close()
                    try:
                        os.remove(save_path)
                    except OSError:
                        pass
                    raise BadRequestError(
                        f"文件超过限制（最大 {settings.MAX_UPLOAD_SIZE_MB}MB）"
                    )
                f.write(chunk)
    except BadRequestError:
        raise
    except Exception as exc:  # noqa: BLE001
        try:
            os.remove(save_path)
        except OSError:
            pass
        raise BadRequestError(f"上传失败：{exc}")

    # 相对站点 URL（main.py 已把 UPLOAD_DIR 挂载到 /uploads）
    rel_url = f"{settings.UPLOAD_PUBLIC_PREFIX.rstrip('/')}/ai/{safe_name}"
    return {
        "code": 200,
        "message": "success",
        "data": {
            "name": file.filename or safe_name,
            "url": rel_url,
            "content_type": file.content_type,
            "size": written,
        },
    }


def _openai_headers(cfg: LLMConfig) -> dict:
    """OpenAI 兼容协议请求头。无 key 的本地推理（Ollama 等）不带 Authorization。"""
    headers = {
        "Content-Type": "application/json",
        "User-Agent": cfg.user_agent or "Prism/1.0",
    }
    api_key = read_api_key(cfg.api_key)
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    return headers


def _anthropic_headers(cfg: LLMConfig) -> dict:
    """Anthropic Messages 协议请求头。与 `_openai_headers` 同一口径：无 key 就不带。

    空 key 必须**省掉整个头**而不是发 `x-api-key: `：cc-switch 本地代理这类反代
    自己注入上游凭据，收到一个空的 x-api-key 会当成"客户端给了错的 Key"直接 401，
    而 401 在 `_call_llm` 里被包成「模型调用失败」，读起来像上游拒绝，
    完全指不到"我们多发了一个空头"这个真因上。
    """
    headers = {
        "anthropic-version": "2023-06-01",
        "Content-Type": "application/json",
        "User-Agent": cfg.user_agent or "Prism/1.0",
    }
    api_key = read_api_key(cfg.api_key)
    if api_key:
        headers["x-api-key"] = api_key
    return headers


def _fallback_text(messages: list[dict], attempted: bool = False) -> str:
    """降级文案。

    两种降级成因必须分开说，否则正文会撒谎：
    - attempted=False：确实没有可用候选（没配 key / 全停用）→ 让用户去加 Key。
    - attempted=True：候选都试过了但一个都没连上（地址不通 / 401 / 502 / 超时）→
      Key 明明配了，还说"未配置 API Key"就是误诊，用户会照着错的方向排查。
    """
    last = messages[-1]["content"] if messages else ""
    if attempted:
        head = (
            "【本地降级模式】已配置的大模型都没能连上，下面不是模型的回答。\n\n"
            f"你刚才说：{last}\n\n"
            "请检查模型配置的 API 地址、Key 和本机网络（代理/防火墙），"
            "具体失败原因见下方诊断。"
        )
        return head
    return (
        "【本地降级模式】当前未配置可用的大模型 API Key，"
        "无法调用真实模型。\n\n"
        f"你刚才说：{last}\n\n"
        "请到「AI 生态 → Skills 市场 → 大模型配置」中添加 API Key 后重试。"
    )


def _cfg_usable(cfg: LLMConfig | None) -> bool:
    """配置是否可作为故障转移候选：存在、enabled、且（需 key 时有 key）。"""
    if not cfg:
        return False
    if getattr(cfg, "enabled", 1) == 0:  # enabled 列可能为 int 0/1
        return False
    if _requires_key(cfg) and not has_api_key(cfg.api_key):
        return False
    return True


async def _failover_candidates(
    db: AsyncSession, primary: LLMConfig | None
) -> list[LLMConfig]:
    """故障转移候选集（§3.1 新能力）。

    顺序：primary（请求指定/会话绑定/默认）起头，其余 enabled 且可用的 LLMConfig
    按用户设定的 priority 升序追加（同优先级下默认项优先、再按 id 升序），去重。
    primary 自身不可用（如需 key 但未配）则不计入，避免把不可用者排第一白白浪费一轮。
    至少返回一条（即便只有 primary 可用，或全部不可用时返回空列表交由降级文案兜底）。
    """
    # 其余 enabled 配置按用户排定的优先级升序；priority 相同再退回原有的 is_default/id 规则
    rows = await db.execute(
        select(LLMConfig)
        .where(LLMConfig.enabled == 1)
        .order_by(
            LLMConfig.priority.asc(),
            LLMConfig.is_default.desc(),
            LLMConfig.id.asc(),
        )
    )
    all_enabled = list(rows.scalars().all())

    candidates: list[LLMConfig] = []
    seen_ids: set[int] = set()

    if _cfg_usable(primary) and primary.id not in seen_ids:
        candidates.append(primary)
        seen_ids.add(primary.id)

    for c in all_enabled:
        if c.id in seen_ids:
            continue
        if _cfg_usable(c):
            candidates.append(c)
            seen_ids.add(c.id)
    return candidates


async def _call_llm_failover(
    db: AsyncSession, primary: LLMConfig | None, messages: list[dict]
) -> tuple[str, LLMConfig | None]:
    """非流式调用带故障转移（§3.1 新能力）。

    逐候选调用，超时/失败自动切下一个；全部失败才回本地降级。
    返回 (reply, used_cfg)；used_cfg 为 None 表示走了降级文案。
    """
    candidates = await _failover_candidates(db, primary)
    failures: list[str] = []

    for cfg in candidates:
        try:
            reply = await _call_llm(cfg, messages)
        except Exception as exc:  # noqa: BLE001
            # _call_llm 内部已 try 包裹，这里的异常极罕见（如 DB 层），仍按失败转移
            failures.append(f"{cfg.name}({cfg.provider}): {type(exc).__name__}")
            continue
        # _call_llm 对「需 key 未配」「调用异常」返回的是降级/失败文案，
        # 用前缀区分：失败文案说明这次调用没真正成功，应继续转移。
        if reply.startswith("【模型调用失败】") or reply.startswith("【本地降级模式】"):
            failures.append(f"{cfg.name}({cfg.provider}): {reply}")
            continue
        return reply, cfg

    # 全部候选失败 → 本地降级文案，附失败摘要便于排查
    if failures:
        summary = "\n".join(failures)
        return (
            _fallback_text(messages, attempted=True)
            + f"\n\n【已尝试 {len(failures)} 个供应商均失败，详情：】\n{summary}",
            None,
        )
    # 没有任何可用候选（没配 key 等）
    return _fallback_text(messages), None


# 显式分段超时，取代此前的 timeout=60 / timeout=120 单值：
# - connect 短：地址写错/网关不通 10 秒就暴露，而不是让用户干等两分钟；
# - read 是"两次收包之间"的空闲上限，流式下天然就是块间空闲看门狗，
#   不限制整段生成时长，长回答不会被腰斩。
_LLM_TIMEOUT = httpx.Timeout(connect=10.0, read=60.0, write=30.0, pool=5.0)

# 上游响应体摘要上限：中转网关的报错通常带 request id，留够长度才能拿去找网关方对账。
_UPSTREAM_DETAIL_LIMIT = 400


class _UpstreamHTTPError(Exception):
    """上游返回 4xx/5xx —— 消息里**必须带响应体**。

    `httpx.Response.raise_for_status()` 抛出的 `HTTPStatusError` 只写状态码与 URL，
    响应体整个丢掉；而中转网关真正的原因全在响应体里：

        {"error":{"code":"one_hub_error","message":"no available channels after
                  filtering (group=svip model=z-ai/glm-5.2)"}}
        {"code":"invalid_auth","message":"无效的令牌"}
        {"error":{"message":"来自上游渠道的报错: bad response status code 403"}}

    丢了它，用户在对话里只看到「模型调用失败 HTTPStatusError: Server error '429
    Too Many Requests' for url ...」—— 既指不到"模型名这个分组没渠道"，也指不到
    "认证头/协议选错了"，只能反复换 Key 瞎试。带上响应体，这两类真因都是一眼可见的。
    """


def _raise_for_upstream(
    resp: httpx.Response, url: str, body: str | None = None
) -> None:
    """4xx/5xx 一律带响应体抛 `_UpstreamHTTPError`；2xx/3xx 什么都不做。

    流式响应必须由调用方先 `await resp.aread()` 把 body 读出来再传进来 —— 流没读完时
    访问 `resp.text` 抛的是 `ResponseNotRead`，那会把真正的错误盖成一个无关异常。
    """
    if resp.status_code < 400:
        return
    detail = " ".join((body if body is not None else resp.text).split())
    raise _UpstreamHTTPError(
        f"上游返回 HTTP {resp.status_code}（{url}）"
        + (f"：{detail[:_UPSTREAM_DETAIL_LIMIT]}" if detail else "")
    )


async def _call_llm(
    cfg: LLMConfig, messages: list[dict]
) -> str:
    """调用 LLM（非流式）。按预设的 protocol 分流：

    - protocol=openai：走 `/chat/completions`（OpenAI / DeepSeek / 通义 / Kimi / GLM /
      豆包 / 硅基流动 / OpenRouter / Ollama / 任意兼容网关，均共用这一分支）。
    - protocol=anthropic：走 Anthropic Messages API `/v1/messages`
      （system 单独传，max_tokens 必填）。

    需要 key 的供应商未配置 api_key 时返回本地降级回复，保证功能可用不报错。
    """
    if not cfg or (_requires_key(cfg) and not has_api_key(cfg.api_key)):
        return _fallback_text(messages)

    protocol = _preset(cfg).get("protocol", "openai")

    try:
        if protocol == "anthropic":
            # Anthropic Messages API：把 OpenAI 风格的 system message 抽出来单独传
            system_parts = [m["content"] for m in messages if m.get("role") == "system"]
            user_msgs = [m for m in messages if m.get("role") in ("user", "assistant")]
            base = _resolve_base_url(cfg, "https://api.anthropic.com")
            url = f"{base}/v1/messages"
            headers = _anthropic_headers(cfg)
            body = {
                "model": cfg.model,
                "max_tokens": 2048,
                "system": "\n\n".join(system_parts) if system_parts else None,
                "messages": [
                    {"role": m["role"], "content": m["content"]} for m in user_msgs
                ],
            }
            # system 为空时不传该字段
            if not body["system"]:
                body.pop("system")
            async with httpx.AsyncClient(
                timeout=_LLM_TIMEOUT, trust_env=trust_env_for(base)
            ) as client:
                resp = await client.post(url, headers=headers, json=body)
                _raise_for_upstream(resp, url)
                data = resp.json()
                # Anthropic 返回 {"content": [{"type":"text","text": "..."}]}
                return "".join(
                    blk.get("text", "")
                    for blk in data.get("content", [])
                    if blk.get("type") == "text"
                )
        else:
            # OpenAI 兼容协议
            base = _resolve_base_url(cfg, "https://api.openai.com/v1")
            url = f"{base}/chat/completions"
            body = {"model": cfg.model, "messages": messages, "stream": False}
            async with httpx.AsyncClient(
                timeout=_LLM_TIMEOUT, trust_env=trust_env_for(base)
            ) as client:
                resp = await client.post(url, headers=_openai_headers(cfg), json=body)
                _raise_for_upstream(resp, url)
                data = resp.json()
                return data["choices"][0]["message"]["content"]
    except _UpstreamHTTPError as exc:
        # 自家异常：消息本身已是完整可读原因，不要再套一层类名
        return f"【模型调用失败】{exc}"
    except Exception as exc:  # noqa: BLE001
        return f"【模型调用失败】{type(exc).__name__}: {exc}"


async def _call_llm_stream(cfg: LLMConfig, messages: list[dict]):
    """流式调用 LLM，逐 token yield 文本片段（非阻塞）。

    - protocol=openai：SSE `stream:true`，每行 `data: {..}`，
      取 `choices[0].delta.content`；末尾 `data: [DONE]`。
    - protocol=anthropic：Anthropic `stream:true`，事件 `content_block_delta`
      取 `delta.text`，`message_stop` 收尾。
    - 需要 key 但未配：走降级文案，按标点切片模拟流式，保证前端流式体验一致。

    yield 出去的每个 chunk 是纯文本增量；调用方负责 SSE 包装。
    """
    if not cfg or (_requires_key(cfg) and not has_api_key(cfg.api_key)):
        for piece in _split_for_stream(_fallback_text(messages)):
            yield piece
        return

    protocol = _preset(cfg).get("protocol", "openai")

    try:
        if protocol == "anthropic":
            system_parts = [m["content"] for m in messages if m.get("role") == "system"]
            user_msgs = [m for m in messages if m.get("role") in ("user", "assistant")]
            base = _resolve_base_url(cfg, "https://api.anthropic.com")
            url = f"{base}/v1/messages"
            headers = _anthropic_headers(cfg)
            body = {
                "model": cfg.model,
                "max_tokens": 2048,
                "stream": True,
                "system": "\n\n".join(system_parts) if system_parts else None,
                "messages": [
                    {"role": m["role"], "content": m["content"]} for m in user_msgs
                ],
            }
            if not body["system"]:
                body.pop("system")
            async with httpx.AsyncClient(
                timeout=_LLM_TIMEOUT, trust_env=trust_env_for(base)
            ) as client:
                async with client.stream("POST", url, headers=headers, json=body) as resp:
                    if resp.status_code >= 400:
                        _raise_for_upstream(
                            resp, url, (await resp.aread()).decode("utf-8", "replace")
                        )
                    async for line in resp.aiter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        data = line[len("data:"):].strip()
                        if data == "[DONE]":
                            return
                        try:
                            evt = json.loads(data)
                        except Exception:  # noqa: BLE001
                            continue
                        if evt.get("type") == "content_block_delta":
                            delta = evt.get("delta", {})
                            if delta.get("type") == "text_delta":
                                yield delta.get("text", "")
        else:
            base = _resolve_base_url(cfg, "https://api.openai.com/v1")
            url = f"{base}/chat/completions"
            body = {"model": cfg.model, "messages": messages, "stream": True}
            async with httpx.AsyncClient(
                timeout=_LLM_TIMEOUT, trust_env=trust_env_for(base)
            ) as client:
                async with client.stream(
                    "POST", url, headers=_openai_headers(cfg), json=body
                ) as resp:
                    if resp.status_code >= 400:
                        _raise_for_upstream(
                            resp, url, (await resp.aread()).decode("utf-8", "replace")
                        )
                    async for line in resp.aiter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        data = line[len("data:"):].strip()
                        if data == "[DONE]":
                            return
                        try:
                            evt = json.loads(data)
                        except Exception:  # noqa: BLE001
                            continue
                        choices = evt.get("choices") or []
                        if choices:
                            delta = choices[0].get("delta", {})
                            piece = delta.get("content")
                            if piece:
                                yield piece
    except _UpstreamHTTPError as exc:
        yield f"\n【模型调用失败】{exc}"
    except Exception as exc:  # noqa: BLE001
        yield f"\n【模型调用失败】{type(exc).__name__}: {exc}"


def _is_bad_piece(p: str) -> bool:
    """首块是否代表调用失败/降级，应触发故障转移而非向客户端下发。"""
    return "【模型调用失败】" in p or "【本地降级模式】" in p


async def _call_llm_stream_failover(
    db: AsyncSession,
    primary: LLMConfig | None,
    messages: list[dict],
    diag: dict | None = None,
    *,
    fallback_on_all_failed: bool = True,
):
    """流式调用带故障转移（§3.1 新能力）。

    策略：逐候选先尝试取首个有效 chunk（连接阶段），连接成功（拿到正常首块）后锁定该候选，
    把首块及剩余 chunks 全部向下游 yield；若首块是失败/降级标记（说明该候选没真正起来），
    切下一个候选；全部失败才流式下发本地降级文案。

    一旦首个正常 chunk 已 yield，该候选后续若中段异常无法再转移（已向客户端输出），
    只能 yield 失败尾注。这与非流式一致：故障转移只在「尚未向客户端输出有效内容前」成立。

    ``diag`` 传入时逐候选登记尝试结果（name/provider/ok/error），并在锁定候选后置
    ``diag["succeeded"]``。调用方据此把"到底是谁挂了、怎么挂的"写进 generation_error，
    而不必去解析正文里的降级文案。

    ``fallback_on_all_failed=False`` 时全挂不吐降级文案、一个字都不 yield，由调用方
    自己决定说什么——技能轮次要的就是这个：正文已经有技能的真实产出，不能被模板文字盖掉。
    """
    attempts: list[dict] = []
    if diag is not None:
        diag.setdefault("attempts", attempts)
        attempts = diag["attempts"]

    def _note(cfg: LLMConfig, ok: bool, error: str = "") -> None:
        attempts.append(
            {"name": cfg.name, "provider": cfg.provider, "ok": ok, "error": error}
        )

    candidates = await _failover_candidates(db, primary)
    if diag is not None:
        diag["candidate_count"] = len(candidates)
    last_failure = ""

    for cfg in candidates:
        it = _call_llm_stream(cfg, messages)
        try:
            first = await it.__anext__()
        except StopAsyncIteration:
            # 空 yield 直接结束（罕见）→ 视为成功但无内容，转下一个更安全
            _note(cfg, False, "未返回任何内容")
            continue
        except Exception as exc:  # noqa: BLE001
            last_failure = f"{cfg.name}({cfg.provider}): {type(exc).__name__}: {exc}"
            _note(cfg, False, f"{type(exc).__name__}: {exc}")
            continue

        if _is_bad_piece(first):
            last_failure = f"{cfg.name}({cfg.provider}): {first.strip()}"
            _note(cfg, False, first.strip().replace("【模型调用失败】", "").replace("【本地降级模式】", "") or "调用失败")
            # 把这个生成器里剩余的失败尾巴排空，避免泄漏
            async for _ in it:
                pass
            continue

        # 首块正常 → 锁定该候选，先下发首块再继续流
        _note(cfg, True)
        if diag is not None:
            diag["succeeded"] = cfg.name
            diag["model"] = cfg.model
        yield first
        try:
            async for piece in it:
                yield piece
        except Exception as exc:  # noqa: BLE001
            # 中段异常：已下发内容无法收回，只能附尾注
            if diag is not None:
                diag["mid_stream_error"] = f"{type(exc).__name__}: {exc}"
            yield f"\n【模型调用失败】{type(exc).__name__}: {exc}"
        return  # 选中候选即结束，不继续下一个

    # 全部候选失败 → 流式下发降级文案
    # attempted 取决于到底有没有真试过：试过了还说"没配 Key"会把用户引到错的排查方向
    if not fallback_on_all_failed:
        return
    fb = _fallback_text(messages, attempted=bool(last_failure or attempts))
    if last_failure:
        fb += f"\n\n【已尝试所有供应商均失败，最后错误：{last_failure}】"
    for piece in _split_for_stream(fb):
        yield piece


def _split_for_stream(text: str) -> list[str]:
    """把降级文案按句号/逗号切片，模拟流式节奏。增量大小可控避免刷屏。"""
    pieces: list[str] = []
    buf = ""
    for ch in text:
        buf += ch
        if ch in "。.，,！!？?\n":
            pieces.append(buf)
            buf = ""
    if buf:
        pieces.append(buf)
    return pieces


# ==================== Skills 正文注入 + 产物自动落库 ====================
_ARTIFACT_TAG = "PRISM-ARTIFACT"  # 模型产出产物用的围栏标记头


async def _skill_runtime_context(db: AsyncSession, skill_names: list[str]) -> dict[str, str]:
    """按技能名查 Skill 表，读 install_path 下的 SKILL.md（回退 description）。

    返回 {name: 正文}；读不到的技能只记名。同时把可生成产物的引导拼在 system_prompt 里。
    """
    ctx: dict[str, str] = {}
    if not skill_names:
        return ctx
    rows = await db.execute(select(Skill).where(Skill.name.in_(skill_names)))
    for s in rows.scalars().all():
        body = _read_skill_body(s)
        if body:
            ctx[s.name] = body
    return ctx


def _read_skill_body(skill: Skill) -> str:
    """Read a root or nested skill manifest, falling back to the description."""
    if skill.install_path:
        root = Path(skill.install_path)
        candidates = [
            root / "SKILL.md",
            root / "skill.md",
            root / "skills" / skill.name / "SKILL.md",
            root / ".agents" / "skills" / skill.name / "SKILL.md",
            root / ".cursor" / "skills" / skill.name / "SKILL.md",
        ]
        candidates.extend(root.glob("skills/*/SKILL.md"))
        candidates.extend(root.glob(".agents/skills/*/SKILL.md"))
        # 顶层一目录一技能的仓库布局（github.com/liyeshunag/skills 就是这种）。
        # 新导入的记录 install_path 已直接指到技能目录，上面第一条就能命中；
        # 这两行是给历史记录兜底——它们的 install_path 还指着仓库根，
        # 少了这层 glob 就只能退到 README.md，把仓库说明当成技能正文喂给模型。
        candidates.extend(root.glob("*/SKILL.md"))
        candidates.extend(root.glob("*/skill.md"))
        candidates.append(root / "README.md")
        for path in candidates:
            if path.is_file():
                try:
                    return path.read_text(encoding="utf-8")
                except OSError:
                    continue
    return (skill.description or "").strip()


SKILL_ARTIFACT_INSTRUCTION = (
    "你可以按要求产出 Skills 运行产物（如生成的测试脚本/配置/数据集等）。"
    "当需要把一个文件作为产物落库时，用如下围栏格式输出（可多个），"
    "中文+原文不要改动围栏内部：\n"
    f"```{_ARTIFACT_TAG}:<文件名>::<content-type>\n<文件内容>\n```\n"
    "示例：\n"
    f"```{_ARTIFACT_TAG}:test_demo.py::text/x-python\nimport pytest\n"
    "def test_ok(): assert True\n```\n"
    "围栏内的文件名不可含换行；content-type 可省略（默认纯文本）。"
)


def _extract_artifacts(reply: str) -> list[dict]:
    """从模型回复中解析 `<ARTIFACT_TAG>:filename::ctype\\n<body>\\n``` 产物块。

    返回 [{filename, content_type, content}]。解析用简单状态机，正则在多语言围栏里不稳。
    """
    out: list[dict] = []
    fence = f"```{_ARTIFACT_TAG}"
    i = 0
    while True:
        idx = reply.find(fence, i)
        if idx < 0:
            break
        # 头行：fence:filename::ctype
        line_end = reply.find("\n", idx)
        if line_end < 0:
            break
        header = reply[idx + len(fence):line_end].strip().strip(":")
        # end fence = 下一个 ``` (从 body 开始找)
        body_start = line_end + 1
        close = reply.find("```", body_start)
        if close < 0:
            break
        body = reply[body_start:close]
        if body.endswith("\n"):
            body = body[:-1]
        # 解析 filename::ctype
        if "::" in header:
            filename, ctype = header.split("::", 1)
        else:
            filename, ctype = header.strip(), ""
        filename = filename.strip()
        if filename:
            out.append(
                {
                    "filename": os.path.basename(filename),
                    "content_type": ctype.strip() or None,
                    "content": body,
                }
            )
        i = close + 3
    return out


async def _persist_artifacts(
    db: AsyncSession,
    artifacts: list[dict],
    *,
    skill_id: int | None,
    session_id: int | None,
    generation_duration_ms: int | None = None,
) -> int:
    """把产物落盘并写入 SkillArtifact 表。返回落库条数。"""
    if not artifacts:
        return 0
    art_dir = os.path.join(settings.UPLOAD_DIR, "artifacts")
    os.makedirs(art_dir, exist_ok=True)
    count = 0
    for a in artifacts:
        data = a["content"].encode("utf-8")
        # 文件名是模型生成的，同样不可信：先压成纯文件名（防 ../ 穿越），
        # 再加 8 位随机前缀防同名覆盖。展示名用压过的那个，和磁盘上的保持一致。
        import secrets

        display_name = safe_filename(a["filename"], fallback="artifact")
        path = safe_join(art_dir, f"art_{secrets.token_hex(4)}_{display_name}")
        with open(path, "wb") as f:
            f.write(data)
        from app.models.ai import SkillArtifact as _SA

        db.add(
            _SA(
                skill_id=skill_id,
                session_id=session_id,
                filename=display_name,
                file_path=path,
                size_bytes=len(data),
                content_type=a["content_type"],
                generation_duration_ms=generation_duration_ms,
            )
        )
        count += 1
    if count:
        await db.flush()
    return count


def _strip_artifact_blocks(reply: str) -> str:
    """把回复中的产物围栏块替换成简短「产物已落库」提示行，避免重复展示内容。"""
    fence = f"```{_ARTIFACT_TAG}"
    out = reply
    # 反复移除首个匹配块
    while True:
        idx = out.find(fence)
        if idx < 0:
            break
        line_end = out.find("\n", idx)
        if line_end < 0:
            break
        close = out.find("```", line_end + 1)
        if close < 0:
            break
        header = out[idx + len(fence):line_end].strip().strip(":")
        fname = header.split("::", 1)[0].strip() if "::" in header else header.strip()
        placeholder = f"📦 产物已落库：{fname}" if fname else "📦 产物已落库"
        # 去 close 后的换行
        end = close + 3
        if end < len(out) and out[end] == "\n":
            end += 1
        out = out[:idx] + placeholder + out[end:]
    return out


SKILL_RESULT_INSTRUCTION = (
    "上面的【技能运行输出】已经**原样实时展示给用户了**，不要整段复述。"
    "请基于它，并结合上面的知识库检索上下文、附件清单与对话历史，给出解读收口："
    "关键结论、异常/风险点、下一步建议；用户问的是什么就先答什么。"
    "输出中不要再包含技能的进度行、日志行。"
)


def _clip_middle(text: str, limit: int) -> str:
    """超长文本取头尾、中间省略。

    技能输出里可能夹着 pip 安装日志这类几百行的噪声，整段喂给模型既烧 token 又
    容易把真正的结论行（通常在最后几行）挤出上下文窗口。头尾都保留是因为两端
    信息密度最高：开头是识别到的技能与输入，结尾是产物落库结果。
    """
    if len(text) <= limit:
        return text
    head = limit * 2 // 3
    tail = limit - head
    return f"{text[:head]}\n...（中间省略 {len(text) - limit} 字）...\n{text[-tail:]}"


async def _build_chat_messages(
    db: AsyncSession,
    session_id: int,
    *,
    content: str,
    ref_skills: list[str],
    files: list,
    ref_kbs: list[int],
    top_k: int,
    skill_output: str | None = None,
    skill_hints: tuple[tuple[str, str], ...] = (),
    skill_error: str | None = None,
) -> list[dict]:
    """组装一次对话要发给模型的 messages（技能分支与纯对话分支共用这一份）。

    历史 + 技能正文 + 附件清单 + 知识库检索上下文四样必须在**同一处**拼装：
    此前技能分支是 `chat()` 里的提前 return，附件与知识库的注入代码写在 return 之后，
    结构上永远到不了——引用了技能的那一轮，知识库和附件等于自动失效，而界面上
    这三个引用看起来完全平级。
    """
    rows = await db.execute(
        select(ChatMessage)
        .where(ChatMessage.session_id == session_id)
        .order_by(ChatMessage.id.desc())
        .limit(20)
    )
    history = list(reversed(rows.scalars().all()))

    system_prompt = "你是自动化测试平台的 AI 助手，擅长接口测试、UI 自动化、性能测试与测试用例设计。"
    if ref_skills:
        skill_context = await _skill_runtime_context(db, ref_skills)
        system_prompt += f"\n已引用技能：{', '.join(ref_skills)}"
        for name, body in skill_context.items():
            system_prompt += f"\n\n【技能 {name} 正文】\n{body}"
        if skill_context:
            system_prompt += f"\n\n{SKILL_ARTIFACT_INSTRUCTION}"

    # AI-02：告知模型用户上传的文件附件清单（文件已落盘，模型可凭名称/类型理解意图；
    #        真多模态需 provider 视觉接口，此处先把"文件可见"打通，留言文字内容由模型解读）。
    if files:
        file_lines = [
            f"- {f.name}（{f.content_type or '未知类型'}，{f.size} 字节，{f.url}）"
            for f in files
        ]
        system_prompt += "\n用户随消息上传了以下文件附件，请理解并据此作答：\n" + "\n".join(file_lines)

    # RAG：真检索引用知识库命中片段，注入 system_prompt 作为上下文（AI-04）
    if ref_kbs:
        rag_parts: list[str] = []
        for kb_id in ref_kbs:
            try:
                res = await search_kb(db, kb_id, content, top_k=top_k)
                ctx = build_rag_context(res.hits)
                if ctx:
                    # warning 也进上下文：索引半迁移时命中会莫名变少，模型至少该知道
                    # "这份上下文是不完整的"，而不是拿半份资料当全部事实来答。
                    head = f"【知识库 #{kb_id}】"
                    if res.warning:
                        head += f"（注意：{res.warning}）"
                    rag_parts.append(f"{head}\n{ctx}")
                elif res.warning:
                    rag_parts.append(f"【知识库 #{kb_id} 未命中】：{res.warning}")
            except Exception as exc:  # noqa: BLE001
                # 单库检索失败不阻断对话（维度不一致会在这里抛，原因照实带给模型）
                rag_parts.append(f"【知识库 #{kb_id} 检索失败】：{exc}")
        if rag_parts:
            system_prompt += "\n\n以下为引用知识库的检索上下文，请据此作答：\n" + "\n\n".join(
                rag_parts
            )
        else:
            system_prompt += "\n已引用知识库但未检索到相关内容。"

    if skill_hints:
        # 引用了本可执行的技能却没触发，必须说清原因，否则"技能没生效"完全静默。
        hint_lines = "\n".join(f"- {name}：需要 {hint}" for name, hint in skill_hints)
        system_prompt += (
            "\n\n用户引用了下列可直接执行的技能，但本次输入不符合它们声明的输入形态，"
            f"因此技能未被执行：\n{hint_lines}\n"
            "如果用户像是想跑这些技能，请在回答里说明正确的输入形态。"
        )

    if skill_output:
        system_prompt += (
            f"\n\n【技能运行输出】\n{_clip_middle(skill_output, 6000)}\n\n{SKILL_RESULT_INSTRUCTION}"
        )

    if skill_error:
        # 技能中途崩了还把输出交给模型时，**必须**告诉模型这份输出是残缺的。
        # 不说的话模型会拿半截数据当完整结论解读一遍，比直接报错更坏：用户看到的是
        # 一段自信的分析，却不知道它建立在跑到一半就中止的数据上。
        system_prompt += f"\n\n【技能执行失败】{skill_error}\n" + (
            "上面那段技能输出是**残缺的**（跑到报错处就中止了）。只解读已经产出的部分，"
            "缺什么就明说缺什么，不要替它补齐、也不要推测本该有的结论；"
            "如果报错信息能看出原因，直接告诉用户原因和下一步怎么办。"
            if skill_output
            else "它一个字都没产出。这一轮按普通对话回答用户，并说明技能没跑起来、报错是什么。"
        )

    messages = [{"role": "system", "content": system_prompt}]
    messages += [{"role": m.role, "content": m.content} for m in history]
    return messages


@router.post("/chat")
async def chat(
    payload: ChatIn,
    current: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """发送消息并获取 AI 回复（非流式）。"""
    # 1) 确定会话（无则自动创建，标题取首句）
    if payload.session_id:
        session = await _get_owned_session(db, payload.session_id, current.id)
        # 同会话不许并排两条生成：两条流会交错写进同一个会话的历史，
        # 终态位也只有一个（谁后写谁说了算）。挡在存用户消息**之前**，
        # 免得被拒的这一发在库里留下一条没人回答的用户消息。
        live = chat_runs.live_run(session.id)
        if live is not None:
            raise ConflictError(
                "该会话正在生成中，请等它结束或先点停止（不同会话可以同时生成）"
            )
        if payload.llm_config_id is not None:
            session.llm_config_id = payload.llm_config_id
    else:
        title = payload.content[:20] or "新对话"
        session = ChatSession(
            title=title, user_id=current.id, llm_config_id=payload.llm_config_id
        )
        db.add(session)
        await db.flush()
        await db.refresh(session)

    # 2) 存用户消息（含附件/引用来源 meta）
    meta = {
        "files": [f.model_dump() for f in payload.files],
        "kb": payload.ref_kbs,
        "skills": payload.ref_skills,
    }
    user_msg = ChatMessage(
        session_id=session.id,
        role="user",
        content=payload.content,
        meta=json.dumps(meta, ensure_ascii=False) if any(meta.values()) else None,
    )
    db.add(user_msg)
    await db.flush()
    _set_generation_state(session, "processing")
    await db.commit()

    # 3) 取模型配置（优先请求指定 → 会话绑定 → 默认）
    cfg = None
    cfg_id = payload.llm_config_id or session.llm_config_id
    if cfg_id:
        cfg = await db.get(LLMConfig, cfg_id)
    if not cfg:
        cfg = await db.scalar(
            select(LLMConfig).where(
                LLMConfig.is_default == 1, LLMConfig.enabled == 1
            )
        )
    if not cfg:
        cfg = await db.scalar(select(LLMConfig).where(LLMConfig.enabled == 1))

    resolution = await resolve_skill_run(db, payload.ref_skills, payload.content)
    executable_skill = resolution.skill

    # 4) 流式：技能（若命中）与模型收口都在同一个生成器里，共用一套终态纪律。
    #    生成器**不**直接当响应体，而是挂成后台 run：响应只是订阅者，客户端断开
    #    （切菜单页、关标签页、刷新）只退订，生成照跑。这就是"离开页面也继续生成"，
    #    也顺带让多个会话能同时生成——并发粒度是会话，一个会话一条 run。
    if payload.stream:
        try:
            chat_runs.start_run(
                session.id,
                _stream_chat(
                    session_id=session.id,
                    cfg=cfg,
                    payload=payload,
                    skill_id=executable_skill.id if executable_skill else None,
                    skill_name=executable_skill.name if executable_skill else None,
                    skill_hints=resolution.hints,
                ),
            )
        except chat_runs.RunAlreadyLive as exc:
            # 上面的 409 守卫到这里之间有 await（查配置、解析技能），两个请求真能挤进来。
            # start_run 的检查是最后一道闸：既然没起成 run，就把刚存下的用户消息撤掉，
            # 别在历史里留一条永远没人回答的提问。
            await db.delete(user_msg)
            await db.commit()
            raise ConflictError(
                "该会话正在生成中，请等它结束或先点停止（不同会话可以同时生成）"
            ) from exc
        return StreamingResponse(
            # from=0：这一发是自己起的 run，从第 0 帧读就是从头读，不会漏掉
            # start_run 到 subscribe 之间那几毫秒里已经产出的帧。
            chat_runs.subscribe(session.id, 0),
            media_type="text/event-stream",
            headers=SSE_HEADERS,
        )

    # 5) 非流式：同样"先跑技能、再交给模型收口"，两条路的语义必须一致，
    #    否则同一次请求换个 stream 开关就得到不同的对话内容。
    generation_started = time.perf_counter()
    # 会话主键先落成普通 int：下面任何一处 rollback 都会把 ORM 属性全置为 expired，
    # 此后 `session.id` 这种裸属性访问会触发一次隐式懒加载——在 async session 里
    # 那是 `MissingGreenlet`，于是终态永远写不进去、会话卡死在 processing。
    session_pk = session.id
    try:
        skill_text = ""
        skill_error: str | None = None
        if executable_skill:
            # 逐行 append 而不是列表推导：技能跑到一半崩掉时，推导式会把已经产出的行
            # 一起丢掉。非流式与流式必须同一套语义——技能失败不毁整轮，把已产出的
            # 部分交给模型解读（execute_skill 另三条中止路径本来就是这么退化的）。
            lines: list[str] = []
            try:
                async for line in execute_skill(
                    db, executable_skill.id, payload.content, session_pk
                ):
                    lines.append(line)
            except Exception as exc:  # noqa: BLE001
                await db.rollback()
                skill_error = f"技能执行失败：{type(exc).__name__}: {exc}"
                # rollback 把 session 上的属性全 expire 了。下面还要读 title、写终态、
                # 发通知，全都是裸属性访问，得先显式 await 一次把它拉回来——留给隐式
                # 懒加载就是 MissingGreenlet。行早就没了（产物写一半必须回滚），
                # 但会话行本身在第 2 步就 commit 过，refresh 一定拿得到。
                await db.refresh(session)
            skill_text = "\n".join(lines)

        messages = await _build_chat_messages(
            db,
            session_pk,
            content=payload.content,
            ref_skills=payload.ref_skills,
            files=payload.files,
            ref_kbs=payload.ref_kbs,
            top_k=payload.top_k,
            skill_output=skill_text or None,
            skill_hints=resolution.hints,
            skill_error=skill_error,
        )
        reply, used_cfg = await _call_llm_failover(db, cfg, messages)
        if skill_error:
            # 技能崩了这件事要进正文，别只留在 generation_error 里：这条回复会被
            # 当成历史带进下一轮，读到它的人（和模型）都得知道数据是残缺的。
            note = (
                f"（{skill_error}。以上是中止前的技能原始输出。）"
                if skill_text
                else f"（{skill_error}，已回退到模型对话。）"
            )
            head = f"{skill_text}\n\n{note}" if skill_text else note
            reply = f"{head}\n\n" + (reply if used_cfg else _MODEL_UNAVAILABLE_NOTE)
        elif skill_text:
            # 技能已经真跑出结果了，这时候再把"本地降级文案"接在后面等于用一段假回答
            # 盖掉真产出；换成一句实话，正文仍以技能输出为准。
            reply = skill_text + "\n\n" + (
                reply if used_cfg else _MODEL_UNAVAILABLE_NOTE
            )
        generation_duration_ms = round((time.perf_counter() - generation_started) * 1000)
        artifacts = _extract_artifacts(reply)
        if artifacts:
            await _persist_artifacts(
                db,
                artifacts,
                skill_id=None,
                session_id=session.id,
                generation_duration_ms=generation_duration_ms,
            )
            reply = _strip_artifact_blocks(reply)

        # 6) 存 AI 回复（连同"谁答的、答了多久"）
        #    used_cfg 为 None 时 model/provider 必须留空：那一轮正文是本地降级文案或
        #    技能原始输出，写上 cfg.model 等于给一次没调模型的生成发张模型的凭证。
        ai_msg = ChatMessage(
            session_id=session.id,
            role="assistant",
            content=reply,
            model=used_cfg.model if used_cfg else None,
            provider=used_cfg.provider if used_cfg else None,
            duration_ms=generation_duration_ms,
        )
        db.add(ai_msg)
        # 与流式同一套分档：技能挂了且模型也没接住 = failed；模型接住了 = completed
        # 但把技能为什么挂留在 generation_error 里（否则事后查不出技能崩过）。
        if skill_error and not used_cfg:
            nonstream_status = "failed"
        else:
            nonstream_status = "completed"
        _set_generation_state(session, nonstream_status, skill_error or None)
        await db.commit()
        await db.refresh(ai_msg)
        # 非流式的成功收口没走 _mark_generation_state，通知得在这里自己发一次
        await _notify_generation(session, nonstream_status, session.generation_error)
    except asyncio.CancelledError:
        # 非流式也会被客户端断连取消（CancelledError 继承 BaseException，
        # 下面的 except Exception 抓不到），同样只能派独立任务落终态。
        finalize_generation_detached(
            session_pk, "aborted", "生成被中断：客户端在模型返回前断开了连接"
        )
        raise
    except Exception as exc:  # noqa: BLE001
        await db.rollback()
        # 用 session_pk 而不是 session.id：rollback 刚把属性 expire 掉，这里再读
        # session.id 会撞 MissingGreenlet——写终态的最后一道闸自己先挂了，
        # 会话就永久停在 processing。
        await _mark_generation_state(
            db, session_pk, "failed", f"{type(exc).__name__}: {exc}"
        )
        raise

    return {
        "code": 200,
        "message": "success",
        "data": {
            "session_id": session.id,
            "session_title": session.title,
            "reply": reply,
            "message_id": ai_msg.id,
            # 只报真答了这一轮的配置：used_cfg 为 None 说明走了降级/未调用成功，
            # 这时回落到 cfg 会把"试过的模型"写成"回答你的模型"。
            "model": used_cfg.model if used_cfg else None,
            "provider": used_cfg.provider if used_cfg else None,
        },
    }


_MODEL_UNAVAILABLE_NOTE = (
    "（以上为技能原始输出。当前没有可用的大模型配置，这一轮没有模型解读收口——"
    "到「AI 能力 → 大模型配置」启用一条并填好 Key 即可。）"
)


def _model_skipped_note(diag: dict) -> str:
    """技能已跑完、但模型收口没成时给用户的实话。

    刻意**不**复用 `_fallback_text` 的降级文案：技能已经产出了真实结果，再接一段
    "看着像回答"的模板文字，等于用假回答盖住真产出，用户还以为那就是模型的解读。
    """
    attempts = diag.get("attempts") or []
    if not attempts:
        return _MODEL_UNAVAILABLE_NOTE
    last = next((a.get("error") for a in reversed(attempts) if a.get("error")), "")
    tail = f"：{last}" if last else "。"
    return (
        f"（以上为技能原始输出。已尝试 {len(attempts)} 个大模型配置但都没连上，"
        f"这一轮没有模型解读收口{tail}）"
    )


async def _stream_chat(
    *,
    session_id: int,
    cfg: LLMConfig | None,
    payload: ChatIn,
    skill_id: int | None = None,
    skill_name: str | None = None,
    skill_hints: tuple[tuple[str, str], ...] = (),
):
    """SSE 流式：技能前奏（可选）→ 模型收口 → 落库 → diag 帧。

    技能与纯对话合成同一个生成器，是为了让两者共用**同一套**终态纪律与同一帧诊断。
    此前技能走独立生成器，代价是：它不发 diag 帧（前端只能挂着上一轮的"实际使用 xxx"）、
    头帧却照报 `cfg.model`（那个模型这一轮根本没被调用），而附件与知识库注入的代码
    写在提前 return 之后、结构上永远到不了。

    用独立 db session 贯穿流式（请求 session 在 StreamingResponse 发送时已结束）：
    该 session 既用于查故障转移候选集，也在末尾复用落库。
    SSE 数据格式：``data: {"txt": "..."}\\n\\n``，结束发 ``data: [DONE]``。

    终态落库的铁律：**每条退出路径都必须写终态**，否则会话永久 processing。
    中断路径（CancelledError / GeneratorExit）不能在本任务里 await 写库，
    统一走 ``finalize_generation_detached``；``finally`` 兜底补写漏网路径。
    """
    from app.database import async_session_maker

    skill_pieces: list[str] = []  # 技能原始输出（已实时下发）
    collected: list[str] = []  # 模型收口部分
    # 技能运行期失败的实话。非 None 时这一轮仍继续往下走（模型收口 + 落库），
    # 它只决定"要不要留痕、终态记什么"，不再是提前 return 的开关。
    skill_error: str | None = None
    used_model = cfg.model if cfg else None
    # 逐候选诊断：谁试过、成没成、错在哪。故障转移全挂时写进 generation_error。
    diag: dict = {}
    terminal_written = False

    def _diag_frame() -> str:
        skill_text = "".join(skill_pieces)
        return _sse(
            {
                "diag": {
                    "succeeded": diag.get("succeeded"),
                    # 只有真连上了才报 model：全挂时回落到 used_model 会把"尝试过的模型名"
                    # 写成"回答你的模型"，正文其实是本地降级文案——又是一句好看的假话。
                    # succeeded 为空时置 None，消费方只能去看 attempts。
                    "model": diag.get("model") if diag.get("succeeded") else None,
                    "attempts": diag.get("attempts") or [],
                    # 候选集大小：区分"一条可用配置都没有"和"这一轮压根没走到模型调用"。
                    # 少了它，前端只能凭 attempts 为空一律说"没有已启用的配置"——而库里
                    # 明明有两条启用着的，这句假话会把人推去查一个不存在的配置问题。
                    # None = 没走到调用（技能阶段就中止过）；0 = 真的一条可用的都没有。
                    "candidate_count": diag.get("candidate_count"),
                    "chars": len(skill_text) + sum(len(p) for p in collected),
                    "duration_ms": round((time.perf_counter() - generation_started) * 1000),
                    # 技能轮次的诊断必须自报家门：没有这两个字段，前端看到
                    # succeeded=None 只会说"返回的是本地降级文案"——而正文其实是
                    # 技能跑出来的真东西。
                    # 技能崩了但一个字没产出时也要报名字：否则前端只能说"没跑技能"，
                    # 而实际上它跑了、还崩了，用户看不到该去修哪。
                    "skill": skill_name if (skill_pieces or skill_error) else None,
                    "skill_chars": len(skill_text),
                    # 技能中途失败的原因。前端凭它把"技能已执行"改口成"技能中途失败"，
                    # 并且不再把这一轮的缺失归到模型配置上。
                    "skill_error": skill_error,
                }
            }
        )

    # 先发会话上下文，前端可立即绑定消息归属（model 先用 primary，转移后由 diag 帧回更）
    yield _sse({"session_id": session_id, "model": used_model})
    generation_started = time.perf_counter()

    # 独立 session 贯穿流式：故障转移候选查询 + 末尾落库复用
    async with async_session_maker() as db:
        # ---- 技能前奏：逐行实时下发 ----
        if skill_id is not None:
            try:
                async for line in execute_skill(db, skill_id, payload.content, session_id):
                    piece = line + "\n"
                    skill_pieces.append(piece)
                    yield _sse({"txt": piece})
                # 技能产物在这里就 commit：它是独立于"模型有没有解读成功"的既成事实，
                # 留到末尾一起提交的话，后面模型出错走 rollback 会把已落库的产物记录
                # 一起抹掉，磁盘上却留着文件。
                await db.commit()
            except (asyncio.CancelledError, GeneratorExit):
                # 后台 run 化之后，客户端断开**不再**取消生成（chat_runs.subscribe 只退订）。
                # 能走到这里的只有：用户点了停止、或后端进程正在关停。文案照实说，
                # 别再写"客户端断开"——那会把一次主动停止说成网络问题。
                finalize_generation_detached(
                    session_id,
                    "aborted",
                    f"技能执行被停止（手动停止或后端进程关停）| 已输出 "
                    f"{sum(len(p) for p in skill_pieces)} 字",
                    "".join(skill_pieces).rstrip() or None,
                    _reply_stats(
                        diag, round((time.perf_counter() - generation_started) * 1000)
                    ),
                )
                terminal_written = True
                raise
            except Exception as exc:  # noqa: BLE001
                # 技能运行期失败**不再终止整轮**。
                #
                # 原来这里是 `_mark_generation_state(failed)` + return，代价是：已经流出去的
                # 技能原始输出（实测 6163 字真实产出）既不落库也不交给模型，刷新即失，
                # 库里那条用户提问永远没有回复；界面上还只剩一句 RuntimeError。
                # 而同一个 execute_skill 的另三条中止路径（技能不存在 / 无契约 / 输入不符）
                # 走的都是"已回退到模型对话"——四条路里只有这条硬中断，不一致的正是这条。
                #
                # rollback 是必须的：产物落库与文件拷贝在 execute_skill 里可能已写了一半。
                # 之后这个 db 还要继续用（查候选、落库），rollback 只结束当前事务，不影响。
                await db.rollback()
                skill_error = f"技能执行失败：{type(exc).__name__}: {exc}"
                note = (
                    f"\n（{skill_error}。以上是中止前的技能原始输出，下面交给模型就这部分解读。）\n"
                    if skill_pieces
                    else f"\n（{skill_error}，已回退到模型对话。）\n"
                )
                collected.append(note)
                yield _sse({"txt": note})

        # ---- 模型收口：技能原始输出 + 知识库命中 + 附件清单 + 历史一起交给模型 ----
        try:
            messages = await _build_chat_messages(
                db,
                session_id,
                content=payload.content,
                ref_skills=payload.ref_skills,
                files=payload.files,
                ref_kbs=payload.ref_kbs,
                top_k=payload.top_k,
                skill_output="".join(skill_pieces).strip() or None,
                skill_hints=skill_hints,
                skill_error=skill_error,
            )
            if skill_pieces:
                collected.append("\n")
                yield _sse({"txt": "\n"})
            async for piece in _call_llm_stream_failover(
                db,
                cfg,
                messages,
                diag,
                # 技能轮次不要降级文案：宁可说"没模型解读"，也不能拿模板文字冒充解读。
                fallback_on_all_failed=not skill_pieces,
            ):
                collected.append(piece)
                yield _sse({"txt": piece})
            if skill_pieces and not diag.get("succeeded"):
                note = _model_skipped_note(diag)
                collected.append(note)
                yield _sse({"txt": note})
        except (asyncio.CancelledError, GeneratorExit):
            # 只有「手动停止」或后端关停会到这（客户端断开已不再取消后台 run）。
            # GeneratorExit 是 BaseException 子类，`except Exception` 抓不到，必须显式列出。
            # 此处一个 await 都不能有，也不能再 yield（生成器已在关闭中）。
            finalize_generation_detached(
                session_id,
                "aborted",
                _generation_error_text(
                    "生成已被停止（手动停止或后端进程关停，模型侧未报错）",
                    diag,
                    skill_pieces + collected,
                ),
                "".join(skill_pieces + collected).rstrip() or None,
                _reply_stats(
                    diag, round((time.perf_counter() - generation_started) * 1000)
                ),
            )
            terminal_written = True
            raise
        except Exception as exc:  # noqa: BLE001
            await db.rollback()
            error = _generation_error_text(
                f"流式生成异常：{type(exc).__name__}: {exc}", diag, skill_pieces + collected
            )
            await _mark_generation_state(db, session_id, "failed", error)
            terminal_written = True
            yield _sse({"error": error})
            yield _diag_frame()
            yield "data: [DONE]\n\n"
            return

        # 先落库完整回复，再发结束标记。前端收到 [DONE] 后会立即刷新消息，
        # 若顺序相反会出现流式内容瞬间消失、列表暂时缺少最新回复。
        full = ("".join(skill_pieces) + "".join(collected)).rstrip()
        # 所有候选都没连上：正文里是本地降级文案，状态必须记 failed 并带上逐候选原因，
        # 否则前端只看到一段"看着像回答"的文字，完全不知道模型根本没被调用到。
        model_ok = bool(diag.get("succeeded"))
        attempted = bool(diag.get("attempts"))
        # 耗时上移出 `if full:`：它是"这一轮花了多久"，空回复那一轮同样花了时间，
        # 而且下面写助手消息时要用同一个数，不能各算一遍算出两个值。
        generation_duration_ms = round((time.perf_counter() - generation_started) * 1000)
        try:
            visible_reply = full
            if full:
                artifacts = _extract_artifacts(full)
                if artifacts:
                    await _persist_artifacts(
                        db,
                        artifacts,
                        skill_id=skill_id,
                        session_id=session_id,
                        generation_duration_ms=generation_duration_ms,
                    )
                    visible_reply = _strip_artifact_blocks(full)
                db.add(
                    ChatMessage(
                        session_id=session_id,
                        role="assistant",
                        content=visible_reply,
                        # 谁答的、答了多久，跟正文一起落库；model 为 NULL = 没连上任何配置
                        **_reply_stats(diag, generation_duration_ms),
                    )
                )
            session = await db.get(ChatSession, session_id)
            terminal_status: str | None = None
            if session is not None:
                if skill_error and not model_ok:
                    # 技能挂了、模型也没接住：这一轮确实没交付东西，记 failed。
                    # （哪怕留着半截原始输出——那是"有残骸"，不是"生成成功"。）
                    _set_generation_state(
                        session,
                        "failed",
                        _generation_error_text(
                            f"{skill_error}；模型收口也没成"
                            + ("（所有已启用配置都没连上）" if attempted else "（没有可用的大模型配置）"),
                            diag,
                            collected,
                        ),
                    )
                    terminal_status = "failed"
                elif skill_error:
                    # 技能挂了但模型接住了：正文里有真解读，这一轮算完成。
                    # 技能为什么挂必须留痕，否则事后只看到一段"模型自己写的"回答，
                    # 查不出技能其实崩了。
                    _set_generation_state(
                        session,
                        "completed",
                        _generation_error_text(
                            f"{skill_error}；已由模型就已产出的部分解读收口",
                            diag,
                            collected,
                        ),
                    )
                    terminal_status = "completed"
                elif skill_pieces and not model_ok:
                    # 技能真跑出了结果，这一轮不算失败；但"少了模型解读"必须留痕，
                    # 否则事后只能看到一条内容偏短的回复，查不出为什么没有解读。
                    _set_generation_state(
                        session,
                        "completed",
                        _generation_error_text(
                            "技能已执行完成，但这一轮缺少模型解读收口"
                            + ("（所有已启用配置都没连上）" if attempted else "（没有可用的大模型配置）"),
                            diag,
                            collected,
                        ),
                    )
                    terminal_status = "completed"
                elif attempted and not model_ok:
                    _set_generation_state(
                        session,
                        "failed",
                        _generation_error_text(
                            "所有已启用的模型配置都没连上，返回的是本地降级文案",
                            diag,
                            collected,
                        ),
                    )
                    terminal_status = "failed"
                else:
                    _set_generation_state(session, "completed")
                    terminal_status = "completed"
            await db.commit()
            terminal_written = True
            # 流式成功收口同样没走 _mark_generation_state；错误文案直接回读刚写进
            # session 的那份，别在这里重拼一遍（两份文案必然漂移）。
            if session is not None and terminal_status:
                await _notify_generation(
                    session, terminal_status, session.generation_error
                )
        except Exception as exc:  # noqa: BLE001
            await db.rollback()
            error = f"回复保存失败：{type(exc).__name__}: {exc}"
            await _mark_generation_state(db, session_id, "failed", error)
            terminal_written = True
            yield _sse({"error": error})
        finally:
            # 兜底：上面每条路径都该写过终态；真漏了也绝不留 processing 给看门狗猜。
            if not terminal_written:
                finalize_generation_detached(
                    session_id, "failed", "生成提前结束且未记录终态（已由兜底补写）"
                )

        # 末尾补一帧诊断，前端可直接显示"实际用了哪个供应商 / 试了几个"
        yield _diag_frame()
        yield "data: [DONE]\n\n"


def _sse(obj: dict) -> str:
    """把 dict 包成一条 SSE data 帧。"""
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"
