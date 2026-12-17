"""
embeddings.py

Embedding clients for RAG and memory vector search.

Priority order:
  1. HTTP API (Ollama / vLLM / llama.cpp) — set EMBEDDING_URL in .env
  2. Local fastembed (ONNX, ~50MB) — zero config fallback

Set EMBEDDING_URL in .env, e.g.:
  EMBEDDING_URL=http://localhost:11434/v1/embeddings   (ollama)
  EMBEDDING_URL=http://localhost:8000/v1/embeddings    (vllm / llama.cpp)
"""

import os

from src.constants import FASTEMBED_CACHE_DIR, EMBEDDING_ENDPOINT_FILE

# Windows: force HuggingFace/fastembed to COPY model files rather than symlink
# them. On a network-share/UNC cache dir Windows can't follow HF's symlinks
# ([WinError 1463] "symbolic link cannot be followed"), so ONNX fails to load the
# model and semantic memory dies. huggingface_hub reads this flag at import time,
# so it must be set before huggingface_hub is first imported — hence module-top.
# (app.py sets the same guard for the server entrypoint.)
if os.name == "nt":
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS", "1")
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

import glob
import json
import logging
from pathlib import Path
import re
import shutil
import threading
import time

import numpy as np
import httpx
from typing import List, Optional

from src.runtime_paths import get_app_root

logger = logging.getLogger(__name__)

_DEFAULT_MODEL = "all-minilm:l6-v2"
_DEFAULT_FASTEMBED_MODEL = "sentence-transformers/all-MiniLM-L6-v2"


def _normalize_embedding_url(raw: Optional[str]) -> str:
    """Return a usable http(s) URL, or "" when nothing was configured.

    docker-compose injects ``EMBEDDING_URL=${EMBEDDING_URL:-}``, which sets the
    variable to an EMPTY string when the host hasn't defined it. Passing that
    straight to httpx raises "Request URL is missing an 'http://' or 'https://'
    protocol." and needlessly trips the HTTP lane. Treat empty as unset, and
    add the scheme when the user typed a bare ``host:port/path``.
    """
    url = (raw or "").strip()
    if not url:
        return ""
    if "://" not in url:
        url = "http://" + url
    return url


class EmbeddingClient:
    """Drop-in replacement for SentenceTransformer.encode() using an HTTP API."""

    def __init__(self, url: Optional[str] = None, model: Optional[str] = None, api_key: Optional[str] = None):
        # `or` chaining (not os.getenv's default arg) so a PRESENT-but-EMPTY
        # env var — which docker-compose injects for unset host values — falls
        # through to the real default instead of becoming "".
        default_url = f"http://{os.getenv('LLM_HOST') or 'localhost'}:11434/v1/embeddings"
        self.url = _normalize_embedding_url(url or os.getenv("EMBEDDING_URL")) or default_url
        self.model = model or os.getenv("EMBEDDING_MODEL") or _DEFAULT_MODEL
        self.api_key = api_key or os.getenv("EMBEDDING_API_KEY") or None
        self._dim: Optional[int] = None
        # Short connect timeout so a DOWN embedding endpoint (e.g. Ollama not
        # running on :11434) fast-fails to the local FastEmbed fallback instead
        # of stalling startup ~30s per probe. Read stays generous for a real
        # endpoint (embedding a short string returns in well under a second).
        self._client = httpx.Client(timeout=httpx.Timeout(connect=3.0, read=10.0, write=5.0, pool=3.0))
        self._batch_size = max(1, int(os.getenv("EMBEDDING_BATCH_SIZE", "8")))
        self._max_chars = max(200, int(os.getenv("EMBEDDING_MAX_CHARS", "900")))

    def get_sentence_embedding_dimension(self) -> int:
        """Probe the endpoint for embedding dimension if not yet known."""
        if self._dim is not None:
            return self._dim
        # Embed a single word to discover the dimension
        vec = self.encode(["hello"])
        self._dim = vec.shape[1]
        logger.info(f"Embedding dimension: {self._dim} (model={self.model})")
        return self._dim

    def encode(
        self, texts: List[str], normalize_embeddings: bool = True
    ) -> np.ndarray:
        """Encode texts via the API. Returns (N, dim) float32 array."""
        if not texts:
            return np.array([], dtype="float32")

        all_vecs = []
        for i in range(0, len(texts), self._batch_size):
            batch = texts[i : i + self._batch_size]
            all_vecs.extend(self._embed_batch(batch))

        vecs = np.array(all_vecs, dtype="float32")

        if normalize_embeddings and vecs.size > 0:
            norms = np.linalg.norm(vecs, axis=1, keepdims=True)
            norms = np.where(norms == 0, 1, norms)
            vecs = vecs / norms

        if self._dim is None and vecs.size > 0:
            self._dim = vecs.shape[1]

        return vecs

    def _embed_batch(self, batch: List[str]) -> List[List[float]]:
        try:
            return self._post_embeddings(batch)
        except httpx.HTTPStatusError as e:
            status = e.response.status_code if e.response is not None else None
            if status != 400:
                raise
            if len(batch) > 1:
                vecs = []
                for text in batch:
                    vecs.extend(self._embed_batch([text]))
                return vecs
            text = batch[0]
            trimmed = text[: self._max_chars]
            if trimmed != text:
                logger.warning(
                    "Embedding input exceeded endpoint context; retrying with %d chars",
                    len(trimmed),
                )
                return self._post_embeddings([trimmed])
            raise

    def _post_embeddings(self, batch: List[str]) -> List[List[float]]:
        resp = self._client.post(
            self.url,
            headers={"Authorization": f"Bearer {self.api_key}"} if self.api_key else {},
            json={"input": batch, "model": self.model},
        )
        resp.raise_for_status()
        data = resp.json()

        # OpenAI format: {"data": [{"embedding": [...], "index": 0}, ...]}
        embeddings = data.get("data", [])
        embeddings.sort(key=lambda e: e.get("index", 0))
        return [emb["embedding"] for emb in embeddings]


# Process-level backoff for FastEmbed initialisation. A corrupt/partial model
# download used to be retried by every RAG/memory/tool-index probe (the tool
# index retries every 30s), and each retry re-ran a ~40s HuggingFace download
# that failed the same way — flooding the log and hammering the network. After
# a failure we now wait 60s, then 120s, 240s … capped at 30 minutes.
_FASTEMBED_BASE_BACKOFF = float(os.getenv("FASTEMBED_RETRY_BASE_SECONDS") or "60")
_FASTEMBED_MAX_BACKOFF = float(os.getenv("FASTEMBED_RETRY_MAX_SECONDS") or "1800")
_fastembed_failures = 0
_fastembed_next_attempt = 0.0
_local_lock = threading.Lock()
_local_client = None
_local_key = None


class FastEmbedBackoff(RuntimeError):
    """Raised while FastEmbed is inside its post-failure backoff window.

    Callers log this at debug instead of error: it is the expected state after
    a transient download failure, not a new problem on every probe.
    """


def reset_fastembed_state() -> None:
    """Clear the FastEmbed failure backoff so the next call retries immediately.

    Called when the embedding endpoint changes or the admin downloads a model,
    so a transient network failure doesn't keep semantic features disabled for
    the rest of the process.
    """
    global _fastembed_failures, _fastembed_next_attempt, _local_client, _local_key
    with _local_lock:
        _fastembed_failures = 0
        _fastembed_next_attempt = 0.0
        _local_client = _local_key = None


def _looks_like_corrupt_model(exc: BaseException) -> bool:
    """True when the error means the cached ONNX file itself is unusable."""
    text = str(exc).lower()
    return any(
        marker in text
        for marker in (
            "invalid_protobuf",
            "protobuf parsing failed",
            "corrupted",
            "failed to load model",
            # fastembed's own "cache is unusable, and every source failed"
            # errors (offline, or a cache written by an older fastembed).
            "could not load model",
            "could not find model in cache_dir",
        )
    )


def _hf_source_for_model(model: str) -> str:
    """Resolve a fastembed model name to its HuggingFace cache source."""
    try:
        from fastembed import TextEmbedding

        for entry in TextEmbedding.list_supported_models():
            if entry.get("model") == model:
                return (entry.get("sources") or {}).get("hf", "")
    except Exception:
        pass
    return ""


def _clear_corrupt_onnx_cache(cache_dir: str, model: str) -> int:
    """Remove cached HF model dirs that contain ONNX files.

    A partial/interrupted download leaves a truncated ``model.onnx`` that ONNX
    Runtime rejects with INVALID_PROTOBUF. fastembed's resume logic can keep
    reusing that file, so the only reliable recovery is to drop the
    contaminated cache entry and let it download fresh. When the model's HF
    source is known we clear just that entry; otherwise we clear every cached
    ONNX model (the cache is disposable and re-downloadable).
    """
    removed = 0
    try:
        hf_source = _hf_source_for_model(model)
        if hf_source:
            target_name = "models--" + hf_source.replace("/", "--")
            targets = [os.path.join(cache_dir, target_name)]
            if not os.path.isdir(targets[0]):
                # Older fastembed versions wrote the same repo with different
                # casing (models--qdrant--… vs models--Qdrant--…). Match
                # case-insensitively so a Linux container still heals a cache
                # copied from a case-insensitive host.
                targets = [
                    d
                    for d in glob.glob(os.path.join(cache_dir, "models--*"))
                    if os.path.basename(d).lower() == target_name.lower()
                ]
        else:
            targets = glob.glob(os.path.join(cache_dir, "models--*"))
        for model_dir in targets:
            if not os.path.isdir(model_dir):
                continue
            if hf_source or glob.glob(os.path.join(model_dir, "**", "*.onnx"), recursive=True):
                shutil.rmtree(model_dir, ignore_errors=True)
                removed += 1
    except Exception as e:
        logger.debug("FastEmbed cache cleanup skipped: %s", e)
    return removed


def _windows_minilm_snapshot(cache_dir: str, model: str) -> Optional[str]:
    """Reuse complete Windows MiniLM caches on Linux without rewriting shared metadata."""
    if model != _DEFAULT_FASTEMBED_MODEL:
        return None
    source = _hf_source_for_model(model)
    if not source:
        return None
    name = "models--" + source.replace("/", "--")
    required = ("model.onnx", "config.json", "tokenizer.json", "tokenizer_config.json", "special_tokens_map.json")
    for repo in Path(cache_dir).glob("models--*"):
        if repo.name.casefold() != name.casefold():
            continue
        try:
            revision = (repo / "refs" / "main").read_text(encoding="utf-8").strip()
            if not re.fullmatch("[a-f0-9]{40}", revision):
                continue
            metadata = json.loads((repo / "files_metadata.json").read_text(encoding="utf-8"))
            snapshot = repo / "snapshots" / revision
            if all(
                (snapshot / filename).is_file()
                and (snapshot / filename).stat().st_size == metadata[f"snapshots\\{revision}\\{filename}"]["size"] > 0
                for filename in required
            ):
                return str(snapshot)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return None


class FastEmbedClient:
    """Local embedding client using fastembed (ONNX). No external service needed."""

    def __init__(self, model: Optional[str] = None):
        global _fastembed_failures, _fastembed_next_attempt

        try:
            from fastembed import TextEmbedding
        except ImportError as e:
            raise RuntimeError(
                "Local fastembed is not installed. Either install it "
                "(pip install fastembed) or point the app at a remote "
                "embeddings server."
            ) from e

        now = time.monotonic()
        if now < _fastembed_next_attempt:
            raise FastEmbedBackoff(
                "FastEmbed temporarily disabled after repeated initialisation "
                f"failures; next retry in {int(_fastembed_next_attempt - now)}s"
            )

        self.model = model or os.getenv("FASTEMBED_MODEL") or _DEFAULT_FASTEMBED_MODEL
        # Persistent cache under data/ so the model survives reboots and so
        # the download lands exactly where the admin panel's _is_downloaded()
        # check looks (both default to this same path).
        cache_dir = FASTEMBED_CACHE_DIR
        os.makedirs(cache_dir, exist_ok=True)
        # Windows self-heal: the HuggingFace-hub cache stores model files as
        # symlinks (snapshots/<rev>/model.onnx -> ../../blobs/<hash>). On a
        # network-share / UNC data dir Windows refuses to follow them
        # ([WinError 1463] "symbolic link cannot be followed because its type is
        # disabled"), and a cache copied between machines can carry dead symlinks
        # too. Either way fastembed tries to load a broken symlink and fails
        # *without* re-downloading, leaving semantic memory degraded. Detect a
        # broken-symlink model in the cache and drop the contaminated hub dir so
        # fastembed re-fetches (it falls back to its CDN tarball of real files,
        # which load fine). Best-effort; only ever removes a verifiably dead link.
        if os.name == "nt":
            try:
                for _onnx in glob.glob(os.path.join(cache_dir, "**", "*.onnx"), recursive=True):
                    if os.path.islink(_onnx) and not os.path.exists(_onnx):
                        _root = _onnx
                        while os.path.basename(_root) and not os.path.basename(_root).startswith("models--"):
                            _parent = os.path.dirname(_root)
                            if _parent == _root:
                                break
                            _root = _parent
                        if os.path.basename(_root).startswith("models--"):
                            logger.warning(
                                "Embedding cache has a broken symlink (%s); clearing %s "
                                "so fastembed re-downloads real files", _onnx, _root,
                            )
                            shutil.rmtree(_root, ignore_errors=True)
            except Exception as _e:
                logger.debug("embedding cache symlink-heal skipped: %s", _e)
        kwargs = {"model_name": self.model, "cache_dir": cache_dir}
        snapshot = _windows_minilm_snapshot(cache_dir, self.model) if os.name != "nt" else None
        if snapshot:
            kwargs["specific_model_path"] = snapshot
        try:
            self._embedding = TextEmbedding(**kwargs)
        except Exception as e:
            # A truncated model.onnx from an interrupted download makes ONNX
            # Runtime fail with INVALID_PROTOBUF on every subsequent load.
            # Drop the contaminated cache entry so the NEXT retry (after the
            # backoff below) downloads a clean copy instead of reusing it.
            if _looks_like_corrupt_model(e):
                removed = _clear_corrupt_onnx_cache(cache_dir, self.model)
                logger.warning(
                    "FastEmbed model cache was corrupt (%s); cleared %d cache "
                    "dir(s) — a clean download will be attempted on the next retry",
                    e,
                    removed,
                )
            _fastembed_failures += 1
            delay = min(
                _FASTEMBED_MAX_BACKOFF,
                _FASTEMBED_BASE_BACKOFF * (2 ** (_fastembed_failures - 1)),
            )
            _fastembed_next_attempt = time.monotonic() + delay
            raise
        else:
            _fastembed_failures = 0
            _fastembed_next_attempt = 0.0

        self._dim: Optional[int] = None
        self.url = "local://fastembed"
        logger.info(f"FastEmbed loaded model={self.model}")

    def get_sentence_embedding_dimension(self) -> int:
        if self._dim is not None:
            return self._dim
        vec = self.encode(["hello"])
        self._dim = vec.shape[1]
        logger.info(f"Embedding dimension: {self._dim} (model={self.model})")
        return self._dim

    def encode(
        self, texts: List[str], normalize_embeddings: bool = True
    ) -> np.ndarray:
        """Encode texts locally. Returns (N, dim) float32 array."""
        if not texts:
            return np.array([], dtype="float32")

        vecs = np.array(list(self._embedding.embed(texts)), dtype="float32")

        if normalize_embeddings and vecs.size > 0:
            norms = np.linalg.norm(vecs, axis=1, keepdims=True)
            norms = np.where(norms == 0, 1, norms)
            vecs = vecs / norms

        if self._dim is None and vecs.size > 0:
            self._dim = vecs.shape[1]

        return vecs


def _load_persisted_endpoint() -> dict:
    """Load the custom embedding endpoint saved from the admin panel."""
    try:
        endpoint_file = EMBEDDING_ENDPOINT_FILE
        if os.path.exists(endpoint_file):
            data = json.loads(Path(endpoint_file).read_text(encoding="utf-8"))
            if data.get("url"):
                return data
    except Exception:
        pass
    return {}


_http_embed_down = False  # process-level latch: skip re-probing a dead endpoint
_http_lock = threading.Lock()
_http_client = None


def reset_http_embed_state():
    """Clear the 'HTTP embedding endpoint is down' latch so the next
    get_embedding_client() re-probes. Call this when the embedding endpoint
    setting changes (e.g. the user starts Ollama and saves the endpoint) —
    otherwise a latch tripped at startup would keep us on FastEmbed for the
    whole process even after the endpoint comes back."""
    global _http_embed_down, _http_client
    with _http_lock:
        _http_embed_down = False
        _http_client = None


def get_local_embedding_client():
    """Share one validated ONNX session across search, memory, RAG and tools."""
    global _local_client, _local_key
    with _local_lock:
        key = (FASTEMBED_CACHE_DIR, os.getenv("FASTEMBED_MODEL") or _DEFAULT_FASTEMBED_MODEL)
        if _local_client is None or _local_key != key:
            client = FastEmbedClient()
            client.get_sentence_embedding_dimension()
            _local_client, _local_key = client, key
        return _local_client


def _in_docker():
    return os.path.exists("/.dockerenv")


def get_http_embedding_client():
    """Return a healthy custom client without initializing the local fallback."""
    global _http_embed_down, _http_client
    with _http_lock:
        if _http_embed_down or _http_client is not None:
            return _http_client
        persisted = _load_persisted_endpoint()
        url = (persisted.get("url") or os.getenv("EMBEDDING_URL") or "").strip()
        host = (os.getenv("LLM_HOST") or "localhost").strip().lower()
        # Container loopback is not the host's Ollama. Keep desktop discovery,
        # explicit endpoints (including loopback), and configured remote hosts.
        if not url and _in_docker() and host in {"", "localhost", "127.0.0.1", "::1", "[::1]"}:
            return None
        try:
            if persisted.get("url"):
                key = persisted.get("api_key")
                if key:
                    from src.secret_storage import decrypt
                    key = decrypt(key)
                client = EmbeddingClient(url=url, model=persisted.get("model"), api_key=key)
            else:
                client = EmbeddingClient()
            client.get_sentence_embedding_dimension()
            _http_client = client
            logger.info("Using HTTP embedding API model=%s", client.model)
            return client
        except Exception as e:
            _http_embed_down = True
            logger.warning("HTTP embedding API unavailable (%s); using local FastEmbed", e)
            return None


def get_embedding_client():
    """Factory: try HTTP API first, fall back to local fastembed."""
    client = get_http_embedding_client()
    if client is not None:
        return client

    try:
        return get_local_embedding_client()
    except ImportError:
        logger.error("fastembed not installed — run: pip install fastembed")
    except FastEmbedBackoff as e:
        logger.debug("FastEmbed still backing off: %s", e)
    except Exception as e:
        logger.error(f"FastEmbed init failed: {e}")

    return None
