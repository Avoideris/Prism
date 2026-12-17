"""Chat history selection and context-window budgets."""
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ai import ChatMessage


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
