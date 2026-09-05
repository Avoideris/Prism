"""cc-switch 供应商导入的解析层（纯函数：无 DB、无 HTTP、无文件 IO）。

放在 services 而不是路由里的理由同 `llm_presets.py`：解析规则要能被单测直接喂假数据，
不该为了测一个字段映射去起 FastAPI。文件 IO（开 SQLite、路径校验）留在 `ai.py`。

只有两类 app_type 能一比一落到 Prism 的大模型配置上，因为两者都是 Anthropic Messages 形态：

  claude    settings_config = {"env": {ANTHROPIC_BASE_URL, ANTHROPIC_AUTH_TOKEN, ANTHROPIC_MODEL, …}}
  openclaw  settings_config = {"baseUrl", "apiKey", "api": "anthropic-messages", "models": [...]}

其余的**列出来并写明原因**，不静默丢（静默丢会让"导入了 9 条"读起来像"全都导了"）：

  codex          settings_config.config 是 TOML，且 wire_api="responses" —— 那是 OpenAI
                 Responses API，Prism 只有 /chat/completions 与 /v1/messages 两条分支
  gemini         Prism 无 Gemini 协议分支
  claude-desktop 与 claude 条目是同一批中转的桌面端副本，导进来只是重复项

按"字段存在性"读，不按 schema 版本读：cc-switch 自己就带 `common_config_legacy_migrated_v1`
这类迁移标记，说明它的 schema 变过、以后还会变。缺字段就跳过并记原因，不抛异常。
"""
from __future__ import annotations

import json
from typing import Any, Iterable

# 能落成 Prism 配置的 app_type（都是 Anthropic Messages 形态）
SUPPORTED_APP_TYPES: tuple[str, ...] = ("claude", "openclaw")

# 导入后落在哪条预设上：见 llm_presets.LLM_PROVIDER_PRESETS 的 claude_compatible
TARGET_PROVIDER = "claude_compatible"

_SKIP_BY_APP_TYPE = {
    "codex": "Codex 走 OpenAI Responses 协议（wire_api=responses），Prism 暂无这条调用分支",
    "gemini": "Gemini 协议 Prism 暂不支持（没有对应调用分支）",
    "claude-desktop": "与 claude 条目重复（同一批中转的桌面端副本）",
}

# 模型名的取值顺序：显式 ANTHROPIC_MODEL 优先，其次几个按档位设的默认模型
_MODEL_ENV_KEYS = (
    "ANTHROPIC_MODEL",
    "ANTHROPIC_DEFAULT_OPUS_MODEL",
    "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL",
    "ANTHROPIC_DEFAULT_FABLE_MODEL",
)
_KEY_ENV_KEYS = ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY")
_BASE_ENV_KEYS = ("ANTHROPIC_BASE_URL",)

# 导入项的优先级基数：刻意排在现有配置（默认 100）之后 —— 导入不该抢用户现有
# 配置的故障转移次序。步长 10 与 `reorder_llm_configs` 一致，便于以后手动插队。
_PRIORITY_IN_QUEUE = 200
_PRIORITY_OTHER = 500
_PRIORITY_STEP = 10


def mask_key(key: str | None) -> str:
    """密钥掩码：只留前 6 位与长度。预览接口一律走它，绝不回显明文。"""
    value = (key or "").strip()
    if not value:
        return ""
    return f"{value[:6]}…（{len(value)} 位）"


def normalize_base_url(url: str | None, protocol: str = "anthropic") -> str:
    """地址归一：去尾斜杠；Anthropic 形态额外剥掉尾部 `/v1`。

    与 `llm_presets.resolve_base_url` 是同一条规则的两处落点：这里在**入库前**归一，
    那里在**运行期**兜底（手填地址一样会踩）。两处都做，不指望对方。
    """
    value = (url or "").strip().rstrip("/")
    if value and protocol == "anthropic" and value.lower().endswith("/v1"):
        value = value[: -len("/v1")].rstrip("/")
    return value


def _loads(raw: Any) -> dict:
    """settings_config / meta 可能是 JSON 文本也可能已是 dict，两种都吃。"""
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _first(mapping: dict, keys: Iterable[str]) -> str:
    for k in keys:
        v = mapping.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def _blocked(row: dict, ref: str, name: str, app_type: str, reason: str) -> dict:
    return {
        "ref": ref,
        "app_type": app_type,
        "name": name,
        "provider": TARGET_PROVIDER,
        "model": "",
        "base_url": "",
        "api_key": "",
        "user_agent": None,
        "in_failover_queue": bool(row.get("in_failover_queue")),
        "sort_index": row.get("sort_index"),
        "importable": False,
        "reason": reason,
    }


def parse_provider_row(row: dict) -> dict:
    """单条 providers 行 → 导入候选项（含 api_key 明文，**调用方负责掩码后再出网**）。"""
    app_type = (row.get("app_type") or "").strip()
    name = (row.get("name") or "").strip() or "(未命名)"
    ref = f"{row.get('id') or ''}@{app_type}"

    if app_type in _SKIP_BY_APP_TYPE:
        return _blocked(row, ref, name, app_type, _SKIP_BY_APP_TYPE[app_type])
    if app_type not in SUPPORTED_APP_TYPES:
        return _blocked(row, ref, name, app_type, f"未知的 app_type「{app_type}」，不确定协议形态")

    cfg = _loads(row.get("settings_config"))
    meta = _loads(row.get("meta"))

    if app_type == "claude":
        env = cfg.get("env") if isinstance(cfg.get("env"), dict) else {}
        base_url = _first(env, _BASE_ENV_KEYS)
        api_key = _first(env, _KEY_ENV_KEYS)
        model = _first(env, _MODEL_ENV_KEYS)
    else:  # openclaw：已经是结构化的
        api_shape = (cfg.get("api") or "").strip().lower()
        if api_shape and api_shape != "anthropic-messages":
            return _blocked(
                row, ref, name, app_type,
                f"openclaw 条目的 api 形态是「{api_shape}」，不是 anthropic-messages",
            )
        base_url = (cfg.get("baseUrl") or "").strip()
        api_key = (cfg.get("apiKey") or "").strip()
        models = cfg.get("models") if isinstance(cfg.get("models"), list) else []
        model = ""
        for m in models:
            if isinstance(m, dict) and (m.get("id") or m.get("name")):
                model = str(m.get("id") or m.get("name")).strip()
                break

    base_url = normalize_base_url(base_url)
    user_agent = meta.get("customUserAgent")
    user_agent = user_agent.strip() if isinstance(user_agent, str) and user_agent.strip() else None

    item = {
        "ref": ref,
        "app_type": app_type,
        "name": name,
        "provider": TARGET_PROVIDER,
        "model": model,
        "base_url": base_url,
        "api_key": api_key,
        "user_agent": user_agent,
        "in_failover_queue": bool(row.get("in_failover_queue")),
        "sort_index": row.get("sort_index"),
        "importable": True,
        "reason": "",
    }

    # 缺任何一项就调不通，宁可挡在门外也不要导进来一条"看着有、一用就报错"的配置
    missing = []
    if not base_url:
        missing.append("API 地址")
    if not api_key:
        missing.append("API Key")
    if not model:
        missing.append("模型名")
    if missing:
        item["importable"] = False
        item["reason"] = (
            f"cc-switch 里缺{'、'.join(missing)}，导入后无法调用；"
            "请先在 cc-switch 里补齐，或在本页手动新增"
        )
    return item


def assign_priorities(items: list[dict]) -> list[dict]:
    """按 cc-switch 的故障转移队列填 Prism 的 priority（就地改，返回同一列表）。

    在队列里的排前面（队列内按 sort_index 升序，NULL 视为 0 后按名称稳定排），
    不在队列里的统一排到 500 段。cc-switch 的 sort_index 允许全为 NULL，
    所以不能只靠它——否则同段配置的次序会随查询顺序漂。
    """
    importable = [i for i in items if i["importable"]]
    in_queue = sorted(
        (i for i in importable if i["in_failover_queue"]),
        key=lambda i: (i["sort_index"] if isinstance(i["sort_index"], int) else 0, i["name"]),
    )
    others = sorted(
        (i for i in importable if not i["in_failover_queue"]),
        key=lambda i: (i["sort_index"] if isinstance(i["sort_index"], int) else 0, i["name"]),
    )
    for base, group in ((_PRIORITY_IN_QUEUE, in_queue), (_PRIORITY_OTHER, others)):
        for n, item in enumerate(group):
            item["priority"] = base + n * _PRIORITY_STEP
    for item in items:
        item.setdefault("priority", _PRIORITY_OTHER)
    return items


def parse_rows(rows: Iterable[dict], app_types: Iterable[str] | None = None) -> list[dict]:
    """providers 行集 → 导入候选清单。

    `app_types` 用来收窄扫描范围；**被收窄掉的条目连行都不出现**（与"解析后判定不可导入"
    是两回事，后者要出现在清单里带原因）。默认只看 SUPPORTED_APP_TYPES 以外的也一并列出，
    好让预览页把"为什么只有 9 条能导"讲清楚。
    """
    wanted = {t.strip() for t in app_types} if app_types else None
    items = [
        parse_provider_row(row)
        for row in rows
        if wanted is None or (row.get("app_type") or "").strip() in wanted
    ]
    items.sort(key=lambda i: (not i["importable"], i["app_type"], i["name"]))
    return assign_priorities(items)


def parse_legacy_json(text: str) -> list[dict]:
    """老版 cc-switch 的 `config.json` → 伪 providers 行集。

    老版本的层级结构在不同版本间变过（v2/v3 的 key 都不一样），所以这里**不认结构、
    只认形态**：递归走一遍 JSON，凡是长得像供应商的对象就收下——
      - 带 `settings_config`（新形态的导出）
      - 或 `env.ANTHROPIC_BASE_URL`（claude 形态）
      - 或 `baseUrl` + `apiKey`（openclaw 形态）
    app_type 从所在层级的 key 推断（claude / codex / gemini …），推不出来按 claude 处理
    ——老版 cc-switch 只管 Claude Code，这是它唯一的形态。
    """
    try:
        root = json.loads(text)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"不是合法 JSON：{exc}") from exc

    rows: list[dict] = []

    def looks_like_provider(node: dict) -> bool:
        if "settings_config" in node or "settingsConfig" in node:
            return True
        env = node.get("env")
        if isinstance(env, dict) and any(k in env for k in _BASE_ENV_KEYS):
            return True
        return bool(node.get("baseUrl")) and bool(node.get("apiKey"))

    def walk(node: Any, app_type: str, key: str | None) -> None:
        if isinstance(node, list):
            for child in node:
                walk(child, app_type, key)
            return
        if not isinstance(node, dict):
            return
        current = key if key in ("claude", "codex", "gemini", "openclaw", "claude-desktop") else app_type
        if looks_like_provider(node):
            settings = node.get("settings_config") or node.get("settingsConfig")
            if settings is None:
                # 形态自身就是 settings_config（env / baseUrl 直挂在这一层）
                settings = {k: v for k, v in node.items() if k in ("env", "baseUrl", "apiKey", "api", "models")}
            rows.append(
                {
                    "id": node.get("id") or node.get("name") or f"legacy-{len(rows)}",
                    "app_type": current,
                    "name": node.get("name") or node.get("id") or "(未命名)",
                    "settings_config": settings,
                    "meta": node.get("meta") or {},
                    "in_failover_queue": bool(node.get("in_failover_queue") or node.get("inFailoverQueue")),
                    "sort_index": node.get("sort_index") if isinstance(node.get("sort_index"), int) else None,
                }
            )
            return  # 认出来就不再往里钻，避免把 models[] 里的条目也当供应商
        for k, v in node.items():
            walk(v, current, k)

    walk(root, "claude", None)
    return rows
