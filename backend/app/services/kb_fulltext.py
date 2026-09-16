"""知识库全文检索通道（BM25）。

设计取舍（三条都要立住，少一条就会退化成"看起来能用"的假检索）：

1. **全量扫描、不做缓存**。BM25 打分与语义路的"全量余弦扫描"同量级（几千切片
   毫秒级）。引入内存缓存就必须回答"文档增删改后索引何时失效"——答不好就是静默
   陈旧索引：检索结果看着像坏了，但没有一行报错可查。宁可每次重算。
2. **分词复用 `embedding._tokenize`**（英文单词 + CJK 单字），中文不做 2-gram：
   BM25 的 IDF 会自动压低高频单字（"的""是"），单字粒度对中文已有足够判别力；
   2-gram 会让 df 表膨胀 3-4 倍而判别力提升有限。
3. **IDF 用 Lucene 变体** `ln(1 + (N-df+0.5)/(df+0.5))`：恒非负。经典 Robertson
   变体在 df > N/2 时给出负分——"常见词命中"反而拖低总分，行为反直觉。

BM25 分数**没有上限也没有统一量纲**，跨查询、跨知识库不可比：它只用于同一次查询
内部的相对排序。前端展示与 RAG 阈值都不要拿它当绝对分数用（语义路的余弦才有 0~1
的量纲）。因此 `search_kb` 的 `min_score` 只作用于余弦，不过滤 BM25 分数。
"""
from __future__ import annotations

import math

from app.services.embedding import _tokenize

# 经典 BM25 参数（Robertson/Sparck-Jones 推荐域内的常用值）
BM25_K1 = 1.5
BM25_B = 0.75


def bm25_scores(query: str, docs: list[str], k1: float = BM25_K1, b: float = BM25_B) -> list[float]:
    """对每个 doc 打 BM25 分，返回与 docs 等长的分数列表（同序）。

    空查询、空文档集都返回全 0——调用方（search_kb）据此把全文路当作"零命中"，
    而不是当作错误。
    """
    if not docs:
        return []
    q_tokens = set(_tokenize(query))
    if not q_tokens:
        return [0.0] * len(docs)

    tfs: list[dict[str, int]] = []
    df: dict[str, int] = {}
    total_len = 0
    for d in docs:
        tf: dict[str, int] = {}
        for t in _tokenize(d):
            tf[t] = tf.get(t, 0) + 1
        tfs.append(tf)
        total_len += len(tf)
        for t in tf:
            df[t] = df.get(t, 0) + 1

    n = len(docs)
    avgdl = (total_len / n) or 1.0

    scores: list[float] = []
    for tf in tfs:
        dl = sum(tf.values())
        if dl == 0:
            scores.append(0.0)
            continue
        s = 0.0
        for t in q_tokens:
            f = tf.get(t)
            if not f:
                continue
            idf = math.log(1.0 + (n - df[t] + 0.5) / (df[t] + 0.5))
            s += idf * (f * (k1 + 1.0)) / (f + k1 * (1.0 - b + b * dl / avgdl))
        scores.append(s)
    return scores
