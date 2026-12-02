"""Embedding + reranker back-ends.

Embedding back-ends (EMBED_BACKEND):
  sentence-transformers  real neural embeddings (default model BAAI/bge-small-en-v1.5)
  fastembed              same BGE models via ONNX Runtime, no PyTorch needed
  tfidf                  offline fallback: TF-IDF (word 1-2 grams) + LSA (TruncatedSVD) -> dense vectors
  auto                   try sentence-transformers, then fastembed, then tfidf
"""
from __future__ import annotations

import logging
import pickle
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)

BGE_QUERY_PREFIX = "Represent this sentence for searching relevant passages: "


def _normalize(x: np.ndarray) -> np.ndarray:
    x = np.asarray(x, dtype=np.float32)
    n = np.linalg.norm(x, axis=1, keepdims=True)
    n[n == 0] = 1.0
    return x / n


class Embedder:
    backend: str = "base"
    model_name: str = ""

    def encode_docs(self, texts: list[str]) -> np.ndarray:  # pragma: no cover - interface
        raise NotImplementedError

    def encode_query(self, text: str) -> np.ndarray:  # pragma: no cover - interface
        raise NotImplementedError

    def save(self, index_dir: Path) -> None:
        pass


class STEmbedder(Embedder):
    backend = "sentence-transformers"

    def __init__(self, model_name: str, batch_size: int = 64):
        from sentence_transformers import SentenceTransformer

        self.model_name = model_name
        self.batch_size = batch_size
        self.model = SentenceTransformer(model_name, device=None)
        self.query_prefix = BGE_QUERY_PREFIX if "bge" in model_name.lower() and "m3" not in model_name.lower() else ""

    def encode_docs(self, texts):
        return _normalize(self.model.encode(texts, batch_size=self.batch_size, show_progress_bar=True, normalize_embeddings=True))

    def encode_query(self, text):
        return _normalize(self.model.encode([self.query_prefix + text], normalize_embeddings=True))[0]


class FastEmbedder(Embedder):
    backend = "fastembed"

    def __init__(self, model_name: str, batch_size: int = 64):
        from fastembed import TextEmbedding

        self.model_name = model_name
        self.batch_size = batch_size
        self.model = TextEmbedding(model_name=model_name)

    def encode_docs(self, texts):
        return _normalize(np.array(list(self.model.passage_embed(texts, batch_size=self.batch_size))))

    def encode_query(self, text):
        return _normalize(np.array(list(self.model.query_embed([text]))))[0]


class TfidfLsaEmbedder(Embedder):
    """Fully offline dense fallback. Not as good as a neural model, but keeps the hybrid pipeline intact."""

    backend = "tfidf"

    def __init__(self, dims: int = 256):
        self.model_name = f"tfidf-lsa-{dims}"
        self.dims = dims
        self.vec = None
        self.svd = None

    def fit(self, texts: list[str]):
        from sklearn.decomposition import TruncatedSVD
        from sklearn.feature_extraction.text import TfidfVectorizer

        from .utils import tokenize

        self.vec = TfidfVectorizer(tokenizer=tokenize, lowercase=False, token_pattern=None, ngram_range=(1, 2),
                                   sublinear_tf=True, min_df=2, max_features=200_000)
        X = self.vec.fit_transform(texts)
        k = min(self.dims, X.shape[1] - 1)
        self.svd = TruncatedSVD(n_components=k, random_state=0)
        self.svd.fit(X)
        return self

    def encode_docs(self, texts):
        if self.vec is None:
            self.fit(texts)
        return _normalize(self.svd.transform(self.vec.transform(texts)))

    def encode_query(self, text):
        return _normalize(self.svd.transform(self.vec.transform([text])))[0]

    def save(self, index_dir: Path):
        with open(index_dir / "tfidf_lsa.pkl", "wb") as fh:
            pickle.dump({"vec": self.vec, "svd": self.svd, "dims": self.dims}, fh)

    @classmethod
    def load(cls, index_dir: Path):
        with open(index_dir / "tfidf_lsa.pkl", "rb") as fh:
            d = pickle.load(fh)
        e = cls(d["dims"])
        e.vec, e.svd = d["vec"], d["svd"]
        return e


def make_embedder(backend: str, model_name: str, batch_size: int = 64) -> Embedder:
    backend = (backend or "auto").lower()
    errors = []
    order = [backend] if backend != "auto" else ["sentence-transformers", "fastembed", "tfidf"]
    for b in order:
        try:
            if b == "sentence-transformers":
                return STEmbedder(model_name, batch_size)
            if b == "fastembed":
                return FastEmbedder(model_name, batch_size)
            if b == "tfidf":
                return TfidfLsaEmbedder()
            raise ValueError(f"unknown EMBED_BACKEND {b}")
        except Exception as ex:  # missing package / model download blocked
            errors.append(f"{b}: {type(ex).__name__}: {str(ex)[:200]}")
            log.warning("Embedding backend %s unavailable: %s", b, ex)
    raise RuntimeError("No embedding backend available:\n" + "\n".join(errors))


def load_embedder(manifest: dict, index_dir: Path, batch_size: int = 64) -> Embedder:
    b = manifest["embed_backend"]
    if b == "tfidf":
        return TfidfLsaEmbedder.load(index_dir)
    return make_embedder(b, manifest["embed_model"], batch_size)


# ------------------------------------------------------------------------------------------
# Cross-encoder reranker
# ------------------------------------------------------------------------------------------
class Reranker:
    def __init__(self, model_name: str):
        self.model_name = model_name
        self.kind = None
        self.model = None
        try:
            from sentence_transformers import CrossEncoder

            self.model = CrossEncoder(model_name, max_length=512)
            self.kind = "sentence-transformers"
        except Exception as ex:
            log.warning("sentence-transformers CrossEncoder unavailable (%s); trying fastembed", ex)
            try:
                from fastembed.rerank.cross_encoder import TextCrossEncoder

                self.model = TextCrossEncoder(model_name=model_name)
                self.kind = "fastembed"
            except Exception as ex2:
                log.warning("Reranker disabled: %s", ex2)

    @property
    def available(self) -> bool:
        return self.model is not None

    def score(self, query: str, passages: list[str]) -> list[float]:
        if not self.available or not passages:
            return [0.0] * len(passages)
        if self.kind == "sentence-transformers":
            return [float(s) for s in self.model.predict([(query, p) for p in passages], show_progress_bar=False)]
        return [float(s) for s in self.model.rerank(query, passages)]
