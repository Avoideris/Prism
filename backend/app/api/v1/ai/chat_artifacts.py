"""Skill-generated artifact parsing and persistence for AI chat."""
import os
from sqlalchemy.ext.asyncio import AsyncSession
from app.services.skill_artifacts import save_artifact_data

_ARTIFACT_TAG = "PRISM-ARTIFACT"  # 模型产出产物用的围栏标记头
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
    """从模型回复中解析 `<ARTIFACT_TAG>:filename::ctype\n<body>\n``` 产物块。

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
    message_id: int | None = None,
) -> int:
    """把产物落盘并写入 SkillArtifact 表。返回落库条数。"""
    if not artifacts:
        return 0
    count = 0
    for a in artifacts:
        data = a["content"].encode("utf-8")
        # 文件名是模型生成的，同样不可信：save_artifact_data 内部会压成纯文件名
        # （防 ../ 穿越）并加 8 位随机前缀防同名覆盖。
        row = save_artifact_data(
            db,
            data=data,
            filename=a["filename"],
            skill_id=skill_id,
            session_id=session_id,
            generation_duration_ms=generation_duration_ms,
            content_type=a["content_type"],
        )
        row.message_id = message_id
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
