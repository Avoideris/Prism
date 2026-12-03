"""项目变量的取数单点：``${var}`` 里那个 var 从哪来，只有这一份答案。

执行引擎与接口调试端点都从这里取变量表，分两份写会漂成"调试替换了、执行发字面量"（或反过来）且两边都显示成功。
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.project import Variable


async def load_project_variables(
    db: AsyncSession, project_id: int
) -> tuple[dict[str, str], dict[str, list[dict[str, str]]], list[str]]:
    """读一个项目的变量，返回 ``(变量表, 参数化数据集, 提示)``。

    - 变量表：``${名}`` / ``{{名}}`` 能引用的键值，由 global 变量 + 退化成常量的 param 变量合成，同名时全局优先；
    - 参数化数据集：能驱动多次迭代的那些（§3.7），只有执行路径用得上；
    - 提示：解析告警（如单集超行数上限）。
    调试端点只需第一项，但三样一起返回是刻意的（数据集解析规则在 build_param_datasets 里，拆开就是两套口径）。
    """
    # 函数体内 import：exec_engine 反过来要 import 本模块，模块级互引会成环。
    from app.services.exec_engine import build_param_datasets

    rows = list((await db.execute(select(Variable).where(Variable.project_id == project_id))).scalars().all())
    global_vars = {v.name: v.value for v in rows if v.name and v.scope == "global"}
    param_sets, param_consts, notes = build_param_datasets(
        [v for v in rows if (v.scope or "") == "param"]
    )
    return {**param_consts, **global_vars}, param_sets, notes
