from __future__ import annotations

from extensions.rag.engines import (
    BaseDenseRetriever,
    BaseEmbeddingProvider,
    BaseReranker,
    BaseSparseRetriever,
    HashingEmbeddingProvider,
    InMemoryVectorRetriever,
    LexicalOverlapReranker,
    OpenAICompatibleEmbeddingProvider,
    PurePythonBM25Retriever,
    QdrantDenseRetriever,
    QdrantRetriever,
)
from extensions.rag.models import (
    EmbeddingConfigError,
    EmbeddingDimensionMismatchError,
    EmbeddingModelMismatchError,
    KnowledgeChunk,
    RAGConfig,
    RAGDependencyError,
    RetrievalHit,
    SearchResult,
)
from extensions.rag.pipeline import HybridRAGPipeline, reciprocal_rank_fusion
from extensions.rag.plugin import (
    EXTENSION_NAME,
    EXTENSION_VERSION,
    create_rag_pipeline,
    register_rag_tools,
    setup,
    shutdown,
)

__all__ = [
    "EXTENSION_NAME",
    "EXTENSION_VERSION",
    "BaseDenseRetriever",
    "BaseEmbeddingProvider",
    "BaseReranker",
    "BaseSparseRetriever",
    "EmbeddingConfigError",
    "EmbeddingDimensionMismatchError",
    "EmbeddingModelMismatchError",
    "HashingEmbeddingProvider",
    "HybridRAGPipeline",
    "InMemoryVectorRetriever",
    "KnowledgeChunk",
    "LexicalOverlapReranker",
    "OpenAICompatibleEmbeddingProvider",
    "PurePythonBM25Retriever",
    "QdrantDenseRetriever",
    "QdrantRetriever",
    "RAGConfig",
    "RAGDependencyError",
    "RetrievalHit",
    "SearchResult",
    "create_rag_pipeline",
    "reciprocal_rank_fusion",
    "register_rag_tools",
    "setup",
    "shutdown",
]
