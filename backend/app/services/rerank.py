"""Rerank 重排可选位（阶段一）。

失败策略与向量通道刻意**分层**：

- 向量空间错了是**正确性**问题——静默零命中、事后无法定位，所以 `resolve_kb_provider`
  采取"宁可报错不要降级"（见 services/knowledge.py 的模块注释）。
- 重排挂了只是**质量**问题——候选集已经在手上，跳过重排只是排序退回 RRF 融合序，
  结果不会错，只会"没那么准"。所以这里失败抛 `RerankError`，由 `search_kb` 捕获后
  转成 warning 透传给界面，检索照常返回。

配置（settings）：`RERANK_API_URL` / `RERANK_API_KEY` / `RERANK_MODEL`。
缺 URL 或 MODEL 任一项 = 未配置，`resolve_rerank_provider` 返回 None，调用方直接跳过
（`rerank_applied=False`）——这是"可选位"，不是必装件。

协议：Jina / Cohere / SiliconFlow 兼容的 `POST {base}/rerank`：

    {"model": "...", "query": "...", "documents": ["...", ...], "top_n": n}
    → {"results": [{"index": 0, "relevance_score": 0.98}, ...]}

`index` 是 documents 数组的原下标——返回按它映射回候选，不依赖响应自身的顺序。
"""
from __future__ import annotations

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
        pairs = [(int(r["index"]), float(r["relevance_score"])) for r in results]
    except Exception as exc:  # noqa: BLE001
        raise RerankError(f"重排响应体不合规：{exc}") from exc
    pairs.sort(key=lambda x: x[1], reverse=True)
    return pairs[:top_n]
