"""Regression: a corrupt FastEmbed ONNX cache must self-heal, not loop.

An interrupted HuggingFace download leaves a truncated ``model.onnx`` that ONNX
Runtime rejects with INVALID_PROTOBUF. fastembed's resume logic kept reusing
it, and every RAG/memory/tool-index probe re-ran a ~40s download that failed
the same way. The client now drops the contaminated cache entry and backs off
between retries instead of hammering the network.
"""

import sys
import types

import pytest

import src.embeddings as embeddings


def test_corrupt_model_classification():
    assert embeddings._looks_like_corrupt_model(
        RuntimeError("INVALID_PROTOBUF: Protobuf parsing failed")
    )
    assert embeddings._looks_like_corrupt_model(
        ValueError("Could not load model sentence-transformers/all-MiniLM-L6-v2 from any source.")
    )
    assert not embeddings._looks_like_corrupt_model(RuntimeError("connection refused"))


def test_clear_corrupt_onnx_cache_removes_only_onnx_model_dirs(tmp_path, monkeypatch):
    onnx_dir = tmp_path / "models--Qdrant--all-MiniLM-L6-v2-onnx"
    (onnx_dir / "snapshots" / "rev").mkdir(parents=True)
    (onnx_dir / "snapshots" / "rev" / "model.onnx").write_bytes(b"corrupt")

    other_dir = tmp_path / "models--other--no-onnx"
    other_dir.mkdir()
    (other_dir / "config.json").write_text("{}")

    monkeypatch.setattr(embeddings, "_hf_source_for_model", lambda model: "")

    removed = embeddings._clear_corrupt_onnx_cache(
        str(tmp_path), "sentence-transformers/all-MiniLM-L6-v2"
    )

    assert removed == 1
    assert not onnx_dir.exists()
    assert other_dir.exists()


def test_clear_corrupt_onnx_cache_matches_case_insensitively(tmp_path, monkeypatch):
    onnx_dir = tmp_path / "models--qdrant--all-MiniLM-L6-v2-onnx"
    (onnx_dir / "snapshots" / "rev").mkdir(parents=True)
    (onnx_dir / "snapshots" / "rev" / "model.onnx").write_bytes(b"corrupt")

    monkeypatch.setattr(
        embeddings,
        "_hf_source_for_model",
        lambda model: "Qdrant/all-MiniLM-L6-v2-onnx",
    )

    removed = embeddings._clear_corrupt_onnx_cache(
        str(tmp_path), "sentence-transformers/all-MiniLM-L6-v2"
    )

    assert removed == 1
    assert not onnx_dir.exists()


def test_fastembed_failure_backoff_skips_immediate_retry(tmp_path, monkeypatch):
    calls = {"n": 0}

    class FakeTextEmbedding:
        def __init__(self, **kwargs):
            calls["n"] += 1
            raise RuntimeError("INVALID_PROTOBUF: Protobuf parsing failed")

    fake = types.ModuleType("fastembed")
    fake.TextEmbedding = FakeTextEmbedding
    monkeypatch.setitem(sys.modules, "fastembed", fake)
    monkeypatch.setattr(embeddings, "FASTEMBED_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(embeddings, "_hf_source_for_model", lambda model: "")
    embeddings.reset_fastembed_state()

    try:
        with pytest.raises(RuntimeError):
            embeddings.FastEmbedClient()
        assert calls["n"] == 1

        # The immediate retry must be short-circuited by the backoff latch.
        with pytest.raises(RuntimeError, match="temporarily disabled"):
            embeddings.FastEmbedClient()
        assert calls["n"] == 1
    finally:
        embeddings.reset_fastembed_state()
