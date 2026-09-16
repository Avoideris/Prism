"""Skills 市场与产物库 API（原 api/v1/skills.py，2026-09-06 拆分为包）。

- Skills 市场：GitHub 导入（clone/download）、本地导入、启用/禁用/删除（market.py）
- 产物库：产物列表、下载、删除（artifacts.py）
- 共享助手：目录/清单/GitHub/sha 探测（_shared.py，无路由）

路由聚合：各子模块自建无前缀 router，这里统一挂 /skills 前缀与「Skills」标签，
对外路径、OpenAPI 与拆分前完全一致。测试直接 import 的内部符号在下方显式再导出。
"""

from fastapi import APIRouter

from ._shared import (
    SKILLS_DIR,
    _MANIFEST_PATTERNS,
    _apply_github_mirror,
    _classify_clone_failure,
    _force_rmtree,
    _fresh_staging_path,
    _git_root,
    _local_sha,
    _manifest_metadata,
    _parse_github,
    _remote_sha,
    _safe_extract_zip,
    _skill_manifests,
)
from .artifacts import delete_artifact
from .market import CheckUpdatesRequest, check_updates, update_skill
from .artifacts import router as artifacts_router
from .market import router as market_router

router = APIRouter()
router.include_router(market_router, prefix="/skills", tags=["Skills"])
router.include_router(artifacts_router, prefix="/skills", tags=["Skills"])
