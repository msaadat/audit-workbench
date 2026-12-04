"""Local sentence embeddings with a dependency-free lexical fallback.

The search backend is chosen once, on first use, in this order:

1. ``WORKBENCH_EMBEDDING_BACKEND=hashing`` forces the hashing fallback (the
   test suite sets it, so tests neither load a model nor depend on one).
2. ``bge-small-en-v1.5`` through fastembed, from ``FASTEMBED_MODEL_DIR``
   (``WORKBENCH_EMBEDDING_MODEL_DIR`` overrides it). ``manage.py
   fetch-embedding-model`` puts it there; nothing here ever downloads.
3. A generic ONNX sentence encoder in ``assets/embedding`` (``model.onnx``
   plus ``tokenizer.json``).
4. The hashing backend, with ``status()["error"]`` saying why.

No backend makes a network call. A missing or broken model degrades search to
the fallback rather than failing it.
"""

from __future__ import annotations

import hashlib
import math
import os
import re
import threading
from array import array
from pathlib import Path
from typing import Protocol, Sequence

TOKEN_RE = re.compile(r"[a-z0-9]+(?:[._/-][a-z0-9]+)*", re.I)


class EmbeddingBackend(Protocol):
    model_id: str
    model_sha256: str
    dimension: int
    tokenizer_version: str

    def encode(self, texts: Sequence[str]) -> list[list[float]]: ...


def _tokens(text: str) -> list[str]:
    return TOKEN_RE.findall(str(text or "").casefold())


_CONCEPTS = {
    "approve": "authorization", "approved": "authorization", "approval": "authorization",
    "authorize": "authorization", "authorized": "authorization",
    "buy": "procurement", "purchase": "procurement", "purchases": "procurement",
    "supplier": "vendor", "suppliers": "vendor", "employee": "staff", "employees": "staff",
    "inspect": "review", "inspected": "review", "checking": "review", "checked": "review",
    "quarterly": "three-month", "annually": "yearly", "annual": "yearly",
}


def _features(text: str) -> list[str]:
    tokens = _tokens(text)
    concepts = [_CONCEPTS.get(token, token) for token in tokens]
    return tokens + concepts + [f"{a}_{b}" for a, b in zip(concepts, concepts[1:])]


class HashingEmbeddingBackend:
    """Small, deterministic CPU backend used as the always-available runtime.

    It is not presented as a neural model.  It supplies stable normalized
    vectors for exact cosine search and makes the lexical-only degradation
    path useful in locked-down installs where the bundled ONNX asset cannot be
    loaded.
    """

    model_id = "local-hashing-embeddings-v1"
    model_sha256 = hashlib.sha256(model_id.encode()).hexdigest()
    dimension = 384
    tokenizer_version = "audit-tokenizer-v1"
    #: How much this backend's ranking counts in search's rank fusion. None:
    #: its vectors re-encode the words with hash collisions, so its ranking is
    #: a noisier keyword ranking rather than a second opinion. Measured on the
    #: Test workspace (4 December 2026), every weight above zero pushed some
    #: literal query down — "IT outsourcing approval flow BITC" from rank 1 to
    #: out of the top six at full weight — and no weight lifted the reworded
    #: query into it. Its cosine still admits a candidate and breaks ties, so
    #: a page no keyword reaches is still found by its synonyms.
    rank_fusion_weight = 0.0

    def encode(self, texts: Sequence[str]) -> list[list[float]]:
        output: list[list[float]] = []
        for text in texts:
            vector = array("f", [0.0]) * self.dimension
            features = _features(text)
            for feature in features:
                digest = hashlib.blake2b(feature.encode(), digest_size=8).digest()
                value = int.from_bytes(digest, "little")
                vector[value % self.dimension] += -1.0 if value & 1 else 1.0
            norm = math.sqrt(sum(value * value for value in vector))
            output.append([value / norm for value in vector] if norm else list(vector))
        return output


_ASSETS_DIR = Path(__file__).resolve().parent / "assets" / "embedding"
FASTEMBED_MODEL_NAME = "BAAI/bge-small-en-v1.5"
#: The files fastembed's quantised build (``Qdrant/bge-small-en-v1.5-onnx-Q``)
#: is loaded from, all of them required.
FASTEMBED_MODEL_FILES = (
    "model_optimized.onnx",
    "tokenizer.json",
    "tokenizer_config.json",
    "special_tokens_map.json",
    "config.json",
)
FASTEMBED_MODEL_DIR = _ASSETS_DIR / "bge-small-en-v1.5"


def fastembed_model_dir() -> Path:
    override = os.environ.get("WORKBENCH_EMBEDDING_MODEL_DIR", "").strip()
    return Path(override) if override else FASTEMBED_MODEL_DIR


class FastEmbedBackend:
    """``bge-small-en-v1.5`` (quantised ONNX, 384 dimensions) through fastembed.

    Loaded only from a local folder (``specific_model_path``), so it never
    reaches the Hugging Face hub; fastembed truncates input at the model's 512
    tokens. Queries go through ``query_embed`` and passages through
    ``passage_embed``, so a model that encodes the two differently is served.
    """

    model_id = FASTEMBED_MODEL_NAME
    dimension = 384
    tokenizer_version = "fastembed-bge-small-en-v1.5-q"
    rank_fusion_weight = 1.0
    #: bge's retrieval instruction ("Represent this sentence for searching
    #: relevant passages: "), prefixed to a query when set. Off: on the Test
    #: workspace's queries (4 December 2026) it found one literal target fewer
    #: than the bare query, and fastembed calls it "not so necessary" for v1.5.
    QUERY_INSTRUCTION = ""

    def __init__(self, model_dir: Path):
        from fastembed import TextEmbedding  # type: ignore

        model_dir = Path(model_dir)
        missing = [name for name in FASTEMBED_MODEL_FILES if not (model_dir / name).is_file()]
        if missing:
            raise FileNotFoundError(
                f"Embedding model files missing from {model_dir}: {', '.join(missing)}."
            )
        digest = hashlib.sha256()
        with (model_dir / "model_optimized.onnx").open("rb") as handle:
            for block in iter(lambda: handle.read(1 << 20), b""):
                digest.update(block)
        self.model_sha256 = digest.hexdigest()
        self.model_dir = model_dir
        self._model = TextEmbedding(
            model_name=FASTEMBED_MODEL_NAME,
            specific_model_path=str(model_dir),
            local_files_only=True,
        )

    def encode(self, texts: Sequence[str]) -> list[list[float]]:
        return [
            [float(value) for value in vector]
            for vector in self._model.passage_embed([str(text or "") for text in texts])
        ]

    def encode_query(self, text: str) -> list[float]:
        vector = next(iter(self._model.query_embed([self.QUERY_INSTRUCTION + str(text or "")])))
        return [float(value) for value in vector]


class OnnxSentenceEmbeddingBackend:
    """CPU-only bundled ONNX sentence encoder; never downloads model files.

    Deployments can place ``model.onnx`` and ``tokenizer.json`` in the
    configured directory. Optional runtime imports stay isolated here so a
    missing/corrupt bundle degrades cleanly.
    """

    tokenizer_version = "tokenizers-json-v1"
    #: A sentence model's ranking is the semantic opinion rank fusion exists to
    #: weigh, so it counts as much as the keyword ranking. Whether one is
    #: bundled at all is plan step 4.4.
    rank_fusion_weight = 1.0

    def __init__(self, model_dir: Path, *, model_id: str = "bundled-sentence-encoder"):
        import numpy as np  # type: ignore
        import onnxruntime as ort  # type: ignore
        from tokenizers import Tokenizer  # type: ignore

        self._np = np
        self.model_path = Path(model_dir) / "model.onnx"
        tokenizer_path = Path(model_dir) / "tokenizer.json"
        if not self.model_path.is_file() or not tokenizer_path.is_file():
            raise FileNotFoundError("Bundled embedding model or tokenizer is missing.")
        self.model_id = model_id
        self.model_sha256 = hashlib.sha256(self.model_path.read_bytes()).hexdigest()
        self._tokenizer = Tokenizer.from_file(str(tokenizer_path))
        self._session = ort.InferenceSession(str(self.model_path), providers=["CPUExecutionProvider"])
        shape = self._session.get_outputs()[0].shape
        self.dimension = int(shape[-1]) if isinstance(shape[-1], int) else 384

    def encode(self, texts: Sequence[str]) -> list[list[float]]:
        encodings = self._tokenizer.encode_batch([str(text or "") for text in texts])
        width = max((len(item.ids) for item in encodings), default=1)
        input_ids, masks = [], []
        for item in encodings:
            length = len(item.ids); padding = width - length
            input_ids.append(item.ids + [0] * padding)
            masks.append([1] * length + [0] * padding)
        ids = self._np.asarray(input_ids, dtype=self._np.int64)
        mask = self._np.asarray(masks, dtype=self._np.int64)
        expected = {value.name for value in self._session.get_inputs()}
        feed = {"input_ids": ids, "attention_mask": mask}
        if "token_type_ids" in expected:
            feed["token_type_ids"] = self._np.zeros_like(ids)
        hidden = self._session.run(None, {key: value for key, value in feed.items() if key in expected})[0]
        weights = mask[..., None]
        pooled = (hidden * weights).sum(axis=1) / self._np.maximum(weights.sum(axis=1), 1)
        norms = self._np.linalg.norm(pooled, axis=1, keepdims=True)
        return (pooled / self._np.maximum(norms, 1e-12)).astype(self._np.float32).tolist()


_backend: EmbeddingBackend | None = None
_backend_error: str | None = None
_loaded = False
_load_lock = threading.Lock()


def _load_bundled() -> tuple[EmbeddingBackend, str | None]:
    """The best backend this install has, and why it is not a better one."""

    if os.environ.get("WORKBENCH_EMBEDDING_BACKEND", "").strip().lower() == "hashing":
        return HashingEmbeddingBackend(), None
    reasons: list[str] = []
    model_dir = fastembed_model_dir()
    if model_dir.exists():
        try:
            return FastEmbedBackend(model_dir), None
        except Exception as error:
            reasons.append(f"bge-small-en-v1.5 unavailable: {error}")
    else:
        reasons.append(
            f"bge-small-en-v1.5 not installed at {model_dir} "
            "(run `manage.py fetch-embedding-model`)"
        )
    if (_ASSETS_DIR / "model.onnx").is_file():
        try:
            return OnnxSentenceEmbeddingBackend(_ASSETS_DIR), None
        except Exception as error:
            reasons.append(f"bundled ONNX encoder unavailable: {error}")
    return HashingEmbeddingBackend(), "; ".join(reasons) + "; using the local hashing fallback."


def set_backend(backend: EmbeddingBackend | None, error: str | None = None) -> None:
    """Install a bundled/test backend. ``None`` explicitly enables lexical-only search."""
    global _backend, _backend_error, _loaded
    with _load_lock:
        _backend, _backend_error, _loaded = backend, error, True


def get_backend() -> EmbeddingBackend | None:
    """The process's backend, loaded on first use rather than at import.

    Loading the model costs about a second and imports onnxruntime; the
    sandbox child and every script that never searches should pay neither.
    """

    global _backend, _backend_error, _loaded
    if not _loaded:
        with _load_lock:
            if not _loaded:
                _backend, _backend_error = _load_bundled()
                _loaded = True
    return _backend


def encode_query(backend: EmbeddingBackend, query: str) -> list[float]:
    """A query's vector: the backend's query encoding where it has one."""

    encode = getattr(backend, "encode_query", None)
    return list(encode(query)) if callable(encode) else backend.encode([query])[0]


def runtime_identity() -> str:
    backend = get_backend()
    if backend is None:
        return "lexical-only:audit-tokenizer-v1"
    return ":".join((backend.model_sha256, str(backend.dimension), backend.tokenizer_version))


def status() -> dict:
    backend = get_backend()
    return {
        "available": backend is not None,
        "lexical_fallback": True,
        "backend": getattr(backend, "model_id", None),
        "model_sha256": getattr(backend, "model_sha256", None),
        "dimension": getattr(backend, "dimension", None),
        "tokenizer_version": getattr(backend, "tokenizer_version", "audit-tokenizer-v1"),
        "runtime_identity": runtime_identity(),
        "error": _backend_error,
    }
