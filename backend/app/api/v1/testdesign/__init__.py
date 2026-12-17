"""测试设计 API（原 api/v1/testdesign.py，2026-09-06 拆分为包）：
模块树 / 接口（导入·调试）/ 用例与脚本 / 接口夹具 / 录制。

路由聚合：各子模块自建无前缀 router，这里统一挂 /design 前缀与「测试设计」标签，
对外路径、OpenAPI 与拆分前完全一致（main.py 的 `from app.api.v1 import testdesign`
用法不变）。测试直接 import 的内部符号在下方显式再导出。
"""
from fastapi import APIRouter

from .apis import (
    ApiDebugReq,
    debug_api,
    delete_api,
    import_apis,
    list_builtins,
)
from .cases import ScriptDebugReq, debug_script, reparse_recorded_steps
from .recording import (
    RecordingInputIn,
    RecordingStartIn,
    get_browser_recording,
    get_recording_frame,
    send_recording_input,
    start_browser_recording,
    stop_browser_recording,
)
from .apis import _body_payload
from .apis import router as apis_router
from .cases import router as cases_router
from .fixtures import router as fixtures_router
from .modules import router as modules_router
from .case_folders import router as case_folders_router
from .recording import router as recording_router

router = APIRouter(prefix="/design")
router.include_router(recording_router, tags=["测试设计"])
router.include_router(modules_router, tags=["测试设计"])
router.include_router(case_folders_router, tags=["测试设计"])
router.include_router(apis_router, tags=["测试设计"])
router.include_router(cases_router, tags=["测试设计"])
router.include_router(fixtures_router, tags=["测试设计"])
from .ai_generation import router as ai_generation_router

router.include_router(ai_generation_router, tags=["AI 用例生成"])
from .ai_case_traceability import router as ai_case_traceability_router
router.include_router(ai_case_traceability_router, tags=["AI 用例需求追溯"])

from .credentials import router as ai_case_credentials_router
router.include_router(ai_case_credentials_router, tags=["AI 用例账号角色"])
