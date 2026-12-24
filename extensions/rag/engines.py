from __future__ import annotations

import asyncio
import hashlib
import importlib
import logging
import math
import re
import threading
from abc import ABC, abstractmethod
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from core.context import RuntimeContext
from extensions.rag.models import (
    EmbeddingConfigError,
    EmbeddingDimensionMismatchError,
    KnowledgeChunk,
    RAGConfig,
    RAGDependencyError,
    RetrievalHit,
)

logger = logging.getLogger("agent.extensions.rag")


def tokenize_text(text: str) -> list[str]:
    """零依赖中英文混合分词：英文单词 + 中文单字/双字 bigram。"""
    lowered = text.lower()
    tokens: list[str] = re.findall(r"[a-z0-9_]+", lowered)
    for run in re.findall(r"[\u4e00-\u9fff]+", lowered):
        tokens.extend(list(run))
        for i in range(len(run) - 1):
            tokens.append(run[i : i + 2])
    return tokens


# ============================================================================
# 底层抽象接口（支持平滑切换为 Qdrant / Milvus / BGE / OpenAI Embeddings / Cohere Rerank）
# ============================================================================
class BaseEmbeddingProvider(ABC):
    """文本向量化提供方抽象接口。"""

    @property
    @abstractmethod
    def dims(self) -> int:
        """向量维度。"""

    @property
    def model_name(self) -> str:
        """返回向量模型标识（供元数据一致性校验）。"""
        return type(self).__name__

    @abstractmethod
    def embed(self, text: str) -> list[float]:
        """将单段文档文本编码为归一化稠密向量（不附加 query 指令前缀）。"""

    def embed_query(self, text: str) -> list[float]:
        """将检索 query 编码为向量（子类可覆盖以仅对 query 附加指令前缀）。"""
        return self.embed(text)

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """批量编码文档文本。"""
        return [self.embed(t) for t in texts]

    async def aembed_query(self, text: str) -> list[float]:
        """异步编码单条查询文本（避免阻塞 FastAPI 事件循环）。"""
        return await asyncio.to_thread(self.embed_query, text)

    async def aembed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """异步批量编码文档文本。"""
        return await asyncio.to_thread(self.embed_documents, texts)

    def close(self) -> None:  # noqa: B027
        """释放同步连接（默认无操作）。"""

    async def aclose(self) -> None:  # noqa: B027
        """释放异步连接（默认无操作）。"""


class BaseSparseRetriever(ABC):
    """稀疏关键词检索抽象（如 BM25 / Elasticsearch）。"""

    @abstractmethod
    def upsert(self, chunks: Sequence[KnowledgeChunk]) -> int:
        """写入或覆盖文档块索引。"""

    @abstractmethod
    def delete_by_doc_id(self, tenant_id: str, doc_id: str) -> int:
        """按租户与文档 ID 删除索引块。"""

    @abstractmethod
    def search(self, query: str, ctx: RuntimeContext, *, top_k: int = 10) -> list[RetrievalHit]:
        """强制按 ctx.tenant_id + ctx.roles 预过滤后执行稀疏检索。"""


class BaseDenseRetriever(ABC):
    """稠密向量检索抽象（默认纯 Python 内存实现；装了 --extra rag 后可切 Qdrant 等真实向量库）。"""

    @abstractmethod
    def upsert(self, chunks: Sequence[KnowledgeChunk]) -> int:
        """向量化并写入文档块。"""

    @abstractmethod
    def delete_by_doc_id(self, tenant_id: str, doc_id: str) -> int:
        """按租户与文档 ID 删除向量。"""

    @abstractmethod
    def search(self, query: str, ctx: RuntimeContext, *, top_k: int = 10) -> list[RetrievalHit]:
        """强制按 ctx.tenant_id + ctx.roles 预过滤后执行向量相似度检索。"""

    def close(self) -> None:  # noqa: B027
        """释放底层向量库连接或嵌入式文件锁（默认无操作）。"""


class BaseReranker(ABC):
    """可选精排器抽象（支持替换为 BGE-Reranker / SiliconFlow / Cohere / Jina API）。"""

    @property
    def model_name(self) -> str:
        """返回精排模型标识。"""
        return type(self).__name__

    @abstractmethod
    def rerank(
        self,
        query: str,
        hits: Sequence[RetrievalHit],
        *,
        top_k: int,
    ) -> list[RetrievalHit]:
        """对 RRF 融合后的候选集进行二次精排。"""

    async def arerank(
        self,
        query: str,
        hits: Sequence[RetrievalHit],
        *,
        top_k: int,
    ) -> list[RetrievalHit]:
        """异步二次精排入口（避免阻塞 FastAPI 事件循环）。"""
        return await asyncio.to_thread(self.rerank, query, hits, top_k=top_k)

    def close(self) -> None:  # noqa: B027
        """释放同步连接（默认无操作）。"""

    async def aclose(self) -> None:  # noqa: B027
        """释放异步连接（默认无操作）。"""


# ============================================================================
# 零重依赖纯 Python 轻量实现（默认引擎，不装 qdrant/pymilvus 即可直接跑通）
# ============================================================================
class HashingEmbeddingProvider(BaseEmbeddingProvider):
    """零依赖确定性特征哈希向量器（支持中英文词项 + 字符 3-gram，L2 归一化）。"""

    def __init__(self, dims: int = 128) -> None:
        self._dims = dims

    @property
    def dims(self) -> int:
        return self._dims

    def embed(self, text: str) -> list[float]:
        vec = [0.0] * self._dims
        features = tokenize_text(text)
        compact = re.sub(r"\s+", "", text.lower())
        if len(compact) >= 3:
            features.extend(compact[i : i + 3] for i in range(len(compact) - 2))

        if not features:
            return vec

        for feat in features:
            digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
            bucket = int.from_bytes(digest[:4], "little") % self._dims
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[bucket] += sign

        norm = math.sqrt(sum(v * v for v in vec))
        if norm > 0.0:
            vec = [v / norm for v in vec]
        return vec


def _cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=False))


def _is_loopback_base_url(base_url: str) -> bool:
    host = (urlparse(base_url).hostname or "").strip().lower()
    return host in {"127.0.0.1", "localhost", "::1", "host.docker.internal"}


def _normalize_and_validate_vector(
    raw_vec: Sequence[float],
    *,
    expected_dims: int | None,
    model_name: str,
) -> list[float]:
    vec = [float(x) for x in raw_vec]
    if not vec:
        raise EmbeddingDimensionMismatchError(f"Embedding 模型 '{model_name}' 返回了空向量。")
    if expected_dims is not None and len(vec) != expected_dims:
        raise EmbeddingDimensionMismatchError(
            f"Embedding 维度不匹配：模型 '{model_name}' 返回 {len(vec)} 维，"
            f"期望 {expected_dims} 维。请检查 EMBEDDING_DIMS 或切换独立 Qdrant Collection。"
        )
    if not all(math.isfinite(x) for x in vec):
        raise ValueError(f"Embedding 模型 '{model_name}' 返回了非法非有限数值（NaN/Inf）。")
    norm = math.sqrt(sum(x * x for x in vec))
    if norm <= 0.0:
        raise ValueError(f"Embedding 模型 '{model_name}' 返回了零向量。")
    return [x / norm for x in vec]


class OpenAICompatibleEmbeddingProvider(BaseEmbeddingProvider):
    """OpenAI 兼容真实语义 Embedding 提供方（支持本机 Ollama 及云端兼容 API）。

    设计约束：
    - `query_instruction` 仅作用于 `embed_query()` / `aembed_query()`，适配
      Qwen3-Embedding 等需要 `Instruct: {task}\\nQuery:{query}` 的模型；文档入库绝不加前缀。
    - 强制按 `batch_size` 分批请求并透传 `timeout`，避免本地推理或大文档超时。
    - 校验返回向量维度与有限性，严禁静默降级至 HashingEmbeddingProvider。
    """

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str = "",
        dims: int,
        query_instruction: str = "",
        batch_size: int = 16,
        timeout_seconds: float = 60.0,
        max_retries: int = 2,
    ) -> None:
        cleaned_url = base_url.strip().rstrip("/")
        if cleaned_url.lower().endswith("/embeddings"):
            cleaned_url = cleaned_url[: -len("/embeddings")].rstrip("/")
        cleaned_model = model.strip()
        if not cleaned_url or not cleaned_model:
            raise EmbeddingConfigError(
                "EMBEDDING_BASE_URL 与 EMBEDDING_MODEL 不能为空；严禁静默退化为哈希向量。"
            )
        if dims < 16:
            raise EmbeddingConfigError(f"EMBEDDING_DIMS 必须 >= 16，当前为 {dims}。")
        resolved_key = api_key.strip()
        if not resolved_key:
            if _is_loopback_base_url(cleaned_url):
                resolved_key = "ollama"
            else:
                raise EmbeddingConfigError(
                    "访问非本机 Embedding API 必须配置 EMBEDDING_API_KEY。"
                )

        self._base_url = cleaned_url
        self._model = cleaned_model
        self._api_key = resolved_key
        self._dims = int(dims)
        self._query_instruction = query_instruction.strip()
        self._batch_size = max(1, int(batch_size))
        self._timeout = float(timeout_seconds)
        self._max_retries = max(0, int(max_retries))
        self._sync_client: Any = None
        self._async_client: Any = None

    @classmethod
    def from_config(cls, config: RAGConfig) -> OpenAICompatibleEmbeddingProvider:
        return cls(
            base_url=config.embedding_base_url,
            model=config.embedding_model,
            api_key=config.embedding_api_key,
            dims=config.embedding_dims,
            query_instruction=config.embedding_query_instruction,
            batch_size=config.embedding_batch_size,
            timeout_seconds=config.embedding_timeout_seconds,
        )

    @property
    def dims(self) -> int:
        return self._dims

    @property
    def model_name(self) -> str:
        return self._model

    def format_query_text(self, query: str) -> str:
        """仅在 query 侧按配置附加指令前缀；未配置指令时原样返回。"""
        cleaned = query.strip()
        if not self._query_instruction:
            return cleaned
        return f"Instruct: {self._query_instruction}\nQuery:{cleaned}"

    def _get_sync_client(self) -> Any:
        if self._sync_client is None:
            openai_mod = importlib.import_module("openai")
            kwargs: dict[str, Any] = {
                "base_url": self._base_url,
                "api_key": self._api_key,
                "timeout": self._timeout,
                "max_retries": self._max_retries,
            }
            if _is_loopback_base_url(self._base_url):
                httpx_mod = importlib.import_module("httpx")
                kwargs["http_client"] = httpx_mod.Client(
                    trust_env=False,
                    timeout=self._timeout,
                )
            self._sync_client = openai_mod.OpenAI(**kwargs)
        return self._sync_client

    def _get_async_client(self) -> Any:
        if self._async_client is None:
            openai_mod = importlib.import_module("openai")
            kwargs: dict[str, Any] = {
                "base_url": self._base_url,
                "api_key": self._api_key,
                "timeout": self._timeout,
                "max_retries": self._max_retries,
            }
            if _is_loopback_base_url(self._base_url):
                httpx_mod = importlib.import_module("httpx")
                kwargs["http_client"] = httpx_mod.AsyncClient(
                    trust_env=False,
                    timeout=self._timeout,
                )
            self._async_client = openai_mod.AsyncOpenAI(**kwargs)
        return self._async_client

    def _parse_response(self, response: Any, expected_count: int) -> list[list[float]]:
        items = sorted(list(getattr(response, "data", [])), key=lambda d: getattr(d, "index", 0))
        if len(items) != expected_count:
            raise RuntimeError(
                f"Embedding 响应条数异常：期望 {expected_count}，实际 {len(items)}。"
            )
        return [
            _normalize_and_validate_vector(
                item.embedding,
                expected_dims=self._dims,
                model_name=self._model,
            )
            for item in items
        ]

    def embed(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]

    def embed_query(self, text: str) -> list[float]:
        formatted = self.format_query_text(text)
        client = self._get_sync_client()
        resp = client.embeddings.create(model=self._model, input=[formatted])
        return self._parse_response(resp, 1)[0]

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        client = self._get_sync_client()
        results: list[list[float]] = []
        for start in range(0, len(texts), self._batch_size):
            batch = [str(t) for t in texts[start : start + self._batch_size]]
            resp = client.embeddings.create(model=self._model, input=batch)
            results.extend(self._parse_response(resp, len(batch)))
        return results

    async def aembed_query(self, text: str) -> list[float]:
        formatted = self.format_query_text(text)
        client = self._get_async_client()
        resp = await client.embeddings.create(model=self._model, input=[formatted])
        return self._parse_response(resp, 1)[0]

    async def aembed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        client = self._get_async_client()
        results: list[list[float]] = []
        for start in range(0, len(texts), self._batch_size):
            batch = [str(t) for t in texts[start : start + self._batch_size]]
            resp = await client.embeddings.create(model=self._model, input=batch)
            results.extend(self._parse_response(resp, len(batch)))
        return results

    def close(self) -> None:
        if self._sync_client is not None and hasattr(self._sync_client, "close"):
            self._sync_client.close()
            self._sync_client = None

    async def aclose(self) -> None:
        self.close()
        if self._async_client is not None and hasattr(self._async_client, "close"):
            await self._async_client.close()
            self._async_client = None


class PurePythonBM25Retriever(BaseSparseRetriever):
    """零依赖纯 Python Okapi BM25 检索器（线程安全，强制在租户+角色授权子集上计算与召回）。"""

    def __init__(self, *, k1: float = 1.5, b: float = 0.75) -> None:
        self.k1 = k1
        self.b = b
        self._lock = threading.RLock()
        self._chunks: dict[str, KnowledgeChunk] = {}
        self._doc_tokens: dict[str, list[str]] = {}
        self._doc_tf: dict[str, Counter[str]] = {}

    def replace_all(self, chunks: Sequence[KnowledgeChunk]) -> int:
        """原子替换全部内存索引（供服务启动期从数据库真相源全量预热）。"""
        new_chunks: dict[str, KnowledgeChunk] = {}
        new_tokens: dict[str, list[str]] = {}
        new_tf: dict[str, Counter[str]] = {}
        for chunk in chunks:
            tokens = tokenize_text(f"{chunk.title} {chunk.content}")
            new_chunks[chunk.chunk_id] = chunk
            new_tokens[chunk.chunk_id] = tokens
            new_tf[chunk.chunk_id] = Counter(tokens)
        with self._lock:
            self._chunks = new_chunks
            self._doc_tokens = new_tokens
            self._doc_tf = new_tf
        return len(new_chunks)

    def upsert(self, chunks: Sequence[KnowledgeChunk]) -> int:
        count = 0
        with self._lock:
            for chunk in chunks:
                tokens = tokenize_text(f"{chunk.title} {chunk.content}")
                self._chunks[chunk.chunk_id] = chunk
                self._doc_tokens[chunk.chunk_id] = tokens
                self._doc_tf[chunk.chunk_id] = Counter(tokens)
                count += 1
        return count

    def delete_by_doc_id(self, tenant_id: str, doc_id: str) -> int:
        with self._lock:
            targets = [
                cid
                for cid, ch in self._chunks.items()
                if ch.tenant_id == tenant_id and ch.doc_id == doc_id
            ]
            for cid in targets:
                self._chunks.pop(cid, None)
                self._doc_tokens.pop(cid, None)
                self._doc_tf.pop(cid, None)
        return len(targets)

    def chunk_count(self) -> int:
        with self._lock:
            return len(self._chunks)

    def search(
        self,
        query: str,
        ctx: RuntimeContext,
        *,
        top_k: int = 10,
        kb_id: str | None = None,
        statuses: Sequence[str] | None = None,
    ) -> list[RetrievalHit]:
        query_terms = tokenize_text(query)
        if not query_terms:
            return []

        allowed_statuses = {s.strip().lower() for s in statuses} if statuses else None
        with self._lock:
            # 强制多租户与 RBAC 预过滤：仅在授权文档子集上统计 DF/AvgDL 并打分
            authorized_ids: list[str] = []
            for cid, ch in self._chunks.items():
                if not ch.is_accessible_by(ctx):
                    continue
                if kb_id and ch.metadata.get("kb_id") != kb_id:
                    continue
                if (
                    allowed_statuses is not None
                    and str(ch.metadata.get("status", "")).lower() not in allowed_statuses
                ):
                    continue
                authorized_ids.append(cid)

            n_docs = len(authorized_ids)
            if n_docs == 0:
                return []

            avgdl = sum(len(self._doc_tokens[cid]) for cid in authorized_ids) / max(1, n_docs)
            unique_q = set(query_terms)
            df: dict[str, int] = {
                term: sum(1 for cid in authorized_ids if self._doc_tf[cid].get(term, 0) > 0)
                for term in unique_q
            }

            scored: list[tuple[float, KnowledgeChunk]] = []
            for cid in authorized_ids:
                tf_map = self._doc_tf[cid]
                dl = len(self._doc_tokens[cid])
                score = 0.0
                for term in query_terms:
                    tf = tf_map.get(term, 0)
                    if tf <= 0:
                        continue
                    term_df = df.get(term, 0)
                    idf = math.log(((n_docs - term_df + 0.5) / (term_df + 0.5)) + 1.0)
                    denom = tf + self.k1 * (1.0 - self.b + self.b * (dl / max(1.0, avgdl)))
                    score += idf * ((tf * (self.k1 + 1.0)) / max(1e-9, denom))
                if score > 0.0:
                    scored.append((score, self._chunks[cid]))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        hits: list[RetrievalHit] = []
        for rank, (score, ch) in enumerate(scored[: max(0, top_k)], start=1):
            hits.append(
                RetrievalHit(
                    doc_id=ch.doc_id,
                    chunk_id=ch.chunk_id,
                    title=ch.title,
                    source=ch.source,
                    score=score,
                    bm25_score=score,
                    snippet=ch.content,
                    tenant_id=ch.tenant_id,
                    allowed_roles=list(ch.allowed_roles),
                    bm25_rank=rank,
                    metadata=dict(ch.metadata),
                )
            )
        return hits


class InMemoryVectorRetriever(BaseDenseRetriever):
    """零依赖纯 Python 内存稠密向量检索器（预过滤 tenant_id + allowed_roles 后计算余弦相似度）。"""

    def __init__(self, embedder: BaseEmbeddingProvider | None = None) -> None:
        self.embedder = embedder or HashingEmbeddingProvider()
        self._chunks: dict[str, KnowledgeChunk] = {}
        self._vectors: dict[str, list[float]] = {}

    def upsert(self, chunks: Sequence[KnowledgeChunk]) -> int:
        count = 0
        for chunk in chunks:
            self._chunks[chunk.chunk_id] = chunk
            self._vectors[chunk.chunk_id] = self.embedder.embed(f"{chunk.title}\n{chunk.content}")
            count += 1
        return count

    def upsert_with_vectors(
        self,
        chunks: Sequence[KnowledgeChunk],
        vectors: Sequence[Sequence[float]],
    ) -> int:
        if len(chunks) != len(vectors):
            raise ValueError("chunks 与 vectors 数量不一致。")
        for chunk, vec in zip(chunks, vectors, strict=True):
            if len(vec) != self.embedder.dims:
                raise EmbeddingDimensionMismatchError(
                    f"向量维度 {len(vec)} 与当前期望维度 {self.embedder.dims} 不一致。"
                )
            self._chunks[chunk.chunk_id] = chunk
            self._vectors[chunk.chunk_id] = list(vec)
        return len(chunks)

    def delete_by_doc_id(self, tenant_id: str, doc_id: str) -> int:
        targets = [
            cid
            for cid, ch in self._chunks.items()
            if ch.tenant_id == tenant_id and ch.doc_id == doc_id
        ]
        for cid in targets:
            self._chunks.pop(cid, None)
            self._vectors.pop(cid, None)
        return len(targets)

    def search_by_vector(
        self,
        query_vector: Sequence[float],
        ctx: RuntimeContext,
        *,
        top_k: int = 10,
        kb_id: str | None = None,
        statuses: Sequence[str] | None = None,
    ) -> list[RetrievalHit]:
        if len(query_vector) != self.embedder.dims:
            raise EmbeddingDimensionMismatchError(
                f"查询向量维度 {len(query_vector)} 与当前期望维度 {self.embedder.dims} 不一致。"
            )
        if not any(query_vector):
            return []
        allowed_statuses = {s.strip().lower() for s in statuses} if statuses else None
        scored: list[tuple[float, KnowledgeChunk]] = []
        for cid, chunk in self._chunks.items():
            if not chunk.is_accessible_by(ctx):
                continue
            if kb_id and chunk.metadata.get("kb_id") != kb_id:
                continue
            if (
                allowed_statuses is not None
                and str(chunk.metadata.get("status", "")).lower() not in allowed_statuses
            ):
                continue
            sim = _cosine_similarity(query_vector, self._vectors[cid])
            if sim > 0.0:
                scored.append((sim, chunk))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        hits: list[RetrievalHit] = []
        for rank, (sim, ch) in enumerate(scored[: max(0, top_k)], start=1):
            hits.append(
                RetrievalHit(
                    doc_id=ch.doc_id,
                    chunk_id=ch.chunk_id,
                    title=ch.title,
                    source=ch.source,
                    score=sim,
                    vector_score=sim,
                    snippet=ch.content,
                    tenant_id=ch.tenant_id,
                    allowed_roles=list(ch.allowed_roles),
                    vector_rank=rank,
                    metadata=dict(ch.metadata),
                )
            )
        return hits

    def search(
        self,
        query: str,
        ctx: RuntimeContext,
        *,
        top_k: int = 10,
        kb_id: str | None = None,
        statuses: Sequence[str] | None = None,
    ) -> list[RetrievalHit]:
        q_vec = self.embedder.embed_query(query)
        return self.search_by_vector(q_vec, ctx, top_k=top_k, kb_id=kb_id, statuses=statuses)


class LexicalOverlapReranker(BaseReranker):
    """零依赖轻量精排器：结合精确短语命中、标题匹配、词项覆盖率与 RRF 基础分重排。"""

    @property
    def model_name(self) -> str:
        return "lexical-overlap"

    def rerank(
        self,
        query: str,
        hits: Sequence[RetrievalHit],
        *,
        top_k: int,
    ) -> list[RetrievalHit]:
        q_clean = query.strip().lower()
        q_tokens = set(tokenize_text(q_clean))
        reranked: list[RetrievalHit] = []

        for hit in hits:
            title_l = hit.title.lower()
            snippet_l = hit.snippet.lower()
            doc_tokens = set(tokenize_text(f"{title_l} {snippet_l}"))

            coverage = len(q_tokens & doc_tokens) / max(1, len(q_tokens)) if q_tokens else 0.0
            exact_phrase_bonus = 0.5 if q_clean and q_clean in snippet_l else 0.0
            title_bonus = 0.35 if q_clean and q_clean in title_l else 0.0
            combined = hit.score * 10.0 + coverage + exact_phrase_bonus + title_bonus

            reranked.append(
                hit.model_copy(
                    update={
                        "score": combined,
                        "rerank_score": combined,
                    }
                )
            )

        reranked.sort(key=lambda h: h.score, reverse=True)
        return reranked[: max(0, top_k)]


class OpenAICompatibleReranker(BaseReranker):
    """标准 `/rerank` HTTP 精排适配器（兼容硅基流动 / Jina / Cohere 协议，如 BAAI/bge-reranker-v2-m3）。"""

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str = "",
        timeout_seconds: float = 30.0,
        max_candidates: int = 16,
    ) -> None:
        cleaned = base_url.strip().rstrip("/")
        for suffix in ("/rerank", "/embeddings"):
            if cleaned.lower().endswith(suffix):
                cleaned = cleaned[: -len(suffix)].rstrip("/")
        cleaned_model = model.strip()
        if not cleaned or not cleaned_model:
            raise ValueError("启用云端/本地 Rerank API 需要配置 RERANK_BASE_URL 与 RERANK_MODEL。")
        resolved_key = api_key.strip()
        if not resolved_key and not _is_loopback_base_url(cleaned):
            raise ValueError("访问非本机 Rerank API 必须配置 RERANK_API_KEY（或复用 EMBEDDING_API_KEY）。")

        self._endpoint = f"{cleaned}/rerank"
        self._base_url = cleaned
        self._model = cleaned_model
        self._api_key = resolved_key
        self._timeout = float(timeout_seconds)
        self._max_candidates = max(2, int(max_candidates))
        self._sync_client: Any = None
        self._async_client: Any = None

    @classmethod
    def from_config(cls, config: RAGConfig) -> OpenAICompatibleReranker:
        return cls(
            base_url=config.rerank_base_url,
            model=config.rerank_model,
            api_key=config.rerank_api_key,
            timeout_seconds=config.rerank_timeout_seconds,
            max_candidates=config.rerank_candidates,
        )

    @property
    def model_name(self) -> str:
        return self._model

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    def _build_payload(
        self,
        query: str,
        candidates: Sequence[RetrievalHit],
    ) -> dict[str, Any]:
        docs = [
            f"{h.title}\n{h.snippet}".strip() if h.title else h.snippet
            for h in candidates
        ]
        return {
            "model": self._model,
            "query": query.strip(),
            "documents": docs,
            "top_n": len(docs),
            "return_documents": False,
        }

    @staticmethod
    def _apply_results(
        candidates: Sequence[RetrievalHit],
        raw_json: dict[str, Any],
        *,
        top_k: int,
    ) -> list[RetrievalHit]:
        results = raw_json.get("results")
        if not isinstance(results, list):
            raise RuntimeError("Rerank 响应缺少 results 列表。")
        scored_hits: list[RetrievalHit] = []
        seen_indices: set[int] = set()
        for item in results:
            if not isinstance(item, dict):
                continue
            idx = item.get("index")
            rel = item.get("relevance_score")
            if not isinstance(idx, int) or idx < 0 or idx >= len(candidates) or idx in seen_indices:
                continue
            if not isinstance(rel, (int, float)) or not math.isfinite(float(rel)):
                continue
            seen_indices.add(idx)
            score_val = float(rel)
            scored_hits.append(
                candidates[idx].model_copy(
                    update={
                        "score": score_val,
                        "rerank_score": score_val,
                    }
                )
            )
        scored_hits.sort(key=lambda h: float(h.rerank_score or 0.0), reverse=True)
        return scored_hits[: max(0, top_k)]

    def _get_sync_client(self) -> Any:
        if self._sync_client is None:
            httpx_mod = importlib.import_module("httpx")
            self._sync_client = httpx_mod.Client(
                timeout=self._timeout,
                trust_env=not _is_loopback_base_url(self._base_url),
            )
        return self._sync_client

    def _get_async_client(self) -> Any:
        if self._async_client is None:
            httpx_mod = importlib.import_module("httpx")
            self._async_client = httpx_mod.AsyncClient(
                timeout=self._timeout,
                trust_env=not _is_loopback_base_url(self._base_url),
            )
        return self._async_client

    def rerank(
        self,
        query: str,
        hits: Sequence[RetrievalHit],
        *,
        top_k: int,
    ) -> list[RetrievalHit]:
        if not hits or top_k <= 0:
            return []
        candidates = list(hits[: max(self._max_candidates, top_k)])
        client = self._get_sync_client()
        resp = client.post(
            self._endpoint,
            headers=self._headers(),
            json=self._build_payload(query, candidates),
        )
        resp.raise_for_status()
        return self._apply_results(candidates, resp.json(), top_k=top_k)

    async def arerank(
        self,
        query: str,
        hits: Sequence[RetrievalHit],
        *,
        top_k: int,
    ) -> list[RetrievalHit]:
        if not hits or top_k <= 0:
            return []
        candidates = list(hits[: max(self._max_candidates, top_k)])
        client = self._get_async_client()
        resp = await client.post(
            self._endpoint,
            headers=self._headers(),
            json=self._build_payload(query, candidates),
        )
        resp.raise_for_status()
        return self._apply_results(candidates, resp.json(), top_k=top_k)

    def close(self) -> None:
        if self._sync_client is not None and hasattr(self._sync_client, "close"):
            self._sync_client.close()
            self._sync_client = None

    async def aclose(self) -> None:
        self.close()
        if self._async_client is not None and hasattr(self._async_client, "aclose"):
            await self._async_client.aclose()
            self._async_client = None


# ============================================================================
# 可选真实向量库适配器（仅在安装 `uv sync --extra rag` 且 RAG_BACKEND=qdrant 时延迟导入）
# ============================================================================
class QdrantRetriever(BaseDenseRetriever):
    """Qdrant 真实向量库检索器（支持远程 URL+API Key 与本地嵌入式 QDRANT_PATH 双模式）。

    设计要点：
    1. 延迟导入 `qdrant_client`，未安装 `--extra rag` 时抛出 `RAGDependencyError` 提示安装。
    2. 通过 `ensure_collection_and_indexes()` 幂等初始化 Collection 及 `tenant_id` /
       `allowed_roles` 的 KEYWORD Payload 索引，不侵入 Alembic 关系型迁移。
    3. 检索时在 Qdrant `Filter` 层强制按 `tenant_id` 与 `allowed_roles` 过滤，严禁跨租户或越权召回。
    """

    PAYLOAD_INDEX_FIELDS: tuple[str, ...] = ("tenant_id", "allowed_roles")

    def __init__(
        self,
        *,
        url: str | None = "http://localhost:6333",
        api_key: str | None = None,
        path: str | Path | None = None,
        collection_name: str = "agent_knowledge_base",
        embedder: BaseEmbeddingProvider | None = None,
        extra_payload_index_fields: Sequence[str] = (),
        client: Any = None,
    ) -> None:
        cleaned_path = str(path).strip() if path is not None else ""
        cleaned_url = (url or "").strip()
        if client is None and not cleaned_path and not cleaned_url:
            raise ValueError("QdrantRetriever 必须提供 url（远程模式）或 path（本地嵌入式模式）。")

        try:
            qdrant_mod = importlib.import_module("qdrant_client")
            models_mod = importlib.import_module("qdrant_client.models")
        except ModuleNotFoundError as exc:
            raise RAGDependencyError(exc.name or "qdrant_client") from exc

        self._models = models_mod
        self.collection_name = collection_name
        self.embedder = embedder or HashingEmbeddingProvider()
        self.extra_payload_index_fields = tuple(
            dict.fromkeys(f.strip() for f in extra_payload_index_fields if f and f.strip())
        )
        self.mode: str = "local_path" if cleaned_path else "remote_url"
        self._owns_client = client is None

        if client is not None:
            self._client = client
        elif cleaned_path:
            local_dir = Path(cleaned_path)
            local_dir.mkdir(parents=True, exist_ok=True)
            self._client = qdrant_mod.QdrantClient(path=str(local_dir))
        else:
            client_kwargs: dict[str, Any] = {"url": cleaned_url}
            if api_key and api_key.strip():
                client_kwargs["api_key"] = api_key.strip()
            self._client = qdrant_mod.QdrantClient(**client_kwargs)

        self.ensure_collection_and_indexes()

    @classmethod
    def from_config(
        cls,
        config: RAGConfig,
        *,
        embedder: BaseEmbeddingProvider | None = None,
        collection_name: str | None = None,
        extra_payload_index_fields: Sequence[str] = (),
        client: Any = None,
    ) -> QdrantRetriever:
        resolved_path = config.resolved_qdrant_path
        return cls(
            url=None if resolved_path is not None else config.qdrant_url,
            api_key=config.qdrant_api_key or None,
            path=resolved_path,
            collection_name=collection_name or config.qdrant_collection,
            embedder=embedder,
            extra_payload_index_fields=extra_payload_index_fields,
            client=client,
        )

    def _extract_collection_vector_size(self) -> int | None:
        if not hasattr(self._client, "get_collection"):
            return None
        info = self._client.get_collection(self.collection_name)
        config = getattr(info, "config", None)
        params = getattr(config, "params", None)
        vectors = getattr(params, "vectors", None)
        if vectors is None:
            return None
        size = getattr(vectors, "size", None)
        if isinstance(size, int):
            return size
        if isinstance(vectors, dict):
            if "size" in vectors and isinstance(vectors["size"], int):
                return vectors["size"]
            for value in vectors.values():
                nested = getattr(value, "size", None)
                if isinstance(nested, int):
                    return nested
        return None

    def ensure_collection_and_indexes(self) -> None:
        """幂等初始化 Qdrant Collection、强校验向量维度一致性并建立 KEYWORD Payload 索引。"""
        if not self._client.collection_exists(self.collection_name):
            self._client.create_collection(
                collection_name=self.collection_name,
                vectors_config=self._models.VectorParams(
                    size=self.embedder.dims,
                    distance=self._models.Distance.COSINE,
                ),
            )
        else:
            existing_size = self._extract_collection_vector_size()
            if existing_size is not None and existing_size != self.embedder.dims:
                raise EmbeddingDimensionMismatchError(
                    f"Qdrant Collection '{self.collection_name}' 已有向量维度为 {existing_size}，"
                    f"与当前 Embedding 维度 {self.embedder.dims} 不一致，已拒绝混写。"
                    "请更换新的 QDRANT_COLLECTION 或显式迁移后重试。"
                )

        if not hasattr(self._client, "create_payload_index"):
            return

        payload_schema = getattr(self._models, "PayloadSchemaType", None)
        keyword_schema = getattr(payload_schema, "KEYWORD", "keyword")
        index_fields = list(
            dict.fromkeys([*self.PAYLOAD_INDEX_FIELDS, *self.extra_payload_index_fields])
        )
        for field_name in index_fields:
            try:
                self._client.create_payload_index(
                    collection_name=self.collection_name,
                    field_name=field_name,
                    field_schema=keyword_schema,
                )
            except NotImplementedError:
                logger.debug(
                    "当前 Qdrant 本地模式不支持显式 create_payload_index(%s)，已跳过。",
                    field_name,
                )
            except Exception as exc:
                # 若索引已存在则视为幂等成功，其他异常记录告警避免阻塞初始化
                if "already exists" not in str(exc).lower():
                    logger.warning(
                        "创建 Qdrant Payload 索引 '%s' 失败（已忽略，继续运行）: %s",
                        field_name,
                        exc,
                    )

    def build_search_filter(
        self,
        ctx: RuntimeContext,
        *,
        kb_id: str | None = None,
        statuses: Sequence[str] | None = None,
    ) -> Any:
        """构造强制隔离 tenant_id 与 allowed_roles（及可选 kb_id / status）的 Qdrant Filter 对象。"""
        tenant_id = ctx.tenant_id.strip()
        if not tenant_id:
            raise ValueError("RuntimeContext.tenant_id 不能为空，禁止无租户过滤检索 Qdrant。")

        allowed_role_values = ["*", *list(ctx.roles)]
        must_conditions = [
            self._models.FieldCondition(
                key="tenant_id",
                match=self._models.MatchValue(value=tenant_id),
            ),
            self._models.FieldCondition(
                key="allowed_roles",
                match=self._models.MatchAny(any=allowed_role_values),
            ),
        ]
        if kb_id and kb_id.strip():
            must_conditions.append(
                self._models.FieldCondition(
                    key="kb_id",
                    match=self._models.MatchValue(value=kb_id.strip()),
                )
            )
        if statuses:
            cleaned_statuses = [s.strip().lower() for s in statuses if s and s.strip()]
            if cleaned_statuses:
                must_conditions.append(
                    self._models.FieldCondition(
                        key="status",
                        match=self._models.MatchAny(any=cleaned_statuses),
                    )
                )
        return self._models.Filter(must=must_conditions)

    @staticmethod
    def _point_id(chunk_id: str) -> str:
        digest = hashlib.md5(chunk_id.encode("utf-8"), usedforsecurity=False).hexdigest()
        return f"{digest[:8]}-{digest[8:12]}-{digest[12:16]}-{digest[16:20]}-{digest[20:32]}"

    def upsert_with_vectors(
        self,
        chunks: Sequence[KnowledgeChunk],
        vectors: Sequence[Sequence[float]],
    ) -> int:
        if len(chunks) != len(vectors):
            raise ValueError("chunks 与 vectors 数量不一致。")
        points = []
        for ch, raw_vec in zip(chunks, vectors, strict=True):
            vec = [float(x) for x in raw_vec]
            if len(vec) != self.embedder.dims:
                raise EmbeddingDimensionMismatchError(
                    f"向量维度 {len(vec)} 与 Qdrant Collection '{self.collection_name}' "
                    f"期望维度 {self.embedder.dims} 不一致，已拒绝写入。"
                )
            roles_payload = list(ch.allowed_roles) if ch.allowed_roles else ["*"]
            payload: dict[str, Any] = {
                "doc_id": ch.doc_id,
                "chunk_id": ch.chunk_id,
                "tenant_id": ch.tenant_id,
                "allowed_roles": roles_payload,
                "title": ch.title,
                "content": ch.content,
                "source": ch.source,
                "metadata": ch.metadata,
            }
            if ch.metadata.get("kb_id"):
                payload["kb_id"] = str(ch.metadata["kb_id"])
            if ch.metadata.get("status"):
                payload["status"] = str(ch.metadata["status"]).lower()
            points.append(
                self._models.PointStruct(
                    id=self._point_id(ch.chunk_id),
                    vector=vec,
                    payload=payload,
                )
            )
        if points:
            self._client.upsert(collection_name=self.collection_name, points=points)
        return len(points)

    def upsert(self, chunks: Sequence[KnowledgeChunk]) -> int:
        if not chunks:
            return 0
        texts = [f"{ch.title}\n{ch.content}" for ch in chunks]
        vectors = self.embedder.embed_documents(texts)
        return self.upsert_with_vectors(chunks, vectors)

    def get_vectors_by_doc_id(self, tenant_id: str, doc_id: str) -> dict[str, list[float]]:
        """读取指定文档在当前 Collection 的已有向量（供发布阶段从 staging 复用）。"""
        if not hasattr(self._client, "scroll"):
            return {}
        flt = self._models.Filter(
            must=[
                self._models.FieldCondition(
                    key="tenant_id",
                    match=self._models.MatchValue(value=tenant_id),
                ),
                self._models.FieldCondition(
                    key="doc_id",
                    match=self._models.MatchValue(value=doc_id),
                ),
            ]
        )
        found: dict[str, list[float]] = {}
        offset: Any = None
        while True:
            points, next_offset = self._client.scroll(
                collection_name=self.collection_name,
                scroll_filter=flt,
                limit=256,
                offset=offset,
                with_payload=True,
                with_vectors=True,
            )
            for pt in points:
                payload = dict(getattr(pt, "payload", None) or {})
                cid = str(payload.get("chunk_id", ""))
                vec = getattr(pt, "vector", None)
                if cid and isinstance(vec, list):
                    found[cid] = [float(x) for x in vec]
            if next_offset is None or not points:
                break
            offset = next_offset
        return found

    def delete_by_doc_id(self, tenant_id: str, doc_id: str) -> int:
        flt = self._models.Filter(
            must=[
                self._models.FieldCondition(
                    key="tenant_id",
                    match=self._models.MatchValue(value=tenant_id),
                ),
                self._models.FieldCondition(
                    key="doc_id",
                    match=self._models.MatchValue(value=doc_id),
                ),
            ]
        )
        self._client.delete(
            collection_name=self.collection_name,
            points_selector=self._models.FilterSelector(filter=flt),
        )
        return 1

    def search_by_vector(
        self,
        query_vector: Sequence[float],
        ctx: RuntimeContext,
        *,
        top_k: int = 10,
        kb_id: str | None = None,
        statuses: Sequence[str] | None = None,
    ) -> list[RetrievalHit]:
        vec = [float(x) for x in query_vector]
        if len(vec) != self.embedder.dims:
            raise EmbeddingDimensionMismatchError(
                f"查询向量维度 {len(vec)} 与 Qdrant Collection '{self.collection_name}' "
                f"期望维度 {self.embedder.dims} 不一致。"
            )
        flt = self.build_search_filter(ctx, kb_id=kb_id, statuses=statuses)
        response = self._client.query_points(
            collection_name=self.collection_name,
            query=vec,
            query_filter=flt,
            limit=max(1, top_k),
        )
        hits: list[RetrievalHit] = []
        for rank, point in enumerate(getattr(response, "points", []), start=1):
            payload = dict(point.payload or {})
            vec_score = float(point.score or 0.0)
            hits.append(
                RetrievalHit(
                    doc_id=str(payload.get("doc_id", "")),
                    chunk_id=str(payload.get("chunk_id", "")),
                    title=str(payload.get("title", "")),
                    source=str(payload.get("source", "")),
                    score=vec_score,
                    vector_score=vec_score,
                    snippet=str(payload.get("content", "")),
                    tenant_id=str(payload.get("tenant_id", "")),
                    allowed_roles=list(payload.get("allowed_roles", [])),
                    vector_rank=rank,
                    metadata=dict(payload.get("metadata", {})),
                )
            )
        return hits

    def search(
        self,
        query: str,
        ctx: RuntimeContext,
        *,
        top_k: int = 10,
        kb_id: str | None = None,
        statuses: Sequence[str] | None = None,
    ) -> list[RetrievalHit]:
        query_vector = self.embedder.embed_query(query)
        return self.search_by_vector(
            query_vector,
            ctx,
            top_k=top_k,
            kb_id=kb_id,
            statuses=statuses,
        )

    def close(self) -> None:
        if self._owns_client and hasattr(self._client, "close"):
            self._client.close()


# 向后兼容别名
QdrantDenseRetriever = QdrantRetriever
