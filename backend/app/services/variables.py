"""项目变量的取数单点：``${var}`` 里那个 var 从哪来，只有这一份答案。

执行引擎（``services/exec_engine.build_plan``）与接口调试端点
（``api/v1/testdesign.debug_api``）都从这里取变量表。分成两份写的后果很隐蔽：
调试页把 ``${token}`` 替换得好好的，正式执行却发出字面量（或反过来），
而两边界面上都显示"成功"。``core/kv.py`` 当初为 headers/params 的**解析**口径
立过同一个单点，替换口径的取数这一半在此补齐。
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.project import Variable


async def load_project_variables(
    db: AsyncSession, project_id: int
) -> tuple[dict[str, str], dict[str, list[dict[str, str]]], list[str]]:
    """读一个项目的变量，返回 ``(变量表, 参数化数据集, 提示)``。

    - **变量表**：``${名}`` / ``{{名}}`` 能直接引用的键值。由 ``scope="global"`` 的
      全局变量，加上驱动不了迭代、退化成常量的 ``scope="param"`` 变量合成；
      同名时**全局变量优先**，免得参数化悄悄改写既有项目的行为。
    - **参数化数据集**：能驱动多次迭代的那些（§3.7），只有执行路径用得上。
    - **提示**：解析过程中的告警（如单集超行数上限），随执行计划回给用户。

    调试端点只需要第一项；但三样一起返回是刻意的——数据集的解析规则就在
    ``build_param_datasets`` 里，把它拆成两次查询两处解析就又是两套口径了。
    """
    # 函数体内 import：exec_engine 反过来要 import 本模块，模块级互引会成环。
    from app.services.exec_engine import build_param_datasets

    rows = list((await db.execute(select(Variable).where(Variable.project_id == project_id))).scalars().all())
    global_vars = {v.name: v.value for v in rows if v.name and v.scope == "global"}
    param_sets, param_consts, notes = build_param_datasets(
        [v for v in rows if (v.scope or "") == "param"]
    )
    return {**param_consts, **global_vars}, param_sets, notes
