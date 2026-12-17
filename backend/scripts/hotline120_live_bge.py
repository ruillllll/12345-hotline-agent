"""Encode new LLM rewrites with the same local BGE model as the frozen corpus."""
from __future__ import annotations

import asyncio
from pathlib import Path

import numpy as np

from scripts.gov12345_scale_models import LocalBGE
from scripts.hotline120_bge import CachedBGE
from scripts.hotline120_data import require, sha


class LiveBGE:
    """Query encoder for the isolated evaluation. Never modify the frozen vectors."""

    def __init__(self, cached: CachedBGE, model_dir: Path):
        self.cached = cached
        self.provider, self.dim = cached.provider, cached.dim
        self.meta, self.digest = cached.meta, cached.digest
        # LocalBGE validates on-disk hashes. Also bind the manifest to the model
        # used for the existing Milvus collection, including its query prefix.
        self.model = LocalBGE(model_dir)
        require({"onnx/model_int8.onnx", "tokenizer.json"} <= self.meta["file_sha256"].keys()
                and all(self.model.meta[key] == self.meta[key] for key in
                        ("base_model", "revision", "query_instruction", "file_sha256")),
                "BGE query encoder does not match the frozen corpus")
        self._queries: dict[str, np.ndarray] = {}
        self._lock = asyncio.Lock()

    @property
    def encoded(self) -> int:
        return len(self._queries)

    async def embed(self, texts: list[str]) -> list[list[float]]:
        keys = [sha(text) for text in texts]
        frozen = self.cached.vectors
        async with self._lock:
            missing = {key: text for key, text in zip(keys, texts) if key not in frozen and key not in self._queries}
            if missing:
                vectors = await asyncio.to_thread(self.model.encode, list(missing.values()), query=True)
                require(vectors.shape == (len(missing), self.dim) and np.isfinite(vectors).all()
                        and np.allclose(np.linalg.norm(vectors, axis=1), 1, atol=1e-4),
                        "invalid live BGE query embeddings")
                self._queries.update(zip(missing, vectors))
        return [(frozen[key] if key in frozen else self._queries[key]).tolist() for key in keys]
