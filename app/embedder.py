"""向量化与重排。

EMBED_PROVIDER:
  fastembed  本地 ONNX 模型（默认 BAAI/bge-small-zh-v1.5，512 维，CPU 可跑，首次运行自动下载约 100MB）
  api        OpenAI 兼容的 /embeddings 接口（如硅基流动、阿里百炼、自建 vLLM / Xinference）
  hash       无依赖兜底：字符一元、二元组哈希到 1024 维，只用于离线演示
"""
import hashlib
import re

import numpy as np

from . import config

_model = None
_reranker = None
DIM_HASH = 1024
BGE_QUERY_PREFIX = "为这个句子生成表示以用于检索相关文章："


def _hash_vec(text):
    v = np.zeros(DIM_HASH, dtype=np.float32)
    s = re.sub(r"\s+", "", text)
    grams = list(s) + [s[i:i + 2] for i in range(len(s) - 1)]
    for g in grams:
        h = int(hashlib.md5(g.encode()).hexdigest()[:8], 16)
        v[h % DIM_HASH] += 1.0 if len(g) == 2 else 0.3
    return v


def _normalize(m):
    m = np.asarray(m, dtype=np.float32)
    n = np.linalg.norm(m, axis=1, keepdims=True)
    n[n == 0] = 1
    return m / n


def provider():
    return config.EMBED_PROVIDER


def embed(texts, is_query=False):
    if not texts:
        return np.zeros((0, 1), dtype=np.float32)
    p = config.EMBED_PROVIDER
    if p == "fastembed":
        global _model
        if _model is None:
            from fastembed import TextEmbedding
            _model = TextEmbedding(model_name=config.EMBED_MODEL)
        if is_query and "bge" in config.EMBED_MODEL.lower() and "zh" in config.EMBED_MODEL.lower():
            texts = [BGE_QUERY_PREFIX + t for t in texts]
        return _normalize(list(_model.embed(texts, batch_size=32)))
    if p == "api":
        import httpx
        out = []
        for i in range(0, len(texts), 32):
            r = httpx.post(config.EMBED_BASE_URL.rstrip("/") + "/embeddings",
                           headers={"Authorization": f"Bearer {config.EMBED_API_KEY}"},
                           json={"model": config.EMBED_MODEL, "input": texts[i:i + 32]}, timeout=60)
            r.raise_for_status()
            out += [d["embedding"] for d in sorted(r.json()["data"], key=lambda d: d["index"])]
        return _normalize(out)
    return _normalize([_hash_vec(t) for t in texts])


def to_blob(v):
    return np.asarray(v, dtype=np.float32).tobytes()


def from_blob(b):
    return np.frombuffer(b, dtype=np.float32)


def rerank_enabled():
    return config.RERANK_PROVIDER in ("fastembed", "api")


def rerank(query, docs):
    """返回与 docs 同序的相关性分数；未启用时返回 None。"""
    p = config.RERANK_PROVIDER
    if not docs:
        return []
    if p == "fastembed":
        global _reranker
        if _reranker is None:
            from fastembed.rerank.cross_encoder import TextCrossEncoder
            _reranker = TextCrossEncoder(model_name=config.RERANK_MODEL)
        return [float(s) for s in _reranker.rerank(query, docs)]
    if p == "api":
        import httpx
        r = httpx.post(config.RERANK_BASE_URL.rstrip("/") + "/rerank",
                       headers={"Authorization": f"Bearer {config.RERANK_API_KEY}"},
                       json={"model": config.RERANK_MODEL, "query": query, "documents": docs}, timeout=60)
        r.raise_for_status()
        scores = [0.0] * len(docs)
        for item in r.json()["results"]:
            scores[item["index"]] = float(item.get("relevance_score", item.get("score", 0)))
        return scores
    return None
