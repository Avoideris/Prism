"""Agent 循环：带工具调用的多轮自主推理。

与 `app.api.v1.ai.py` 的 `_call_llm_stream` 并行存在，互不影响 —— 那条链路是"单轮纯对话"，
这里是"多轮 工具调用→观察→再推理"，协议差异大，混在一个函数里会互相拖累。

provider 协议差异全部封在本文件：
- OpenAI 兼容（openai / deepseek / 各类兼容网关）：`tools` 参数，流式增量拼 `tool_calls`，
  工具结果以 `role:"tool"` 消息回填。
- Anthropic（claude）：`tools` + `input_schema`，流式 `content_block_*` 事件拼 `tool_use`，
  工具结果以 `role:"user"` + `tool_result` 内容块回填。

对外只暴露一个 `run_agent()` async generator，yield 统一事件 dict：
    {"type": "text",        "text": str}      正文增量
    {"type": "thinking",    "text": str}      推理增量（仅 provider 真支持时）
    {"type": "tool_call",   "name": str, "args": dict, "id": str}
    {"type": "tool_result", "id": str, "ok": bool, "preview": str}
    {"type": "artifact",    "title": str, "kind": str, "content": str}
    {"type": "error",       "message": str}
"""
from __future__ import annotations

import json
from typing import Any, AsyncGenerator

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ai import LLMConfig
from app.services.agent_tools import TOOLS, execute_tool, truncate_result

# 工具调用轮次上限。到顶后强制模型收尾，防止无限自我调用烧钱。
MAX_ITERATIONS = 8
# 单次 LLM 响应的 token 上限（Anthropic 必填，OpenAI 侧也一并约束）
MAX_TOKENS = 4096
HTTP_TIMEOUT = 180

AGENT_SYSTEM_PROMPT = """你是自动化测试平台的 AI Agent，擅长接口测试、UI 自动化、性能测试与测试用例设计。

你可以调用工具查询平台上的真实数据（项目、接口、用例、套件、环境、执行记录、知识库）。
工作方式：
1. 先用工具查清事实，再作答。不要凭猜测描述平台里有什么。
2. 需要 project_id 等 ID 时，先调 list_* 工具查到，不要向用户索要。
3. 一次可以规划多个工具调用；拿到结果后如果信息不足，继续调用。
4. 成体量的产出（用例 JSON、脚本代码、测试计划文档）必须用 emit_artifact 工具输出，
   正文里只写结论与要点，不要重复粘贴长内容。

重要限制：你的工具是**只读**的。你无法创建、修改或删除平台上的任何数据，也无法触发测试执行。
当用户要求变更时，用 emit_artifact 产出建议内容，并说明需要用户自己在对应页面确认落地。
不要声称你已经完成了任何写操作。"""


def _openai_tools() -> list[dict]:
    """转成 OpenAI function-calling 格式。"""
    return [
        {
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t["description"],
                "parameters": t["parameters"],
            },
        }
        for t in TOOLS
    ]


def _anthropic_tools() -> list[dict]:
    """转成 Anthropic tools 格式（parameters → input_schema）。"""
    return [
        {
            "name": t["name"],
            "description": t["description"],
            "input_schema": t["parameters"],
        }
        for t in TOOLS
    ]


def _preview(payload: Any, limit: int = 400) -> str:
    """工具结果摘要，供前端轨迹行折叠显示。"""
    try:
        text = json.dumps(payload, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001
        text = str(payload)
    return text if len(text) <= limit else text[:limit] + "…"


async def _handle_tool_calls(
    db: AsyncSession, calls: list[dict]
) -> AsyncGenerator[dict, None]:
    """执行一批工具调用，yield tool_call / tool_result / artifact 事件。

    每个 call 形如 {"id":..., "name":..., "args": {...}}；
    执行结果写回 call["result_text"]，由调用方按 provider 协议回填进对话历史。
    """
    for call in calls:
        yield {
            "type": "tool_call",
            "id": call["id"],
            "name": call["name"],
            "args": call["args"],
        }
        ok, result = await execute_tool(db, call["name"], call["args"])

        # emit_artifact 的产物单独抽出走 artifact 事件，不把全文塞回模型上下文
        if isinstance(result, dict) and "__artifact__" in result:
            art = result.pop("__artifact__")
            yield {
                "type": "artifact",
                "title": art["title"],
                "kind": art["kind"],
                "content": art["content"],
            }

        call["result_text"] = truncate_result(result)
        yield {
            "type": "tool_result",
            "id": call["id"],
            "ok": ok and not (isinstance(result, dict) and "error" in result),
            "preview": _preview(result),
        }


# ==================== OpenAI 兼容分支 ====================
async def _run_openai(
    cfg: LLMConfig, db: AsyncSession, messages: list[dict]
) -> AsyncGenerator[dict, None]:
    base = (cfg.base_url or "https://api.openai.com/v1").rstrip("/")
    url = f"{base}/chat/completions"
    headers = {
        "Authorization": f"Bearer {cfg.api_key}",
        "Content-Type": "application/json",
    }
    convo = list(messages)

    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
        for iteration in range(MAX_ITERATIONS):
            last_round = iteration == MAX_ITERATIONS - 1
            body: dict[str, Any] = {
                "model": cfg.model,
                "messages": convo,
                "stream": True,
                "max_tokens": MAX_TOKENS,
            }
            # 最后一轮不再给工具，强制模型用已有信息收尾
            if not last_round:
                body["tools"] = _openai_tools()
                body["tool_choice"] = "auto"

            text_parts: list[str] = []
            # index → 累积的 tool_call（流式下 name/arguments 都是分片到达）
            partial: dict[int, dict] = {}

            async with client.stream("POST", url, headers=headers, json=body) as resp:
                if resp.status_code >= 400:
                    detail = (await resp.aread()).decode("utf-8", errors="ignore")
                    yield {"type": "error", "message": f"HTTP {resp.status_code}: {detail[:500]}"}
                    return
                async for line in resp.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[len("data:"):].strip()
                    if data == "[DONE]":
                        break
                    try:
                        evt = json.loads(data)
                    except Exception:  # noqa: BLE001
                        continue
                    choices = evt.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}

                    # DeepSeek-R1 等把推理过程放在 reasoning_content 增量里
                    reasoning = delta.get("reasoning_content") or delta.get("reasoning")
                    if reasoning:
                        yield {"type": "thinking", "text": reasoning}

                    piece = delta.get("content")
                    if piece:
                        text_parts.append(piece)
                        yield {"type": "text", "text": piece}

                    for tc in delta.get("tool_calls") or []:
                        idx = tc.get("index", 0)
                        slot = partial.setdefault(
                            idx, {"id": "", "name": "", "arguments": ""}
                        )
                        if tc.get("id"):
                            slot["id"] = tc["id"]
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            slot["name"] += fn["name"]
                        if fn.get("arguments"):
                            slot["arguments"] += fn["arguments"]

            if not partial:
                return  # 没有工具调用 → 本轮就是最终回答

            # 把 assistant 的 tool_calls 原样记回历史（OpenAI 协议要求）
            assistant_tool_calls = []
            calls: list[dict] = []
            for idx in sorted(partial):
                slot = partial[idx]
                # 缺 id 的网关：用 index 兜一个，保证 tool 消息能对上
                call_id = slot["id"] or f"call_{idx}"
                try:
                    args = json.loads(slot["arguments"]) if slot["arguments"].strip() else {}
                except Exception:  # noqa: BLE001
                    args = {}
                assistant_tool_calls.append(
                    {
                        "id": call_id,
                        "type": "function",
                        "function": {
                            "name": slot["name"],
                            "arguments": slot["arguments"] or "{}",
                        },
                    }
                )
                calls.append({"id": call_id, "name": slot["name"], "args": args})

            convo.append(
                {
                    "role": "assistant",
                    "content": "".join(text_parts) or None,
                    "tool_calls": assistant_tool_calls,
                }
            )

            async for event in _handle_tool_calls(db, calls):
                yield event

            for call in calls:
                convo.append(
                    {
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "content": call.get("result_text", ""),
                    }
                )


# ==================== Anthropic 分支 ====================
async def _run_anthropic(
    cfg: LLMConfig, db: AsyncSession, messages: list[dict]
) -> AsyncGenerator[dict, None]:
    base = (cfg.base_url or "https://api.anthropic.com").rstrip("/")
    url = f"{base}/v1/messages"
    headers = {
        "x-api-key": cfg.api_key,
        "anthropic-version": "2023-06-01",
        "Content-Type": "application/json",
    }

    system_parts = [m["content"] for m in messages if m.get("role") == "system"]
    convo: list[dict] = [
        {"role": m["role"], "content": m["content"]}
        for m in messages
        if m.get("role") in ("user", "assistant")
    ]

    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
        for iteration in range(MAX_ITERATIONS):
            last_round = iteration == MAX_ITERATIONS - 1
            body: dict[str, Any] = {
                "model": cfg.model,
                "max_tokens": MAX_TOKENS,
                "stream": True,
                "messages": convo,
            }
            if system_parts:
                body["system"] = "\n\n".join(system_parts)
            if not last_round:
                body["tools"] = _anthropic_tools()

            # content block index → {"type": "text"/"tool_use"/"thinking", ...}
            blocks: dict[int, dict] = {}

            async with client.stream("POST", url, headers=headers, json=body) as resp:
                if resp.status_code >= 400:
                    detail = (await resp.aread()).decode("utf-8", errors="ignore")
                    yield {"type": "error", "message": f"HTTP {resp.status_code}: {detail[:500]}"}
                    return
                async for line in resp.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[len("data:"):].strip()
                    if data == "[DONE]":
                        break
                    try:
                        evt = json.loads(data)
                    except Exception:  # noqa: BLE001
                        continue

                    etype = evt.get("type")
                    if etype == "content_block_start":
                        idx = evt.get("index", 0)
                        blk = evt.get("content_block") or {}
                        if blk.get("type") == "tool_use":
                            blocks[idx] = {
                                "type": "tool_use",
                                "id": blk.get("id", f"call_{idx}"),
                                "name": blk.get("name", ""),
                                "json": "",
                            }
                        elif blk.get("type") == "thinking":
                            blocks[idx] = {"type": "thinking", "text": ""}
                        else:
                            blocks[idx] = {"type": "text", "text": ""}

                    elif etype == "content_block_delta":
                        idx = evt.get("index", 0)
                        delta = evt.get("delta") or {}
                        dtype = delta.get("type")
                        slot = blocks.setdefault(idx, {"type": "text", "text": ""})
                        if dtype == "text_delta":
                            piece = delta.get("text", "")
                            slot["text"] = slot.get("text", "") + piece
                            yield {"type": "text", "text": piece}
                        elif dtype == "thinking_delta":
                            piece = delta.get("thinking", "")
                            slot["text"] = slot.get("text", "") + piece
                            yield {"type": "thinking", "text": piece}
                        elif dtype == "input_json_delta":
                            slot["json"] = slot.get("json", "") + delta.get("partial_json", "")

                    elif etype == "error":
                        err = evt.get("error") or {}
                        yield {"type": "error", "message": err.get("message", "未知错误")}
                        return

            tool_blocks = [b for b in blocks.values() if b.get("type") == "tool_use"]
            if not tool_blocks:
                return

            # 回填 assistant 轮：文本块 + tool_use 块，顺序按 index
            assistant_content: list[dict] = []
            for idx in sorted(blocks):
                blk = blocks[idx]
                if blk["type"] == "text" and blk.get("text"):
                    assistant_content.append({"type": "text", "text": blk["text"]})
                elif blk["type"] == "tool_use":
                    try:
                        parsed = json.loads(blk["json"]) if blk["json"].strip() else {}
                    except Exception:  # noqa: BLE001
                        parsed = {}
                    blk["args"] = parsed
                    assistant_content.append(
                        {
                            "type": "tool_use",
                            "id": blk["id"],
                            "name": blk["name"],
                            "input": parsed,
                        }
                    )
            if assistant_content:
                convo.append({"role": "assistant", "content": assistant_content})

            calls = [
                {"id": b["id"], "name": b["name"], "args": b.get("args") or {}}
                for b in tool_blocks
            ]
            async for event in _handle_tool_calls(db, calls):
                yield event

            # Anthropic 的工具结果放在 user 轮的 tool_result 块里
            convo.append(
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": call["id"],
                            "content": call.get("result_text", ""),
                        }
                        for call in calls
                    ],
                }
            )


# ==================== 降级 ====================
def _fallback_text(messages: list[dict]) -> str:
    last = ""
    for m in reversed(messages):
        if m.get("role") == "user":
            last = m.get("content") or ""
            break
    return (
        "【本地降级模式】当前未配置可用的大模型 API Key，Agent 无法调用真实模型与工具。\n\n"
        f"你刚才说：{last}\n\n"
        "请到「AI 生态 → Skills 市场 → 大模型配置」中添加 API Key 后重试。"
    )


def _split_for_stream(text: str) -> list[str]:
    """按标点切片模拟流式，与 ai.py 同名函数保持一致的节奏观感。"""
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


# ==================== 入口 ====================
async def run_agent(
    cfg: LLMConfig | None, db: AsyncSession, messages: list[dict]
) -> AsyncGenerator[dict, None]:
    """运行 Agent 回合，yield 统一事件流。

    `messages` 为 OpenAI 风格列表（含 system）。未配 key 时走降级文案，
    provider 不支持 tools 时由各分支的 HTTP 错误事件如实报出，不静默假装成功。
    """
    if not cfg or not cfg.api_key:
        for piece in _split_for_stream(_fallback_text(messages)):
            yield {"type": "text", "text": piece}
        return

    provider = (cfg.provider or "").lower()
    try:
        if provider == "claude":
            async for event in _run_anthropic(cfg, db, messages):
                yield event
        else:
            async for event in _run_openai(cfg, db, messages):
                yield event
    except Exception as exc:  # noqa: BLE001
        yield {"type": "error", "message": f"{type(exc).__name__}: {exc}"}
