"""AI 对话附件上传与请求模型（ChatIn / UploadedFileRef）。"""
import os
import uuid
from typing import Literal
from fastapi import APIRouter, Depends, UploadFile
from pydantic import BaseModel
from app.api.v1.auth import require_permission
from app.config import settings
from app.core.exceptions import BadRequestError
from app.core.paths import safe_filename, safe_join
from app.core.uploads import UploadTooLargeError, copy_upload_limited
from app.models.system import User
router = APIRouter()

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
    # 导出契约技能的产物格式（xlsx/docx/pdf/xmind，可多选）。None = 按技能
    # prism.skill.json 里 export 的默认清单；给了就用这份清单整体覆盖。
    export_formats: list[str] | None = None
    # 本轮要不要结合历史及结合哪些，用 Literal 让非法值在 422 层拦下（别静默当 auto）。
    # auto = 最近 20 条（默认）；none = 只送本轮；pick = 只送 context_message_ids 里勾的那几条（加本轮）
    context_mode: Literal["auto", "none", "pick"] = "auto"
    context_message_ids: list[int] = []
    # 本轮允许模型使用的 MCP 服务。空数组 = 不启用 MCP。
    mcp_server_ids: list[int] = []
    # 本轮要注入的预设提示词 id（None = 不注入）
    prompt_preset_id: int | None = None
    # 本轮选用的领域专家 id（None = 不启用）：注入专家系统提示词并合并其技能/知识库引用
    expert_id: int | None = None
    # 可执行 Skill 的结构化输入，键为 Skill id，值为参数名到字符串值。
    skill_inputs: dict[int, dict[str, str]] = {}


@router.post("/upload")
async def upload_chat_file(
    file: UploadFile,
    _: User = Depends(require_permission("ai:chat", aliases=("ai:manage",))),
):
    """AI 对话上传图片/文件（最大 MAX_UPLOAD_SIZE_MB MB，默认 100MB）。

    落盘到 {UPLOAD_DIR}/ai/{uuid前缀}，返回相对 URL 供后续 chat 消息引用。
    限流走 `core.uploads.copy_upload_limited`——**本模块不再自己写那份流式校验**：
    它曾经与共享助手并列成两份实现，漏改一份就是某个入口的上限形同虚设且毫无报错。
    """
    max_bytes = settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024
    save_dir = os.path.join(settings.UPLOAD_DIR, "ai")
    os.makedirs(save_dir, exist_ok=True)

    # 生成稳定文件名，保留原始扩展名便于类型推断与下载。扩展名先过消毒：Windows 上 ".tx:t" 会被当成 NTFS 备用数据流写入
    ext = os.path.splitext(safe_filename(file.filename, fallback="upload"))[1]
    safe_name = f"{uuid.uuid4().hex}{ext}"
    save_path = safe_join(save_dir, safe_name)

    # 边读边判、超限即停并删半成品（copy_upload_limited 内部保证）：残留截断文件比直接失败更难查（用户以为传上去了）
    try:
        written = await copy_upload_limited(file, save_path, max_bytes)
    except UploadTooLargeError as exc:
        raise BadRequestError(
            f"文件超过限制（最大 {settings.MAX_UPLOAD_SIZE_MB}MB）"
        ) from exc
    except Exception as exc:  # noqa: BLE001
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

