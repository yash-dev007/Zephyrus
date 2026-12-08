"""Regression: empty EMBEDDING_URL must not disable the HTTP embedding lane.

docker-compose injects ``EMBEDDING_URL=${EMBEDDING_URL:-}``, which sets the
variable to "" when the host hasn't configured it. httpx then raised "Request
URL is missing an 'http://' or 'https://' protocol." and the lane was marked
down for the whole process.
"""

import src.embeddings as embeddings


def test_empty_embedding_url_falls_back_to_default(monkeypatch):
    monkeypatch.setenv("EMBEDDING_URL", "")
    monkeypatch.setenv("LLM_HOST", "localhost")

    client = embeddings.EmbeddingClient()

    assert client.url == "http://localhost:11434/v1/embeddings"


def test_bare_host_gets_http_scheme(monkeypatch):
    monkeypatch.setenv("EMBEDDING_URL", "ollama:11434/v1/embeddings")

    client = embeddings.EmbeddingClient()

    assert client.url == "http://ollama:11434/v1/embeddings"


def test_explicit_url_is_preserved(monkeypatch):
    monkeypatch.setenv("EMBEDDING_URL", "https://embeddings.example.com/v1/embeddings")

    client = embeddings.EmbeddingClient()

    assert client.url == "https://embeddings.example.com/v1/embeddings"


def test_empty_model_falls_back_to_default(monkeypatch):
    monkeypatch.setenv("EMBEDDING_MODEL", "")

    client = embeddings.EmbeddingClient()

    assert client.model == embeddings._DEFAULT_MODEL
