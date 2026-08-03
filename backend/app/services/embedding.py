"""轻量文本嵌入服务。

设计目标：在无外部 API / 无重型依赖的环境下也能提供语义检索能力。策略：
1. 默认 local-hash + n-gram 词袋的确定性嵌入，零依赖、可离线。
2. 若配置了 OpenAI key 且 model 以 "text-embedding" 开头，走真实 OpenAI embeddings API
   （httpx 同步调用，按 kb.embedding_model 派发）。

向量统一为固定维度 float 列表，便于存 JSON 到 SQLite。
注意：同一知识库的 chunk 与 query 必须用同一 model，否则维度不匹配 cosine 返 0。
"""
from __future__ import annotations

import math
import re


def _is_remote_embedding_model(model: str) -> bool:
    """是否走真实 OpenAI Embeddings API（需 settings.OPENAI_API_KEY 配置）。"""
    from app.config import settings

    return bool(
        model
        and model.startswith("text-embedding")
        and settings.OPENAI_API_KEY
    )


def _embed_openai(text: str, model: str) -> list[float]:
    """调用 OpenAI Embeddings API 返回真实向量维度。同步 httpx。"""
    import httpx

    from app.config import settings

    base = (settings.OPENAI_BASE_URL or "https://api.openai.com/v1").rstrip("/")
    resp = httpx.post(
        f"{base}/embeddings",
        headers={"Authorization": f"Bearer {settings.OPENAI_API_KEY}"},
        json={"input": text, "model": model},
        timeout=30,
    )
    resp.raise_for_status()
    data = resp.json().get("data") or []
    return list(data[0].get("embedding", [])) if data else []


# 本地哈希嵌入维度（256 足够区分中小知识库的语义相似度）
EMBED_DIM = 256

# 中英文分词：连续字母/数字视作一个 token，单个 CJK 字符视作一个 token
_TOKEN_RE = re.compile(r"[a-zA-Z0-9_]+|[\u4e00-\u9fff]")


def _tokenize(text: str) -> list[str]:
    """粗粒度分词：英文按单词、中文按单字。"""
    if not text:
        return []
    return [t.lower() for t in _TOKEN_RE.findall(text)]


def _ngrams(tokens: list[str], n: int = 2) -> list[str]:
    """生成 1-gram 与 2-gram，兼顾单词与短语语义。"""
    grams = list(tokens)
    for i in range(len(tokens) - n + 1):
        grams.append(" ".join(tokens[i : i + n]))
    return grams


def _hash_bucket(token: str) -> int:
    """稳定哈希到 [0, EMBED_DIM)。使用确定性算法（非内置 hash，避免随机化）。"""
    h = 2166136261
    for ch in token:
        h ^= ord(ch)
        h = (h * 16777619) & 0xFFFFFFFF
    return h % EMBED_DIM


def embed_text(text: str, model: str = "local-hash") -> list[float]:
    """将单段文本编码为固定维度向量。

    :param model: "local-hash"（默认，本机离线）或 OpenAI text-embedding-*（需配置 key）。
    """
    if _is_remote_embedding_model(model):
        try:
            vec = _embed_openai(text, model)
            if vec:
                return [float(x) for x in vec]
            return vec  # 远程返回空，回退本地（下方 local-hash）
        except Exception:  # noqa: BLE001
            # 远程失败不阻断：回退本地哈希，保证检索可用（旧 chunk 维度需一致才生效）
            pass

    vec = [0.0] * EMBED_DIM
    tokens = _tokenize(text)
    if not tokens:
        return vec

    grams = _ngrams(tokens, n=2)
    for g in grams:
        idx = _hash_bucket(g)
        # 用符号哈希缓解冲突：第二个哈希决定 +/-
        sign = 1.0 if (_hash_bucket("s#" + g) & 1) == 0 else -1.0
        vec[idx] += sign

    # L2 归一化，便于余弦相似度
    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 0:
        vec = [v / norm for v in vec]
    return vec


def embed_texts(texts: list[str], model: str = "local-hash") -> list[list[float]]:
    """批量编码。"""
    return [embed_text(t, model=model) for t in texts]


def cosine_similarity(a: list[float], b: list[float]) -> float:
    """余弦相似度。输入若已归一化则等价于点积。"""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


def chunk_text(text: str, chunk_size: int = 400, overlap: int = 60) -> list[str]:
    """将长文本切片。

    优先按段落/句子边界切，避免切碎语义；单块超过 chunk_size 时按字符窗口滑动，
    相邻块保留 overlap 重叠以保住跨界上下文。
    """
    text = (text or "").strip()
    if not text:
        return []

    # 先按空行/换行归并成段
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n|\r\n\r\n", text) if p.strip()]
    if not paragraphs:
        paragraphs = [text]

    chunks: list[str] = []
    buf = ""
    for para in paragraphs:
        if len(buf) + len(para) + 1 <= chunk_size:
            buf = f"{buf}\n{para}" if buf else para
        else:
            if buf:
                chunks.append(buf)
            if len(para) <= chunk_size:
                buf = para
            else:
                # 超长段落按滑窗切
                start = 0
                while start < len(para):
                    end = start + chunk_size
                    chunks.append(para[start:end])
                    start = end - overlap if end - overlap > start else end
                buf = ""
    if buf:
        chunks.append(buf)

    return chunks
