"""Embedding providers.

* ``HashEmbeddingProvider`` - deterministic, offline, zero-dependency. It uses a
  feature-hashing (hashing trick) bag-of-ngrams projection. It is NOT a semantic
  model, but it gives stable, reproducible vectors that make the whole pipeline
  testable without network access; the lexical half of the hybrid retriever
  (Arabic FTS + trigram) compensates for its lack of semantics.
* ``OpenAIEmbeddingProvider`` - real semantic embeddings, recommended for
  production (``text-embedding-3-large`` with ``dimensions=EMBEDDING_DIM``).
"""
from __future__ import annotations

import asyncio
import hashlib
import itertools
import math
import time
from collections.abc import Sequence
from typing import Protocol

from app.core.config import settings
from app.core.errors import LLMError
from app.core.logging import get_logger
from app.core.text_utils import normalize_arabic
from app.llm.retry import attempt_timeout, is_retryable, retry_delay

logger = get_logger(__name__)


class EmbeddingProvider(Protocol):
    model: str
    dim: int

    #: Whether similarity values are semantically meaningful and comparable to
    #: the absolute scale ``min_citation_score`` is calibrated on.
    semantic: bool

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...

    async def embed_query(self, text: str) -> list[float]: ...


class HashEmbeddingProvider:
    """Deterministic hashing-trick embeddings over words, bigrams and 4-grams."""

    #: Similarity here measures shared n-grams, not meaning, and it is compressed
    #: into a narrow band near zero (measured ~0.04-0.12 for topically related
    #: Arabic legal text). It is not on the semantic scale, so the citation floor
    #: is scaled down to stay a relevance filter instead of rejecting everything.
    semantic = False
    citation_threshold_scale = 0.25

    def __init__(self, dim: int | None = None) -> None:
        self.dim = dim or settings.embedding_dim
        self.model = f"hash-{self.dim}"

    @staticmethod
    def _features(text: str) -> list[str]:
        tokens = normalize_arabic(text).split()
        features = list(tokens)
        features.extend(f"{a}_{b}" for a, b in itertools.pairwise(tokens))
        joined = "".join(tokens)
        features.extend(joined[i : i + 4] for i in range(max(0, len(joined) - 3)))
        return features or ["∅"]

    def _embed_one(self, text: str) -> list[float]:
        vector = [0.0] * self.dim
        for feature in self._features(text):
            digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
            index = int.from_bytes(digest[:4], "big") % self.dim
            sign = 1.0 if digest[4] & 1 else -1.0
            vector[index] += sign
        norm = math.sqrt(sum(v * v for v in vector))
        return [v / norm for v in vector] if norm else vector

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._embed_one(t) for t in texts]

    async def embed_query(self, text: str) -> list[float]:
        return self._embed_one(text)


class OpenAIEmbeddingProvider:
    semantic = True
    citation_threshold_scale = 1.0

    def __init__(self) -> None:
        try:
            from openai import AsyncOpenAI
        except ImportError as exc:  # pragma: no cover - optional dependency
            raise LLMError("مكتبة openai غير مثبتة", details="pip install openai") from exc

        if not settings.llm_api_key:
            raise LLMError("EMBEDDING_PROVIDER=openai يتطلب مفتاح API (LLM_API_KEY)")
        self._client = AsyncOpenAI(
            api_key=settings.llm_api_key, base_url=settings.llm_base_url or None
        )
        self.model = settings.embedding_model
        self.dim = settings.embedding_dim

    async def _embed_batch(self, texts: Sequence[str]) -> list[list[float]]:
        """One embedding request, retried on transient provider failures.

        Re-indexing issues one request per batch, so a rate-limited provider
        would otherwise abandon the run midway and leave the corpus partially
        embedded - vectors that silently belong to a different model.
        """
        last_exc: Exception | None = None
        # Bounded per batch, like a chat completion: retrying a provider that
        # never answers must fail rather than stall the run.
        deadline = time.monotonic() + settings.llm_call_budget_seconds
        for attempt in range(settings.llm_max_retries + 1):
            timeout = attempt_timeout(deadline, settings.llm_embeddings_timeout_seconds)
            if timeout <= 0:
                break
            try:
                response = await self._client.embeddings.create(
                    model=self.model,
                    input=list(texts),
                    dimensions=self.dim,
                    timeout=timeout,
                )
                return [item.embedding for item in response.data]
            except Exception as exc:
                last_exc = exc
                if attempt >= settings.llm_max_retries or not is_retryable(exc):
                    break
                delay = retry_delay(exc, attempt)
                logger.warning(
                    "transient embedding failure, retrying",
                    extra={"attempt": attempt + 1, "delay": delay, "error": str(exc)[:200]},
                )
                await asyncio.sleep(delay)
        raise LLMError("فشل توليد المتجهات (embeddings)", details=str(last_exc)) from last_exc

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        return await self._embed_batch(texts)

    async def embed_query(self, text: str) -> list[float]:
        return (await self._embed_batch([text]))[0]


def build_embedding_provider() -> EmbeddingProvider:
    if settings.embedding_provider == "openai":
        return OpenAIEmbeddingProvider()
    return HashEmbeddingProvider()


embedding_provider: EmbeddingProvider = build_embedding_provider()
