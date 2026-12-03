"""轻量文本嵌入服务。

两条向量化通道：
1. `local-hash`：n-gram 词袋 + 符号哈希的确定性嵌入，256 维、零依赖、可离线。
2. 绑定到某条大模型配置的远端 embeddings 接口（OpenAI 兼容），base_url/api_key 取自库里的 LLMConfig。

远端失败不静默回退 local-hash：混维度索引会让 cosine 恒返 0、检索零命中且无报错。
改成抛 `EmbeddingError`，让调用方把文档标 failed、把原因显式回给用户。

向量统一为定长 float 列表存 SQLite。同一知识库的 chunk 与 query 必须同模型同维度，换模型必须重新向量化。
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass

from app.core.httpclient import trust_env_for

# 单次远端请求最多塞多少条文本：整包过大易触发网关 body 上限，切小批更稳。
_REMOTE_BATCH = 32
_REMOTE_TIMEOUT = 60

LOCAL_MODEL = "local-hash"


class EmbeddingError(RuntimeError):
    """向量化失败（远端不可用、返回体不合规、维度不一致等）。
    刻意是"响亮的失败"：调用方须据此标 failed 或拒绝检索，绝不能兜成 local-hash（混维度静默零命中难定位）。
    """


@dataclass(frozen=True)
class EmbeddingProvider:
    """一次向量化用到的完整参数。`kind="local"` 时其余字段无意义。"""

    kind: str  # "local" | "remote"
    model: str
    base_url: str = ""
    api_key: str = ""
    label: str = ""  # 给用户看的来源名，如 "HYB GLM 5.2 · text-embedding-3-small"

    @property
    def tag(self) -> str:
        """写进 KBChunk.embedding_model 的来源指纹。

        远端带上 base_url 主机：同名模型换了网关，向量空间就不是一个，必须算"变了"。
        """
        if self.kind == "local":
            return LOCAL_MODEL
        host = ""
        if self.base_url:
            from urllib.parse import urlparse

            host = (urlparse(self.base_url).hostname or "").lower()
        return f"remote:{host}:{self.model}"


def local_provider() -> EmbeddingProvider:
    return EmbeddingProvider(kind="local", model=LOCAL_MODEL, label="内置 local-hash")


def _embed_remote_batch(provider: EmbeddingProvider, texts: list[str]) -> list[list[float]]:
    """调一次 OpenAI 兼容 embeddings 接口，按 index 还原顺序。"""
    import httpx

    headers = {"Content-Type": "application/json"}
    if provider.api_key:
        headers["Authorization"] = f"Bearer {provider.api_key}"
    try:
        # trust_env：本机/内网网关（Ollama、vLLM、one-api、LM Studio）必须绕开系统代理，
        # 否则 Windows 的注册表代理会把 127.0.0.1 一起代走，用户只看到一个不指向任何
        # 东西的 502。详见 app/core/httpclient.py。
        with httpx.Client(
            timeout=_REMOTE_TIMEOUT, trust_env=trust_env_for(provider.base_url)
        ) as client:
            resp = client.post(
                f"{provider.base_url.rstrip('/')}/embeddings",
                headers=headers,
                json={"input": texts, "model": provider.model},
            )
        # 不用 raise_for_status()：它只写状态码与 URL，把响应体丢了 —— 而中转网关真正的
        # 原因全在响应体里（`no available channels ... model=bge-m3`、`invalid_auth`）。
        # 丢了它，向量化失败在页面上就只是一个 "HTTPStatusError: Client error '401'"。
        if resp.status_code >= 400:
            detail = " ".join(resp.text.split())[:400]
            raise EmbeddingError(
                f"embeddings 接口返回 HTTP {resp.status_code}"
                + (f"：{detail}" if detail else "")
            )
        payload = resp.json()
    except EmbeddingError:
        raise
    except Exception as exc:  # noqa: BLE001  httpx 的异常族很杂，统一收成可读原因
        raise EmbeddingError(f"{type(exc).__name__}: {exc}") from exc

    rows = payload.get("data")
    if not isinstance(rows, list) or len(rows) != len(texts):
        raise EmbeddingError(
            f"embeddings 接口返回 {len(rows) if isinstance(rows, list) else '非数组'} 条，"
            f"与请求的 {len(texts)} 条不符"
        )
    # 返回顺序不保证与请求一致，OpenAI 规范用 index 标序；缺 index 时退回原序。
    ordered = sorted(rows, key=lambda r: r.get("index", 0) if isinstance(r, dict) else 0)
    out: list[list[float]] = []
    for row in ordered:
        vec = row.get("embedding") if isinstance(row, dict) else None
        if not isinstance(vec, list) or not vec:
            raise EmbeddingError("embeddings 接口返回了空向量")
        try:
            out.append([float(x) for x in vec])
        except (TypeError, ValueError) as exc:
            raise EmbeddingError(f"embeddings 接口返回的向量不是数值数组：{exc}") from exc
    return out


def embed_batch(provider: EmbeddingProvider, texts: list[str]) -> list[list[float]]:
    """按 provider 批量向量化。远端失败抛 EmbeddingError，绝不回退本地。"""
    if not texts:
        return []
    if provider.kind == "local":
        return [embed_text(t, model=LOCAL_MODEL) for t in texts]

    if not provider.base_url:
        raise EmbeddingError("这条大模型配置没有 base_url，无法调用 embeddings 接口")
    vectors: list[list[float]] = []
    for start in range(0, len(texts), _REMOTE_BATCH):
        vectors.extend(_embed_remote_batch(provider, texts[start : start + _REMOTE_BATCH]))
    dims = {len(v) for v in vectors}
    if len(dims) > 1:
        # 同一模型同一次任务里维度都不一致，说明网关在混发不同模型：宁可整批失败。
        raise EmbeddingError(f"同一批文本返回了多种维度 {sorted(dims)}，向量空间不一致")
    return vectors


def _is_remote_embedding_model(model: str) -> bool:
    """是否走真实 OpenAI Embeddings API。仅兼容"没绑配置、但 .env 配了 OPENAI_API_KEY"的老用法。"""
    from app.config import settings

    return bool(
        model
        and model.startswith("text-embedding")
        and settings.OPENAI_API_KEY
    )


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


def embed_text(text: str, model: str = LOCAL_MODEL) -> list[float]:
    """将单段文本编码为固定维度的 local-hash 向量（256 维、离线、确定性）。

    :param model: 仅兼容旧调用；本函数只产 local-hash 向量，远端向量化走 embed_batch。
    """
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
