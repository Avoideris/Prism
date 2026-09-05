"""大模型供应商预设：protocol / 兜底 base_url / 是否需要 key。

从 `app/api/v1/ai.py` 下沉到服务层，因为**知识库向量化**也要按同一套预设解析
base_url 与 protocol（§3.2 的向量模型现在绑到 §3.1 的大模型配置上）。
留在路由里的话，`app/services/knowledge.py` 只能反过来 import 路由 —— 而
`app/api/v1/ai.py` 本身又 import 了 services.knowledge，会直接成环。

这里只放**纯数据与纯函数**：没有 DB、没有 HTTP。"按用户输入反查供应商"那套匹配
逻辑仍留在 ai.py，它是路由层的入参解析，与本模块的"取预设"不是一件事。
"""
from __future__ import annotations

from app.models.ai import LLMConfig


# protocol 决定走哪条调用分支：
# - "openai"    → /chat/completions（OpenAI 兼容，绝大多数国内外供应商与本地推理都属于这类）
# - "anthropic" → /v1/messages
# 新增 OpenAI 兼容供应商只需在此追加一条，_call_llm / _call_llm_stream 无需改动。
#
# auth_header / api_format 用于「按用户输入反查供应商」：用户只填了 base_url / api_key /
# 认证字段 / api 格式时，按下述标识匹配预设，套用对应 protocol 与兜底 base_url。
#
# matchable=False 表示**不参与反查候选**：这类预设的地址是用户自己的（中转域名、
# 127.0.0.1），没有可识别指纹。放进候选只有坏处——x-api-key / v1/messages 会从
# "唯一命中 claude"退化成兜底，而 127.0.0.1 还会把本地 Ollama 误判成 cc-switch 代理。
LLM_PROVIDER_PRESETS: list[dict] = [
    {
        "value": "openai",
        "label": "OpenAI",
        "protocol": "openai",
        "base_url": "https://api.openai.com/v1",
        "model_example": "gpt-4o",
        "requires_key": True,
        "auth_header": "bearer",  # Authorization: Bearer <key>
        "api_format": "chat/completions",
    },
    {
        "value": "claude",
        "label": "Claude（Anthropic）",
        "protocol": "anthropic",
        "base_url": "https://api.anthropic.com",
        "model_example": "claude-sonnet-4-20250514",
        "requires_key": True,
        "auth_header": "x-api-key",  # x-api-key: <key>
        "api_format": "v1/messages",
    },
    {
        # Anthropic 兼容中转/网关（cc-switch 里那批就是这个形态）。
        # 单列一条而不是复用 claude：claude 的兜底 base_url 是官方地址，中转配置
        # 万一没填地址，就会拿着中转的 Key 静默打到 api.anthropic.com。
        "value": "claude_compatible",
        "label": "Anthropic 兼容网关/中转",
        "protocol": "anthropic",
        "base_url": "",
        "model_example": "填网关支持的模型名",
        "requires_key": True,
        "auth_header": "x-api-key",
        "api_format": "v1/messages",
        "matchable": False,
    },
    {
        # cc-switch 自带的本地反代（默认 127.0.0.1:15721）：它自己注入上游 Key、
        # 自己做故障转移与熔断，并把每次请求的 token 与成本落进它的库。
        # 因此这里 requires_key=False——填 Key 反而可能被上游拒。
        # 前置条件：cc-switch 里那个代理开关得是开着的，没开就是 connect refused。
        "value": "ccswitch_proxy",
        "label": "cc-switch 本地代理",
        "protocol": "anthropic",
        "base_url": "http://127.0.0.1:15721",
        "model_example": "上游支持的模型名（如 claude-opus-5）",
        "requires_key": False,
        "auth_header": "x-api-key",
        "api_format": "v1/messages",
        "matchable": False,
    },
    {
        "value": "deepseek",
        "label": "DeepSeek",
        "protocol": "openai",
        "base_url": "https://api.deepseek.com/v1",
        "model_example": "deepseek-chat",
        "requires_key": True,
        "auth_header": "bearer",
        "api_format": "chat/completions",
    },
    {
        "value": "qwen",
        "label": "通义千问（阿里云百炼）",
        "protocol": "openai",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model_example": "qwen-plus",
        "requires_key": True,
        "auth_header": "bearer",
        "api_format": "chat/completions",
    },
    {
        "value": "kimi",
        "label": "Kimi（Moonshot）",
        "protocol": "openai",
        "base_url": "https://api.moonshot.cn/v1",
        "model_example": "moonshot-v1-8k",
        "requires_key": True,
        "auth_header": "bearer",
        "api_format": "chat/completions",
    },
    {
        "value": "glm",
        "label": "智谱 GLM",
        "protocol": "openai",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "model_example": "glm-4-plus",
        "requires_key": True,
        "auth_header": "bearer",
        "api_format": "chat/completions",
    },
    {
        "value": "doubao",
        "label": "豆包（火山方舟）",
        "protocol": "openai",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "model_example": "doubao-pro-32k（或接入点 ep-xxx）",
        "requires_key": True,
        "auth_header": "bearer",
        "api_format": "chat/completions",
    },
    {
        "value": "siliconflow",
        "label": "硅基流动",
        "protocol": "openai",
        "base_url": "https://api.siliconflow.cn/v1",
        "model_example": "Qwen/Qwen2.5-7B-Instruct",
        "requires_key": True,
        "auth_header": "bearer",
        "api_format": "chat/completions",
    },
    {
        "value": "openrouter",
        "label": "OpenRouter",
        "protocol": "openai",
        "base_url": "https://openrouter.ai/api/v1",
        "model_example": "openai/gpt-4o",
        "requires_key": True,
        "auth_header": "bearer",
        "api_format": "chat/completions",
    },
    {
        "value": "ollama",
        "label": "Ollama（本地）",
        "protocol": "openai",
        "base_url": "http://localhost:11434/v1",
        "model_example": "qwen2.5:7b",
        "requires_key": False,
        "auth_header": "bearer",
        "api_format": "chat/completions",
    },
    {
        "value": "custom",
        "label": "自定义 OpenAI 兼容网关",
        "protocol": "openai",
        "base_url": "",
        "model_example": "填网关支持的模型名",
        "requires_key": False,
        "auth_header": "bearer",
        "api_format": "chat/completions",
    },
]

PRESETS_BY_VALUE = {p["value"]: p for p in LLM_PROVIDER_PRESETS}


def preset_for(provider: str | None) -> dict:
    """按 provider 名取预设，未登记的 provider 视为 OpenAI 兼容（返回空 dict）。"""
    return PRESETS_BY_VALUE.get((provider or "").lower(), {})


def preset_of(cfg: LLMConfig | None) -> dict:
    """按配置的 provider 取预设，未登记的 provider 视为 OpenAI 兼容。"""
    return preset_for(cfg.provider if cfg else "")


def resolve_base_url(cfg: LLMConfig, fallback: str) -> str:
    """base_url 解析：配置里填了就用，否则取供应商预设，最后兜底官方地址。

    Anthropic 协议下额外剥掉尾部的 `/v1`：调用点统一拼 `{base}/v1/messages`，而中转站
    给出的地址两种写法都有（cc-switch 里就同时存在 `https://x.com` 和 `https://x.com/v1`），
    后者不剥就拼成 `/v1/v1/messages`，远端直接 404 —— 而 `_call_llm` 会把它包成
    「模型调用失败」文本返回，看起来像供应商挂了，不像地址拼错。

    OpenAI 侧刻意不做对称处理：那边拼的是 `{base}/chat/completions`，缺 `/v1` 时不能
    瞎补——同一个网关两种协议的路径前缀本来就可能不同（cc-switch 里 ai.hybgzs.com
    的 Anthropic 走根路径、OpenAI 走 /v1），补错比不补更难查。
    """
    base = (cfg.base_url or preset_of(cfg).get("base_url") or fallback).rstrip("/")
    if base and protocol_of(cfg) == "anthropic" and base.lower().endswith("/v1"):
        base = base[: -len("/v1")].rstrip("/")
    return base


def requires_key(cfg: LLMConfig) -> bool:
    """本地推理/自建网关通常无需 api_key，缺 key 时不应误入降级模式。"""
    return preset_of(cfg).get("requires_key", True)


def protocol_of(cfg: LLMConfig | None) -> str:
    """调用协议：openai（/chat/completions）或 anthropic（/v1/messages）。"""
    return preset_of(cfg).get("protocol", "openai")
