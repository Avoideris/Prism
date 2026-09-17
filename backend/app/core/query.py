"""查询参数归一（§1.12b 立 · §1.12f 铺开）。

**唯一职责**：把 HTTP 查询参数里那些"给了、但等于没给"的值归一成"没传"。

## 为什么单独放 `app.core`

与 `app.core.body`（请求体解析单点）、`app.core.kv`（KV 解析单点）同一个理由：
**同一件判断有两个以上消费方时，实现只能有一份**。审计查询（§1.12b）与
AI 计量查询（§1.12f）都要做这件事，各自抄一份的话，"什么算没传"就会有两套口径 ——
症状是同一个筛选框在两个页面上行为不同，而且都不会报错。

## 为什么需要它

`?action=`（参数给了、值留空）在 FastAPI 里拿到的是**空串而不是 `None`**，
于是两个方向都错：

- **有取值域校验的**字段会 400，报文是「只接受 ['denied','failure','success'] 之一，
  收到 ''」—— 用户看到的是"这个值不合法"，而他的意思只是"这个筛选项我没填"；
- **没有取值域校验的**字段会拼出 `WHERE action = ''`，**静默返回空列表** ——
  用户以为"这段时间没人做过这个动作"，而真相是筛选框留空了。
  审计页上的误读代价尤其高：看到"零条越权"就放心了。

筛选值留空 = 不筛。这是所有调用方的共识（浏览器表单、脚本、前端 hook），
所以归一的唯一位置在**端点侧**，而不是"让每个调用方自己别发空值"。

## 只有空串算"没传"

`" "`（一个空格）**不算** —— 它是用户真敲进去的字符。归一掉会让"搜空格"
变成"搜全部"，那比空列表更难发现。`tests/test_audit_api.py` 有专门用例钉这一条。
"""
from __future__ import annotations

__all__ = ["blank_to_none", "check_vocabulary"]


def blank_to_none(value: str | None) -> str | None:
    """空串 → `None`；其余原样（含 `None`，以及只有空白的串）。

    调用位置有硬要求：**必须排在取值域校验之前**。反过来的话 `?outcome=` 会先被
    校验拒掉（400），永远走不到归一这一步。
    """
    return value or None


def check_vocabulary(field: str, value: str | None, allowed: frozenset[str]) -> None:
    """过滤值必须落在取值域内，否则 400 并**列出合法值**。

    为什么不能静默放过：域外的值拼出的 SQL 是 `WHERE outcome = 'denyed'`，
    **静默返回空列表** —— 用户会以为"这段时间没人越权"，而真相是"你把值拼错了"。
    本仓最忌讳这种静默，所以宁可 400 并把合法值摆在报文里（用户一眼能看出是拼错）。

    `value is None` 时直接返回：那是"没传"，由 `blank_to_none` 归一过了。
    四个消费方（审计 / 执行记录 / 报告 / 各自新增的过滤维度）共用这一份 ——
    各写一遍的症状是"有的字段拼错报 400、有的静默返回空"，而后者最难查。
    """
    if value is not None and value not in allowed:
        from app.core.exceptions import BadRequestError

        raise BadRequestError(
            f"{field} 只接受 {sorted(allowed)} 之一，收到 {value!r}"
        )
