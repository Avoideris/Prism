"""AI 生态 API（原 api/v1/ai.py，2026-09-06 拆分为包）：大模型配置 + 会话/消息 + 对话调用。

路由聚合：各子模块自建无前缀 router，这里统一挂 /ai 前缀与「AI 生态」标签，
对外路径、OpenAPI 与拆分前完全一致（main.py 的 `from app.api.v1 import ai`
与 `ai.router` 用法不变）。测试直接 import 的内部符号在下方显式再导出。
"""
from fastapi import APIRouter

from .chat import (
    _build_chat_messages,
    _clip_middle,
    _read_skill_body,
    _stream_chat,
    chat,
)
from .llm_configs import (
    LLM_PROVIDER_PRESETS, LLMRemoteProbeIn, ProviderMatchIn, _MATCH_CANDIDATES,
    _clean_user_agent, _extract_remote_models, _get_first_remote_json, _is_auth_failure,
    _is_local_host, _probe_get, _probe_header_variants, _remote_probe_headers,
    _remote_probe_values, _same_remote_origin, _validated_remote_base,
    discover_llm_models, match_provider, match_provider_by_input,
)
from .ccswitch import (
    CCSwitchImportIn, _ccswitch_path, _ccswitch_proxy_view, _read_ccswitch_db,
    import_llm_configs_from_ccswitch,
)
from .sessions import delete_session, list_messages, stop_session_generation
from ._shared import (
    _UPSTREAM_DETAIL_LIMIT,
    _UpstreamHTTPError,
    _call_llm,
    _call_llm_stream,
    _is_bad_piece,
    _mark_generation_state,
    _notify_generation,
    _raise_for_upstream,
    _set_generation_state,
    _write_generation_terminal,
    finalize_generation_detached,
)
from .uploads import ChatIn, UploadedFileRef
from .llm_configs import router as llm_configs_router
from .ccswitch import router as ccswitch_router
from .sessions import router as sessions_router
from .uploads import router as uploads_router
from .chat import router as chat_router
from .experts import router as experts_router
from .tasks import router as tasks_router
from .projects import router as projects_router
from .flows import router as flows_router
from .usage import router as usage_router
from .mcp import router as mcp_router
from .prompt_presets import router as prompt_presets_router
from .memories import router as memories_router
from .chat_exports import router as chat_exports_router

router = APIRouter(prefix="/ai")
router.include_router(llm_configs_router, tags=["AI 生态"])
router.include_router(ccswitch_router, tags=["AI 生态"])
router.include_router(sessions_router, tags=["AI 生态"])
router.include_router(uploads_router, tags=["AI 生态"])
router.include_router(chat_router, tags=["AI 生态"])
# §1.12c 的读侧：跨会话计量查询（`/ai/usage` + `/ai/usage/summary`）。
router.include_router(usage_router, tags=["AI 生态"])
router.include_router(mcp_router, tags=["MCP"])
router.include_router(prompt_presets_router, tags=["AI 生态"])
router.include_router(memories_router, tags=["AI 生态"])
router.include_router(chat_exports_router, tags=["AI 生态"])
router.include_router(experts_router, tags=["AI 生态"])
router.include_router(tasks_router, tags=["AI 生态"])
router.include_router(projects_router, tags=["AI 生态"])
router.include_router(flows_router, tags=["AI 生态"])
