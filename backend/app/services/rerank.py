"""Rerank 重排可选位（阶段一）。

失败策略与向量通道刻意分层：向量空间错了是正确性问题（静默零命中难定位），故 `resolve_kb_provider`
宁可报错不降级；重排挂了只是质量问题（候选已在手，跳过只是退回 RRF 序），故失败抛 `RerankError`、
由 `search_kb` 转 warning 透传，检索照常返回。

配置：`RERANK_API_URL` / `RERANK_API_KEY` / `RERANK_MODEL`。缺 URL 或 MODEL = 未配置，
`resolve_rerank_provider` 返回 None、调用方直接跳过（可选位、非必装件）。

协议（Jina/Cohere/SiliconFlow 兼容的 `POST {base}/rerank`）：
    {"model": "...", "query": "...", "documents": [...], "top_n": n}
    → {"results": [{"index": 0, "relevance_score": 0.98}, ...]}
`index` 是 documents 原下标，按它映射回候选、不依赖响应自身顺序。
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from app.core.httpclient import is_local_host


class RerankError(RuntimeError):
    """重排调用失败（网络、非 200、响应体不合规）。调用方捕获后降级为 warning。"""


@dataclass(frozen=True)
class RerankProvider:
    base_url: str
    api_key: str
    model: str

    @property
    def endpoint(self) -> str:
        return self.base_url.rstrip("/") + "/rerank"


def resolve_rerank_provider() -> RerankProvider | None:
    """从 settings 解析重排通道；未配置返回 None（调用方跳过，不报错）。"""
    from app.config import settings

    base_url = (settings.RERANK_API_URL or "").strip()
    model = (settings.RERANK_MODEL or "").strip()
    api_key = (settings.RERANK_API_KEY or "").strip()
    if not base_url or not model:
        return None
    return RerankProvider(base_url=base_url.rstrip("/"), api_key=api_key, model=model)


def rerank_documents(
    provider: RerankProvider, query: str, documents: list[str], top_n: int
) -> list[tuple[int, float]]:
    """对 documents 重排，返回 [(原下标, 相关性分)] 按相关性降序。失败抛 RerankError。"""
    import httpx

    headers = {"Content-Type": "application/json"}
    if provider.api_key:
        headers["Authorization"] = f"Bearer {provider.api_key}"
    # 本机网关（bge-reranker 走 vLLM/one-api）必须绕开系统代理，理由同 embeddings 通道
    # （app/core/httpclient.py 有完整说明）；远端则尊重系统代理。
    try:
        resp = httpx.post(
            provider.endpoint,
            json={"model": provider.model, "query": query, "documents": documents, "top_n": top_n},
            headers=headers,
            timeout=20,
            trust_env=not is_local_host(provider.base_url),
        )
    except Exception as exc:  # noqa: BLE001
        raise RerankError(f"重排请求失败：{type(exc).__name__}: {exc}") from exc
    if resp.status_code != 200:
        raise RerankError(f"重排服务返回 HTTP {resp.status_code}：{resp.text[:200]}")
    try:
        body = resp.json()
        results = body["results"]
        if not isinstance(results, list):
            raise ValueError("results 必须是数组")
        pairs = []
        seen: set[int] = set()
        for result in results:
            if not isinstance(result, dict):
                raise ValueError("result 必须是对象")
            index = result["index"]
            if type(index) is not int or not 0 <= index < len(documents) or index in seen:
                raise ValueError("index 必须是范围内不重复的整数")
            score = float(result["relevance_score"])
            if not math.isfinite(score):
                raise ValueError("relevance_score 必须是有限数值")
            seen.add(index)
            pairs.append((index, score))
    except Exception as exc:  # noqa: BLE001
        raise RerankError(f"重排响应体不合规：{exc}") from exc
    pairs.sort(key=lambda x: x[1], reverse=True)
    return pairs[:top_n]
