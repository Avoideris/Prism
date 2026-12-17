"""对话上下文构建：汇总历史、Skills、附件与知识库内容，不负责请求生命周期。"""
import re
import unicodedata
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.ai import AIExpert, PromptPreset, Skill
from app.services import memory as memory_svc
from app.services.knowledge import (
    RECALL_MIN,
    build_rag_context,
    cap_rag_hits,
    expand_to_parents,
    fuse_cross_kb,
    search_kb,
)
from .chat_artifacts import SKILL_ARTIFACT_INSTRUCTION
from .chat_context import _load_history

_RAG_FINAL_INSTRUCTION = (
    "\nKnowledge-base search is already complete and relevant passages are included below. "
    "No tools are available. Answer the user directly by synthesizing those passages, "
    "cite relevant passages with [n], and distinguish missing evidence from established facts. "
    "Never output tool calls, XML/DSML, or plans to search again."
)

def _looks_like_fake_kb_tool_call(text: str) -> bool:
    normalized = unicodedata.normalize("NFKC", text or "")
    return bool(
        re.search(r"<\s*(?:\|\s*){0,2}DSML\b", normalized, re.IGNORECASE)
        and re.search(r"\bknowledge_search\b", normalized, re.IGNORECASE)
    )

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
    context_mode: str = "auto",
    context_message_ids: list[int] | None = None,
    prompt_preset_id: int | None = None,
    expert_id: int | None = None,
    user_id: int | None = None,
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
    # 跨会话记忆注入（§AI-memory）：当前用户记忆条目拼进 system prompt。
    if user_id is not None and await memory_svc.memory_enabled(db):
        _mem = await memory_svc.memory_context(db, user_id)
        if _mem:
            system_prompt += f"\n\n【关于你的记忆】\n{_mem}"
    if prompt_preset_id is not None:
        preset = await db.get(PromptPreset, prompt_preset_id)
        if preset is not None:
            system_prompt += f"\n\n【预设提示词】\n{preset.content}"
    # AI 专家层：注入专家系统提示词（技能/知识库引用在 chat() 入口已合并进 payload）
    if expert_id is not None:
        expert = await db.get(AIExpert, expert_id)
        if expert is not None:
            system_prompt += f"\n\n【领域专家】{expert.name}\n{expert.system_prompt}"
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
        system_prompt += _RAG_FINAL_INSTRUCTION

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
    messages += [
        {"role": m.role, "content": (
            "Previous assistant reply was invalid; use the current retrieved passages instead."
            if m.role == "assistant" and _looks_like_fake_kb_tool_call(m.content)
            else m.content
        )}
        for m in history
    ]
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
