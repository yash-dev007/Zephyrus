import json
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock

import pytest

from src import embedding_lanes as lanes, embeddings as emb


@pytest.fixture(autouse=True)
def isolated_clients(monkeypatch):
    lanes.reset_embedding_lane_state()
    monkeypatch.setattr(emb, "_in_docker", lambda: True)
    monkeypatch.setattr(emb, "_load_persisted_endpoint", lambda: {})
    monkeypatch.setenv("LLM_HOST", "localhost")
    monkeypatch.setenv("EMBEDDING_URL", "")
    yield
    lanes.reset_embedding_lane_state()


def test_docker_reuses_one_local_session_across_search_and_lanes(monkeypatch):
    local = MagicMock()
    http = MagicMock()
    monkeypatch.setattr(emb, "EmbeddingClient", http)
    monkeypatch.setattr(emb, "FastEmbedClient", local)
    with ThreadPoolExecutor(max_workers=4) as pool:
        clients = list(pool.map(lambda factory: factory(), [
            emb.get_embedding_client, lanes._build_fastembed_client,
        ] * 8))
    assert all(client is clients[0] for client in clients)
    http.assert_not_called()
    local.assert_called_once_with()
    clients[0].get_sentence_embedding_dimension.assert_called_once_with()
    lanes.reset_embedding_lane_state()
    emb.get_embedding_client()
    assert local.call_count == 2


@pytest.mark.parametrize("setting", ["persisted", "explicit", "remote"])
def test_configured_http_still_probed_once(monkeypatch, setting):
    url = "http://localhost:11434/v1/embeddings"
    if setting == "persisted":
        monkeypatch.setattr(emb, "_load_persisted_endpoint", lambda: {"url": url, "model": "chosen"})
    elif setting == "explicit":
        monkeypatch.setenv("EMBEDDING_URL", url)
    else:
        monkeypatch.setenv("LLM_HOST", "ollama")
    http = MagicMock()
    monkeypatch.setattr(emb, "EmbeddingClient", http)
    assert lanes._build_custom_client() is emb.get_embedding_client()
    http.assert_called_once()
    http.return_value.get_sentence_embedding_dimension.assert_called_once_with()
    if setting == "persisted":
        http.assert_called_once_with(url=url, model="chosen", api_key=None)


def test_windows_snapshot_requires_complete_matching_files(monkeypatch, tmp_path):
    monkeypatch.setattr(emb, "_hf_source_for_model", lambda model: "Qdrant/MiniLM")
    repo = tmp_path / "models--qdrant--MiniLM"
    rev = "d" * 40
    snapshot = repo / "snapshots" / rev
    snapshot.mkdir(parents=True)
    (repo / "refs").mkdir()
    (repo / "refs" / "main").write_text(rev)
    metadata = {}
    for name in ("model.onnx", "config.json", "tokenizer.json", "tokenizer_config.json", "special_tokens_map.json"):
        (snapshot / name).write_bytes(b"test")
        metadata[f"snapshots\\{rev}\\{name}"] = {"size": 4}
    manifest = repo / "files_metadata.json"
    manifest.write_text(json.dumps(metadata))
    assert emb._windows_minilm_snapshot(tmp_path, emb._DEFAULT_FASTEMBED_MODEL) == str(snapshot)
    (snapshot / "model.onnx").write_bytes(b"x")
    assert emb._windows_minilm_snapshot(tmp_path, emb._DEFAULT_FASTEMBED_MODEL) is None
    assert json.loads(manifest.read_text()) == metadata
