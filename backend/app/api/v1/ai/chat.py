"""对话主链路：上下文组装（Skills 注入 / 知识库 RAG / 产物自动落库）、/chat 端点与流式生成。"""
import asyncio
import json
import os
import re
import time
from pathlib import Path
from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.v1.auth import require_permission
from app.config import settings
from app.core.exceptions import ConflictError
from app.core.paths import safe_filename, safe_join
from app.core.sse import SSE_HEADERS
from app.database import get_db
from app.models.ai import ChatMessage, ChatSession, LLMConfig, Skill
from app.models.system import User
from app.services import chat_runs
from app.services.knowledge import (
    RECALL_MIN,
    build_rag_context,
    cap_rag_hits,
    expand_to_parents,
    fuse_cross_kb,
    search_kb,
)
from app.services.skill_runtime import execute_skill, resolve_skill_run
from app.core.sse import sse as _sse
from app.services.skill_artifacts import save_artifact_data
from ._shared import _call_llm_failover, _call_llm_stream_failover, _generation_error_text, _mark_generation_state, _notify_generation, _reply_stats, _set_generation_state, finalize_generation_detached
from .sessions import _get_owned_session
from .uploads import ChatIn
router = APIRouter()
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


_LARGE_LIST_RE = re.compile(r"(\d+)\s*条")
_BATCH_HINT_THRESHOLD = 40
_BATCH_HINT = (
    "用户要求的条目数量较多。请按批次完整输出，每批约 20–40 条，"
    "全部批次输出完之前不要收尾、不要写「未完待续」。"
    "如果输出被截断，从断点直接续写，不要重复已给出的内容。"
)


def _large_list_instruction(content: str) -> str:
    """用户要很多条时给模型一条分批提示；续写仍由 `_call_llm*` 在触顶时执行。"""
    counts = [int(n) for n in _LARGE_LIST_RE.findall(content or "")]
    if not counts or max(counts) < _BATCH_HINT_THRESHOLD:
        return ""
    return _BATCH_HINT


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
) -> int:
    """把产物落盘并写入 SkillArtifact 表。返回落库条数。"""
    if not artifacts:
        return 0
    count = 0
    for a in artifacts:
        data = a["content"].encode("utf-8")
        # 文件名是模型生成的，同样不可信：save_artifact_data 内部会压成纯文件名
        # （防 ../ 穿越）并加 8 位随机前缀防同名覆盖。
        save_artifact_data(
            db,
            data=data,
            filename=a["filename"],
            skill_id=skill_id,
            session_id=session_id,
            generation_duration_ms=generation_duration_ms,
            content_type=a["content_type"],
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


# pick 档的两道预算。超限**必须说出来**：静默截断会让用户以为勾了的都送到了。
MAX_PICK = 40
MAX_PICK_CHARS = 24000


async def _load_history(
    db: AsyncSession,
    session_id: int,
    *,
    mode: str,
    picked_ids: list[int],
) -> tuple[list, str]:
    """按上下文档位取历史消息。返回 (历史消息, 要补进系统提示的说明)。

    三档刻意走三条路而不合并：``auto`` 那条查询与本功能上线前**逐字节一致**。
    它是默认档，绝大多数对话走它；任何“顺手统一一下”的重构都会让这部分
    行为发生不可见的漂移。不对称是故意的。

    **本函数不负责本轮用户消息**。注意一个反直觉的事实：本轮用户消息在
    调到这里之前就已经 commit 进库了，所以 ``auto`` 那条查询会把它一并抓回来。
    ``none``/``pick`` 拿不到它，由调用方显式补在末尾。
    """
    if mode == "none":
        return [], ""

    if mode == "pick":
        return await _load_picked_history(db, session_id, picked_ids)

    # auto：原样保留，勿动。
    rows = await db.execute(
        select(ChatMessage)
        .where(ChatMessage.session_id == session_id)
        .order_by(ChatMessage.id.desc())
        .limit(20)
    )
    return list(reversed(rows.scalars().all())), ""


async def _load_picked_history(
    db: AsyncSession, session_id: int, picked_ids: list[int]
) -> tuple[list, str]:
    """只取用户勾选的那几条历史（及其配对的提问）。

    四条约束，每一条都对应一种会静默出错的写法：

    1. **不带 limit**。前端消息列表是全量返回的，用户能勾到第 1 轮；
       沿用 auto 那条的 ``limit(20)`` 会把早期勾选静默丢掉——UI 显示“已选”、实际没带。
    2. **归属校验写进 where**（而非事后过滤），否则传他人会话的 id 就能把别人的
       对话内容读出来。排序也不信前端，一律按 id 升序。
    3. **剔除本轮**。本轮用户消息已落库，是本会话 role='user' 的最大 id。
       前端不会勾它（界面上还没这一轮），但带进来就会拼重。
    4. **只勾 assistant 时补齐配对的 user**。否则模型看到连着两条 assistant，
       会当成自己连说了两次话，role 序列破裂后回答质量明显下降。
    """
    if not picked_ids:
        return [], ""

    current_user_id = await db.scalar(
        select(func.max(ChatMessage.id)).where(
            ChatMessage.session_id == session_id,
            ChatMessage.role == "user",
        )
    )
    # 用 set 去重（顺序稍后一律按 id 重排，不依赖入参顺序）。
    # 本轮不在这里剔：配对补齐还会往 wanted 里加东西，剔除只能放在那之后。
    # 在两处各剔一次看着更保险，实则是两份必须同时正确的真相：删掉任一处
    # 行为都不变，于是两处都测不出来，它们会一起腐掉。
    wanted = set(picked_ids)

    # 只拉 (id, role) 算配对：整会话的 content 可能很大，没必要为了配对全拿回来。
    skeleton = (
        await db.execute(
            select(ChatMessage.id, ChatMessage.role)
            .where(ChatMessage.session_id == session_id)
            .order_by(ChatMessage.id)
        )
    ).all()

    for idx, (mid, role) in enumerate(skeleton):
        if mid in wanted and role == "assistant":
            for prev_id, prev_role in reversed(skeleton[:idx]):
                if prev_role == "user":
                    wanted.add(prev_id)
                    break

    # 剔除本轮的**唯一**落点，必须在配对补齐之后：被勾的 assistant
    # 紧跟在本轮之后时，它的“最近一条 user”正是本轮，补齐会把它加回来。
    # 本轮拼两遍 = 模型看到用户把同一句话说了两次。
    wanted.discard(current_user_id)

    # 超条数预算时保留**最近**的：距离本轮越近的上下文通常越相关。
    ordered = [mid for mid, _ in skeleton if mid in wanted]
    dropped = 0
    if len(ordered) > MAX_PICK:
        dropped = len(ordered) - MAX_PICK
        ordered = ordered[-MAX_PICK:]

    rows = await db.execute(
        select(ChatMessage)
        .where(
            # 归属校验的第二道：骨架查询已按 session 过滤过一次。看着冗余，
            # 但两道都在才叫防线——删其中任一道都测不出来，一起删就漏别人的对话。
            ChatMessage.session_id == session_id,
            ChatMessage.id.in_(ordered),
        )
        .order_by(ChatMessage.id)  # 不信前端顺序；也不带 limit
    )
    picked = list(rows.scalars().all())

    # 字符预算：从最早的那头丢，同样是为了保留离本轮最近的几轮。
    total = sum(len(m.content or "") for m in picked)
    while picked and total > MAX_PICK_CHARS:
        total -= len(picked[0].content or "")
        picked.pop(0)
        dropped += 1

    note = ""
    if dropped:
        note = (
            f"\n\n注：用户勾选的历史超出上下文预算，已省略最早的 {dropped} 条。"
            "如果回答需要那部分内容，请直接告诉用户哪里不够，不要自行脑补。"
        )
    return picked, note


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
    context_mode: str = "auto",
    context_message_ids: list[int] | None = None,
) -> tuple[list[dict], list[dict]]:
    """组装一次对话要发给模型的 messages 与知识库引用列表（两个分支共用这一份）。

    历史 + 技能正文 + 附件清单 + 知识库检索上下文四样必须在**同一处**拼装：
    此前技能分支是 `chat()` 里的提前 return，附件与知识库的注入代码写在 return 之后，
    结构上永远到不了——引用了技能的那一轮，知识库和附件等于自动失效，而界面上
    这三个引用看起来完全平级。

    上下文档位见 ``_load_history``。这里只需记住一件事：
    **本轮用户消息不参与档位分支**，任何档位下它都必须在 messages 末尾。
    """
    history, context_note = await _load_history(
        db,
        session_id,
        mode=context_mode,
        picked_ids=context_message_ids or [],
    )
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

    # RAG（阶段二）：跨库混合检索 → 跨库 RRF 融合 → 父窗口扩展 → 预算截断 → 引用编号。
    # 各库分数量纲不可比（语料/向量空间不同），跨库只比排名；检索与排序按子块，
    # 上下文按父窗口（连续 span 个切片）拼装——"子块找得准、父块读得全"。
    citations: list[dict] = []
    if ref_kbs:
        rag_lines: list[str] = []
        failures: list[str] = []
        per_kb_hits: list[list[dict]] = []
        for kb_id in ref_kbs:
            try:
                res = await search_kb(
                    db,
                    kb_id,
                    content,
                    top_k=max(top_k, RECALL_MIN),
                    mode="hybrid",
                    min_score=settings.RAG_SEMANTIC_FLOOR,
                )
                label = res.kb_name or f"#{kb_id}"
                if res.warning:
                    rag_lines.append(f"【知识库 {label}】：{res.warning}")
                for h in res.hits:
                    h["kb_id"] = kb_id
                    h["kb_name"] = res.kb_name
                per_kb_hits.append(res.hits)
            except Exception as exc:  # noqa: BLE001
                # 单库检索失败不阻断对话（维度不一致会在这里抛，原因照实带给模型）
                failures.append(f"【知识库 #{kb_id} 检索失败】：{exc}")
        fused = fuse_cross_kb(per_kb_hits, top_k=top_k)
        parent_hits = await expand_to_parents(db, fused, span=settings.RAG_PARENT_SPAN)
        capped = cap_rag_hits(parent_hits, settings.RAG_CONTEXT_MAX_CHARS)
        ctx = build_rag_context(capped)
        if ctx:
            # 引用与上下文 [n] 同源同序（都来自 capped），模型标注的 [n] 用户核对得了
            for h in capped:
                citations.append(
                    {
                        "kb_id": h.get("kb_id"),
                        "kb_name": h.get("kb_name") or "",
                        "doc_id": h["doc_id"],
                        "doc_name": h.get("doc_name") or "",
                        "seq": h["seq"],
                        "chunk_id": h["chunk_id"],
                        "score": h["score"],
                        "snippet": (h.get("content") or "")[:120],
                    }
                )
            head = "【知识库检索命中】"
            marks = "".join(f"[{i}]" for i in range(1, len(capped) + 1))
            rag_lines.append(
                head + f"（命中 {len(capped)} 段{marks}，回答涉及这些内容时用 [n] 标注来源）\n" + ctx
            )
        elif failures or rag_lines:
            pass  # 失败/告警行已在下方拼入
        else:
            rag_lines.append("已引用知识库但未检索到相关内容。")
        rag_lines.extend(failures)
        if rag_lines:
            system_prompt += "\n以下为引用知识库的检索上下文，请据此作答：\n" + "\n".join(rag_lines)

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

    system_prompt += context_note
    batch_hint = _large_list_instruction(content)
    if batch_hint:
        system_prompt += f"\n\n{batch_hint}"

    messages = [{"role": "system", "content": system_prompt}]
    messages += [{"role": m.role, "content": m.content} for m in history]
    if context_mode != "auto":
        # 本轮用户消息必须显式补在末尾。
        #
        # 这是整个上下文功能最容易写错的一处：本轮用户消息在调用本函数之前
        # 就已 commit 进库（见 chat() 里的落库段），因此它本来就混在 auto 那条
        # “最近 20 条”里——上面那行 ``messages += history`` 是本轮内容进入 messages
        # 的**唯一路径**（``content`` 形参在函数体内只被 RAG 检索用了一次）。
        # 所以“不结合历史”若按字面实现成“不查历史”，送给模型的将是
        # **零条 user 消息**：只有一个 system，模型根本不知道用户问了什么。
        messages.append({"role": "user", "content": content})
    return messages, citations


@router.post("/chat")
async def chat(
    payload: ChatIn,
    current: User = Depends(require_permission("ai:manage")),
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
                    # 导出契约技能的 id 随 diag 帧下发：生成完成后前端据此弹
                    # "导出产物"确认框（勾选格式 → 确认 → 单独端点导出）。
                    export_skill_id=(
                        executable_skill.id if executable_skill else None
                    ),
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

        messages, kb_citations = await _build_chat_messages(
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
            context_mode=payload.context_mode,
            context_message_ids=payload.context_message_ids,
        )
        # diag 与流式那份同形（attempts / succeeded / model / usage）：统计口径只有
        # `_reply_stats` 一处实现，两条路径共用，非流式不再自己判断"谁答的"（§1.12c）。
        diag: dict = {}
        reply, used_cfg = await _call_llm_failover(db, cfg, messages, diag)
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
        # 回复导出改为**用户主动触发**：生成完成后前端弹框让用户勾选格式，确认后
        # 调 /skills/{id}/export-reply 单独导出。这里不再自动导出——发一条消息就
        # 生成三个文件的设计（旧版）会在产物库里堆大量没人要的文件。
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

        # 6) 存 AI 回复（连同"谁答的、答了多久、花了多少 token"）
        #    `_reply_stats` 是这一决定的**唯一来源**，与流式共用：used_cfg 为 None 时
        #    model/provider/token 三列必须留空：那一轮正文是本地降级文案或技能原始输出，
        #    写上 cfg.model 等于给一次没调模型的生成发张模型的凭证。
        ai_msg = ChatMessage(
            session_id=session.id,
            role="assistant",
            content=reply,
            # 引用来源跟着回复走：前端气泡据此展开"引用来源"，答案的 [n] 才核对得了
            meta=json.dumps({"citations": kb_citations}, ensure_ascii=False)
            if kb_citations
            else None,
            **_reply_stats(diag, generation_duration_ms),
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
            "citations": kb_citations,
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
    # 导出契约技能的 id：生成完成后前端据此弹"导出产物"确认框（用户勾选格式后
    # 调 /skills/{id}/export-reply）。生成阶段本身不再自动导出。
    export_skill_id: int | None = None,
):
    """SSE 流式：技能前奏（可选）→ 模型收口 → 落库 → diag 帧。

    技能与纯对话合成同一个生成器，是为了让两者共用**同一套**终态纪律与同一帧诊断。
    此前技能走独立生成器，代价是：它不发 diag 帧（前端只能挂着上一轮的"实际使用 xxx"）、
    头帧却照报 `cfg.model`（那个模型这一轮根本没被调用），而附件与知识库注入的代码
    写在提前 return 之后、结构上永远到不了。

    用独立 db session 贯穿流式（请求 session 在 StreamingResponse 发送时已结束）：
    该 session 既用于查故障转移候选集，也在末尾复用落库。
    SSE 数据格式：``data: {"txt": "..."}\n\n``，结束发 ``data: [DONE]``。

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
                    # 导出契约技能 id：本轮引用了它 → 回复完成后前端弹"导出产物"框，
                    # 勾选格式确认后调 POST /skills/{id}/export-reply。
                    "export_skill_id": export_skill_id,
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
            messages, kb_citations = await _build_chat_messages(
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
                context_mode=payload.context_mode,
                context_message_ids=payload.context_message_ids,
            )
            if kb_citations:
                yield _sse({"citations": kb_citations})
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
                # 回复导出已改为用户在生成完成后主动触发（弹框勾选→确认→单独端点），
                # 生成阶段不再自动导出，直接落库回复正文。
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
                        # 引用来源与正文一起落库（同非流式），刷新/回看仍能核对出处
                        meta=json.dumps({"citations": kb_citations}, ensure_ascii=False)
                        if kb_citations
                        else None,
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


