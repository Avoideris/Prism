"""perf_histogram 的数学正确性单测。

核心是两条**不可放宽**的断言：

1. **无损合并严格相等** —— ``merge([bucketize(S1), bucketize(S2)]) == bucketize(S1 + S2)``。
   这是「跨机分位可信」的全部依据；一旦这条不成立，多机压测的 P95 就是错的。
2. **负断言** —— ``p95(merge) != mean(p95(h1), p95(h2))``。
   防止实现悄悄退化成「各机 P95 求算术平均」这种看似合理实则错误的做法。
"""

from __future__ import annotations

import random

import pytest

from app.services import perf_histogram as ph


# --------------------------------------------------------------------------
# 桶键：以 locust 自己文档里的例子为 oracle
# --------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("rt", "expected"),
    [
        # locust/stats.py:394-405 注释里给出的三个官方例子
        (147, 150),      # "147 becomes 150"
        (3432, 3400),    # "3432 becomes 3400"
        (58760, 59000),  # "58760 becomes 59000"
        # 四档边界：<100 按 1ms、<1000 按 10ms、<10000 按 100ms、else 按 1000ms
        (0, 0),
        (1.4, 1),
        (99.4, 99),
        (100, 100),      # 100 已进入第二档 → round(100, -1) == 100
        (144, 140),
        (999, 1000),
        (1000, 1000),    # 第三档 round(1000, -2) == 1000
        (1049, 1000),
        (9999, 10000),
        (10000, 10000),  # 第四档 round(10000, -3) == 10000
        (10499, 10000),
    ],
)
def test_bucket_key_matches_locust(rt: float, expected: int) -> None:
    assert ph.bucket_key(rt) == expected


def test_bucket_key_is_pure_and_dataset_independent() -> None:
    """桶键只由数值决定：同一数值在任意上下文里都得到同一键。

    这正是「跨机可相加」的根据 —— 若桶键依赖 min/max 之类的数据集统计量，
    两台机器就会对同一延迟给出不同桶键，逐键相加即失效。
    """
    values = [3.0, 47.0, 123.0, 456.0, 1234.0, 5678.0, 12345.0]
    first = [ph.bucket_key(v) for v in values]
    # 插入极端值改变数据集分布后，已有数值的桶键必须不变
    _ = [ph.bucket_key(v) for v in values + [0.0, 1e9]]
    second = [ph.bucket_key(v) for v in values]
    assert first == second


# --------------------------------------------------------------------------
# 1) 无损合并：严格相等
# --------------------------------------------------------------------------

def _random_latencies(n: int, seed: int) -> list[float]:
    rng = random.Random(seed)
    out: list[float] = []
    for _ in range(n):
        # 覆盖四个档位，并在档位边界附近加密
        bucket = rng.choice(["tiny", "small", "mid", "large"])
        if bucket == "tiny":
            out.append(rng.uniform(0.5, 99.0))
        elif bucket == "small":
            out.append(rng.uniform(99.0, 999.0))
        elif bucket == "mid":
            out.append(rng.uniform(999.0, 9999.0))
        else:
            out.append(rng.uniform(9999.0, 60000.0))
    return out


def test_merge_is_lossless_strict_equality_two_way() -> None:
    """**核心断言 1**：两机合并与全量桶化必须**严格相等**。"""
    s1 = _random_latencies(500, seed=1)
    s2 = _random_latencies(700, seed=2)

    merged = ph.merge_histograms([ph.bucketize(s1), ph.bucketize(s2)])
    direct = ph.bucketize(s1 + s2)

    assert merged == direct, "跨机合并与全量桶化不等价 —— 无损性被破坏"
    assert sum(merged.values()) == len(s1) + len(s2)


def test_merge_is_lossless_strict_equality_n_way() -> None:
    """N 机合并同样严格相等（不止两台）。"""
    shards = [_random_latencies(137 * i + 11, seed=100 + i) for i in range(5)]
    merged = ph.merge_histograms(ph.bucketize(s) for s in shards)
    direct = ph.bucketize([v for s in shards for v in s])
    assert merged == direct
    assert sum(merged.values()) == sum(len(s) for s in shards)


def test_merge_is_commutative_and_associative() -> None:
    """合并满足交换律与结合律 → 机器上报顺序/到达顺序不影响结果。"""
    h1 = ph.bucketize(_random_latencies(200, seed=11))
    h2 = ph.bucketize(_random_latencies(300, seed=12))
    h3 = ph.bucketize(_random_latencies(400, seed=13))

    assert ph.merge_histograms([h1, h2, h3]) == ph.merge_histograms([h3, h1, h2])
    assert ph.merge_histograms([h1, ph.merge_histograms([h2, h3])]) == ph.merge_histograms(
        [ph.merge_histograms([h1, h2]), h3]
    )


def test_merge_handles_empty_inputs() -> None:
    assert ph.merge_histograms([]) == {}
    assert ph.merge_histograms([{}, {}]) == {}
    assert ph.merge_histograms([{}, ph.bucketize([1.0, 2.0])]) == ph.bucketize([1.0, 2.0])


# --------------------------------------------------------------------------
# 2) 负断言：不许退化成「各机 P95 求平均」
# --------------------------------------------------------------------------

def test_p95_of_merge_differs_from_mean_of_per_machine_p95() -> None:
    """**核心断言 2（负断言）**：合并 P95 ≠ 各机 P95 的算术平均。

    构造：一台全是 50ms、另一台全是 500ms，各 100 个请求。
    - 每台自己的 P95 就是各自的延迟（50 / 500），算术平均 275；
    - 真·合并 P95 必须落在**慢的那一台**上（500）：把两台混在一起看，
      最慢的 5% 依然是那 100 个 500ms 请求之内的东西。
      （200 个请求中 int(200*0.95)=190，自高桶累计到 500 桶时
      ``200-100=100 <= 190`` 成立 → 返回 500。）
    """
    s1 = [50.0] * 100
    s2 = [500.0] * 100
    h1, h2 = ph.bucketize(s1), ph.bucketize(s2)

    merged = ph.merge_histograms([h1, h2])
    n = ph.total_from_hist(merged)
    p95_merged = ph.percentile_from_hist(merged, n, 0.95)
    p95_mean = (ph.percentile_from_hist(h1, 100, 0.95) + ph.percentile_from_hist(h2, 100, 0.95)) / 2

    assert p95_merged == 500
    assert p95_mean == 275.0
    assert p95_merged != p95_mean


def test_imbalanced_shards_median_is_pooled_not_averaged() -> None:
    """请求数悬殊时更能暴露「等权平均」的错误。

    9 个快请求（10ms）对 1 个慢请求（900ms）：池化 P50 应是 10ms，
    而「各机均值」若按机等权则会明显偏大。
    """
    s1 = [10.0] * 9
    s2 = [900.0] * 1
    h1, h2 = ph.bucketize(s1), ph.bucketize(s2)
    merged = ph.merge_histograms([h1, h2])
    n = ph.total_from_hist(merged)

    assert ph.percentile_from_hist(merged, n, 0.50) == 10
    # 真·合并 P90 也必须落在慢请求上（11 个里第 10 个起步就是 900）
    assert ph.percentile_from_hist(merged, n, 0.90) == 900


# --------------------------------------------------------------------------
# 3) 池化加权平均
# --------------------------------------------------------------------------

def test_avg_from_hist_is_pooled_weighted() -> None:
    """``avg_from_hist(merge) == Σ(桶键) / n``（池化加权，非各机均值平均）。"""
    s1 = _random_latencies(500, seed=21)
    s2 = _random_latencies(700, seed=22)
    allv = s1 + s2

    merged = ph.merge_histograms([ph.bucketize(s1), ph.bucketize(s2)])
    expected = sum(ph.bucket_key(v) for v in allv) / len(allv)

    assert ph.avg_from_hist(merged) == pytest.approx(expected, rel=0, abs=1e-9)


def test_avg_from_hist_is_not_mean_of_means() -> None:
    """分机请求数不等时，「各机均值再平均」会算错；池化加权不会。

    100 个 10ms + 1 个 1000ms：池化均值 ≈ 19.8，而按机等权是 ≈ 505。
    """
    s1 = [10.0] * 100
    s2 = [1000.0] * 1
    merged = ph.merge_histograms([ph.bucketize(s1), ph.bucketize(s2)])

    pooled = ph.avg_from_hist(merged)
    mean_of_means = (sum(ph.bucket_key(v) for v in s1) / len(s1)
                     + sum(ph.bucket_key(v) for v in s2) / len(s2)) / 2

    assert pooled == pytest.approx((10 * 100 + 1000 * 1) / 101, rel=0, abs=1e-9)
    assert abs(pooled - mean_of_means) > 100  # 两种口径差异显著


def test_avg_tracks_true_mean_within_bucket_width() -> None:
    """桶键是舍入值 → 池化均值与真均值的偏差不超过最大桶宽。"""
    s = [rng_value for rng_value in _random_latencies(1000, seed=31)]
    h = ph.bucketize(s)
    true_mean = sum(s) / len(s)
    got = ph.avg_from_hist(h)
    # 最大档位是 1000ms 桶宽，取半宽 500 作为宽松上界
    assert abs(got - true_mean) < 500


# --------------------------------------------------------------------------
# 4) 展示桶：升序 / ≤12 / 计数守恒 / 字段齐全
# --------------------------------------------------------------------------

def test_hist_to_display_buckets_shape_and_invariants() -> None:
    s1 = _random_latencies(500, seed=41)
    s2 = _random_latencies(700, seed=42)
    merged = ph.merge_histograms([ph.bucketize(s1), ph.bucketize(s2)])

    out = ph.hist_to_display_buckets(merged)

    assert 1 <= len(out) <= 12, "显示桶数必须在 1..12"
    for row in out:
        assert set(row) == {"lo", "hi", "count"}, f"字段必须恰好是 lo/hi/count: {row}"
        assert isinstance(row["count"], int)
        assert row["hi"] >= row["lo"]
    # 升序
    assert [row["lo"] for row in out] == sorted(row["lo"] for row in out)
    # 计数守恒
    assert sum(row["count"] for row in out) == sum(merged.values()) == len(s1) + len(s2)


def test_hist_to_display_buckets_is_merge_commutative() -> None:
    """展示层也有交换律：先合并再展示 == 全量桶化再展示。"""
    s1 = _random_latencies(300, seed=51)
    s2 = _random_latencies(900, seed=52)
    a = ph.hist_to_display_buckets(ph.merge_histograms([ph.bucketize(s1), ph.bucketize(s2)]))
    b = ph.hist_to_display_buckets(ph.bucketize(s1 + s2))
    assert a == b


def test_hist_to_display_buckets_degenerate_cases() -> None:
    assert ph.hist_to_display_buckets({}) == []
    # 全部相同 → 单桶，不除零
    same = ph.hist_to_display_buckets(ph.bucketize([42.0] * 10))
    assert same == [{"lo": 42.0, "hi": 42.0, "count": 10}]
    # 计数为 0 的桶键不参与坐标轴确定
    assert ph.hist_to_display_buckets({10: 0, 20: 5}) == [{"lo": 20.0, "hi": 20.0, "count": 5}]


# --------------------------------------------------------------------------
# 5) 边界：空直方图不抛异常
# --------------------------------------------------------------------------

def test_empty_histogram_degrades_honestly() -> None:
    empty: dict[int, int] = {}
    assert ph.percentile_from_hist(empty, 0, 0.95) == 0
    assert ph.percentile_from_hist(empty, 100, 0.95) == 0
    assert ph.avg_from_hist(empty) == 0.0
    assert ph.total_from_hist(empty) == 0
    assert ph.percentiles_from_hist(empty) == [
        {"label": "P50", "ms": 0},
        {"label": "P90", "ms": 0},
        {"label": "P95", "ms": 0},
        {"label": "P99", "ms": 0},
    ]
    assert ph.hist_to_display_buckets(empty) == []


def test_percentile_matches_locust_algorithm_on_known_case() -> None:
    """与 locust 算法逐步对齐的定值用例。

    hist = {10: 90, 100: 10}，n = 100：
    - P50：int(100*0.5)=50；自高桶 100 起 processed=10，100-10=90 <= 50? 否；
      再取 10，processed=100，100-100=0 <= 50 是 → 10
    - P90：int(100*0.9)=90；processed=10（桶 100），100-10=90 <= 90 是 → 100
    - P95：int(100*0.95)=95；100-10=90 <= 95 是 → 100
    """
    hist = {10: 90, 100: 10}
    assert ph.percentile_from_hist(hist, 100, 0.50) == 10
    assert ph.percentile_from_hist(hist, 100, 0.90) == 100
    assert ph.percentile_from_hist(hist, 100, 0.95) == 100
    assert ph.percentile_from_hist(hist, 100, 0.99) == 100


def test_percentiles_from_hist_labels_and_order() -> None:
    hist = ph.bucketize(_random_latencies(400, seed=61))
    out = ph.percentiles_from_hist(hist)
    assert [r["label"] for r in out] == ["P50", "P90", "P95", "P99"]
    ms = [r["ms"] for r in out]
    assert ms == sorted(ms), "分位值必须单调不减"


def test_single_machine_merge_equals_itself() -> None:
    """单机 trivially 成立：合并一台 == 该机自身。"""
    h = ph.bucketize(_random_latencies(250, seed=71))
    assert ph.merge_histograms([h]) == h
