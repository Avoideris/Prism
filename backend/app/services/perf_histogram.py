"""跨机可合并的延迟直方图与分位数学。

## 为什么必须单独一个模块

locust 的 ``response_times`` 桶键**纯由数值决定**（见 :func:`bucket_key` 的出处注释），
因此 N 台机器各自的 ``{桶键: 计数}`` 可以**逐键相加**，且结果与「把 N 台样本拼起来
再桶化」**逐字节相等** —— 这是**无损合并**，不是近似。

而既有的 ``locust_runner._build_histogram`` 的桶边界由 ``[min, max]`` **数据依赖**导出：
两台机器的 ``[min, max]`` 不同，桶边界就不同，**物理上不可相加**。
本模块用「数值决定的桶键」取代「数据决定的桶边界」，这是跨机聚合成立的前提。

## 合并律

对任意样本集合 ``S`` 与任意划分 ``S = S1 ∪ S2``：

    merge_histograms([bucketize(S1), bucketize(S2)]) == bucketize(S)

**严格相等**（dict 相等，非容差比较）。下游的
:func:`percentiles_from_hist` / :func:`avg_from_hist` / :func:`hist_to_display_buckets`
都只是合并后直方图的纯函数，因此整条链路满足**结合律与交换律**：
先分机聚合再合并，与先合并样本再聚合，结果完全一致。
"""

from __future__ import annotations

from collections import Counter
from typing import Any, Iterable, Mapping

__all__ = [
    "bucket_key",
    "bucketize",
    "merge_histograms",
    "percentile_from_hist",
    "percentiles_from_hist",
    "avg_from_hist",
    "total_from_hist",
    "hist_to_display_buckets",
    "PERCENTILE_LABELS",
]

#: 报告与前端沿用的分位档位（顺序即展示顺序）。
PERCENTILE_LABELS: tuple[tuple[str, float], ...] = (
    ("P50", 0.50),
    ("P90", 0.90),
    ("P95", 0.95),
    ("P99", 0.99),
)


def bucket_key(rt: float) -> int:
    """把一次响应的延迟（毫秒）映射到**纯数值决定**的直方图桶键。

    逐字移植自 locust ``locust/stats.py`` ``StatsEntry.log()``（locust 2.24.1 的
    :394-405 行）。locust 自己的注释说明了这个设计的目的：

        to avoid to much data that has to be transferred to the master node when
        running in distributed mode, we save the response time rounded in a dict
        so that 147 becomes 150, 3432 becomes 3400 and 58760 becomes 59000

    也就是说「桶键只由数值决定」本就是 locust 为**跨节点传输/合并**而做的设计，
    我们只是把它显式复用到跨机聚合上。

    四档精度（随数值量级放宽，与 locust 完全一致）::

        rt < 100     -> round(rt)        # 1ms
        rt < 1000    -> round(rt, -1)    # 10ms
        rt < 10000   -> round(rt, -2)    # 100ms
        else         -> round(rt, -3)    # 1000ms

    .. note::
       ``round()`` 在 Python 3 是**银行家舍入**（round-half-even）。
       locust 跑在同一个库上、行为相同，因此**保持原样即可，不要换成四舍五入**，
       否则与 locust 自身的口径产生漂移。
    """
    if rt < 100:
        return round(rt)
    if rt < 1000:
        return round(rt, -1)
    if rt < 10000:
        return round(rt, -2)
    return round(rt, -3)


def bucketize(values: Iterable[float]) -> dict[int, int]:
    """把一串延迟值桶化成 ``{桶键: 计数}``。

    与 :func:`merge_histograms` 构成合并律的两端：``merge_histograms`` 是分机之和，
    ``bucketize`` 是全量样本的直接结果，两者必须逐字节相等。
    """
    return dict(Counter(bucket_key(v) for v in values))


def merge_histograms(hists: Iterable[Mapping[int, int]]) -> dict[int, int]:
    """跨机合并：``{桶键: 计数}`` **逐键相加**。

    因为 :func:`bucket_key` 是纯数值函数（与数据集无关），不同机器上相同的延迟
    必然落进同一个桶键，所以逐键相加既不丢精度也不产生边界错配 —— 这就是
    「无损合并」的全部依据。

    空输入返回空 dict（不是 None），便于调用方无分支处理。
    """
    total: Counter[int] = Counter()
    for h in hists:
        if h:
            total.update(h)
    return dict(total)


def total_from_hist(hist: Mapping[int, int]) -> int:
    """直方图的总请求数。空直方图返回 0。"""
    return sum(hist.values()) if hist else 0


def percentile_from_hist(hist: Mapping[int, int], num_requests: int, percent: float) -> int:
    """从合并后的直方图算 ``percent`` 分位（0.0–1.0），返回桶键。

    逐字移植自 locust ``calculate_response_time_percentile``（``locust/stats.py``
    :149-166）。算法是**自最高桶向下累计**：把桶从大到小累加，一旦「比当前桶更慢的
    请求数」已经不超过 ``int(num_requests * percent)``，当前桶键就是分位值。

        num_of_request = int(num_requests * percent)
        processed_count = 0
        for response_time in sorted(keys, reverse=True):
            processed_count += hist[response_time]
            if num_requests - processed_count <= num_of_request:
                return response_time
        return 0

    :param num_requests: 请求总数。**必须与直方图来自同一批样本**
        （locust 传它是为了省一次求和；调用方可用 :func:`total_from_hist`）。
    :returns: 桶键；空直方图或全 None 时返回 0（与 locust 一致，**不抛异常**）。
    """
    if not hist or num_requests <= 0:
        return 0
    num_of_request = int(num_requests * percent)
    processed_count = 0
    for response_time in sorted(hist.keys(), reverse=True):
        processed_count += hist[response_time]
        if num_requests - processed_count <= num_of_request:
            return response_time
    return 0


def percentiles_from_hist(
    hist: Mapping[int, int], num_requests: int | None = None
) -> list[dict[str, Any]]:
    """出 ``[{"label": "P50", "ms": ...}, ...]``，供报告分位柱直接消费。

    :param num_requests: 省略时由 :func:`total_from_hist` 推导。
    """
    n = total_from_hist(hist) if num_requests is None else num_requests
    return [
        {"label": label, "ms": percentile_from_hist(hist, n, q)}
        for label, q in PERCENTILE_LABELS
    ]


def avg_from_hist(hist: Mapping[int, int]) -> float:
    """合并后直方图的**池化加权**平均：``Σ(桶键 × 计数) / Σ计数``。

    这是「先合并、再求平均」，**不是**「各机平均值的算术平均」：
    后者在分机请求数不等时会给出错误结果（每台机器的均值被等权看待）。
    桶键本身是舍入值，所以这里得到的是**近似均值**（误差不超过桶宽），
    而分位计算不受影响 —— 分位只关心桶键的相对大小。
    """
    total = total_from_hist(hist)
    if not total:
        return 0.0
    return sum(k * c for k, c in hist.items()) / total


def hist_to_display_buckets(hist: Mapping[int, int], *, bins: int = 12) -> list[dict[str, Any]]:
    """合并后的直方图 → 既有显示格式 ``[{"lo": float, "hi": float, "count": int}]``。

    沿用 ``locust_runner._build_histogram`` 的**等宽分桶**观感：在 ``[最小桶键, 最大桶键]``
    上切 ``bins`` 个等宽区间，把每个桶键的计数归入其所落区间。这样报告里的直方图
    形状与改造前一致（12 根等宽柱、升序），但数据来源换成了可合并的直方图。

    因为本函数只是**合并后**直方图的纯函数，而合并本身满足合并律，所以
    ``hist_to_display_buckets(merge([h1, h2]))`` 与 ``hist_to_display_buckets(bucketize(S))``
    同样相等 —— 展示层也具备交换律。

    退化情形：

    * 空直方图 → ``[]``（诚实退化，不编造柱子）
    * 只有一个桶键（``hi <= lo``）→ 单桶，避免 ``width = 0`` 除零
    * 计数为 0 的桶键不参与 ``[min, max]`` 的确定（避免被空桶拉宽坐标轴）
    """
    if not hist:
        return []
    keys = [k for k, c in hist.items() if c]
    if not keys:
        return []
    lo, hi = min(keys), max(keys)
    total = sum(hist[k] for k in keys)
    if hi <= lo:
        return [{"lo": float(lo), "hi": float(hi), "count": total}]

    width = (hi - lo) / bins
    counts = [0] * bins
    for k in keys:
        b = int((k - lo) / width)
        # 最大值恰好落在右端点上，夹进最后一桶（与 _build_histogram 同款边界处理）
        b = bins - 1 if b >= bins else (0 if b < 0 else b)
        counts[b] += hist[k]
    return [
        {
            "lo": round(lo + i * width, 2),
            "hi": round(lo + (i + 1) * width, 2),
            "count": counts[i],
        }
        for i in range(bins)
    ]
