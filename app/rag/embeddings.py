from __future__ import annotations

import pickle
from abc import ABC, abstractmethod
from pathlib import Path

import httpx
import numpy as np
from sklearn.decomposition import TruncatedSVD
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.preprocessing import normalize

from app.rag.tokenizer import tokenize_for_fts


class BaseEmbedder(ABC):
    """Pluggable dense vector embedder contract."""

    kind: str

    @abstractmethod
    def fit_documents(self, texts: list[str]) -> np.ndarray:
        """Fit (if corpus-dependent) and encode documents into L2-normalized float32 matrix."""

    @abstractmethod
    def embed_query(self, query: str) -> np.ndarray:
        """Encode a single search query into an L2-normalized float32 vector."""

    def save(self, path: Path) -> None:
        return None


def _fts_tokenizer(text: str) -> list[str]:
    """Top-level picklable tokenizer function for TfidfVectorizer."""
    return tokenize_for_fts(text).split()


class LocalLsaEmbedder(BaseEmbedder):
    """
    Offline zero-download semantic embedder combining mixed register/CJK tokenization,
    character n-gram TF-IDF, and TruncatedSVD latent semantic projection.
    """

    kind = "local-lsa-v1"

    def __init__(self, n_components: int = 256) -> None:
        self._n_components = n_components
        self._word_vec = TfidfVectorizer(
            tokenizer=_fts_tokenizer,
            token_pattern=None,
            lowercase=False,
            sublinear_tf=True,
            max_features=24_000,
        )
        self._char_vec = TfidfVectorizer(
            analyzer="char_wb",
            ngram_range=(2, 4),
            lowercase=True,
            sublinear_tf=True,
            max_features=24_000,
        )
        self._svd: TruncatedSVD | None = None

    def fit_documents(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, 1), dtype=np.float32)

        from scipy.sparse import hstack

        w_mat = self._word_vec.fit_transform(texts)
        c_mat = self._char_vec.fit_transform(texts)
        combined = hstack([w_mat * 1.2, c_mat * 0.8]).tocsr()

        max_dim = max(1, min(self._n_components, combined.shape[0] - 1, combined.shape[1] - 1))
        if max_dim >= 2:
            self._svd = TruncatedSVD(n_components=max_dim, random_state=42)
            dense = self._svd.fit_transform(combined)
        else:
            self._svd = None
            dense = combined.toarray()

        normed = normalize(dense, norm="l2", axis=1)
        return np.asarray(normed, dtype=np.float32)

    def embed_query(self, query: str) -> np.ndarray:
        from scipy.sparse import hstack

        w_q = self._word_vec.transform([query])
        c_q = self._char_vec.transform([query])
        combined = hstack([w_q * 1.2, c_q * 0.8]).tocsr()
        dense = self._svd.transform(combined) if self._svd is not None else combined.toarray()
        normed = normalize(dense, norm="l2", axis=1)
        return np.asarray(normed[0], dtype=np.float32)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("wb") as fp:
            pickle.dump(
                {
                    "n_components": self._n_components,
                    "word_vec": self._word_vec,
                    "char_vec": self._char_vec,
                    "svd": self._svd,
                },
                fp,
            )

    @classmethod
    def load(cls, path: Path) -> LocalLsaEmbedder:
        with path.open("rb") as fp:
            payload = pickle.load(fp)
        inst = cls(n_components=payload["n_components"])
        inst._word_vec = payload["word_vec"]
        inst._char_vec = payload["char_vec"]
        inst._svd = payload["svd"]
        return inst


class OpenAICompatibleEmbedder(BaseEmbedder):
    """Optional API-backed neural embedder (BGE-M3 / OpenAI / Ollama / SiliconFlow)."""

    kind = "openai-api"

    def __init__(self, base_url: str, api_key: str, model: str, batch_size: int = 32) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._model = model
        self._batch_size = batch_size

    def fit_documents(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, 1), dtype=np.float32)
        vectors: list[list[float]] = []
        headers = {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}
        with httpx.Client(timeout=60.0) as client:
            for start in range(0, len(texts), self._batch_size):
                batch = texts[start : start + self._batch_size]
                resp = client.post(
                    f"{self._base_url}/embeddings",
                    headers=headers,
                    json={"model": self._model, "input": batch},
                )
                resp.raise_for_status()
                data = resp.json()["data"]
                data.sort(key=lambda item: item["index"])
                vectors.extend(item["embedding"] for item in data)
        mat = np.asarray(vectors, dtype=np.float32)
        return np.asarray(normalize(mat, norm="l2", axis=1), dtype=np.float32)

    def embed_query(self, query: str) -> np.ndarray:
        return self.fit_documents([query])[0]
