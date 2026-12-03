"""查询参数归一（§1.12b 立 · §1.12f 铺开）。

唯一职责：把查询参数里"给了、但等于没给"的值归一成"没传"。与 body/kv 单点同理，
同一判断有多个消费方（审计查询、AI 计量查询）时实现只能有一份。

为什么需要：?action=（值留空）在 FastAPI 里拿到空串而非 None，于是两个方向都错——
有取值域校验的会 400（用户看到"值不合法"，其实只是没填）；没校验的拼出 WHERE action=''、
静默返回空列表（用户以为"没人做过这个动作"）。审计页误读代价尤其高。

只有空串算"没传"：" "（空格）不算（用户真敲的字符，归一掉会把"搜空格"变"搜全部"）。
"""
from __future__ import annotations

__all__ = ["blank_to_none", "check_vocabulary"]


def blank_to_none(value: str | None) -> str | None:
    """空串 → None；其余原样（含 None，以及只有空白的串）。

    必须排在取值域校验之前，否则 ?outcome= 会先被校验拒掉（400）。
    """
    return value or None


def check_vocabulary(field: str, value: str | None, allowed: frozenset[str]) -> None:
    """过滤值必须落在取值域内，否则 400 并列出合法值。

    不能静默放过：域外值拼出 WHERE outcome='denyed' 会静默返回空列表（用户以为"没人越权"）。
    value is None 时直接返回（"没传"，由 blank_to_none 归一过）。四个消费方共用这一份。
    """
    if value is not None and value not in allowed:
        from app.core.exceptions import BadRequestError

        raise BadRequestError(
            f"{field} 只接受 {sorted(allowed)} 之一，收到 {value!r}"
        )
