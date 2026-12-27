"""Tests for semantic_rerank in services.search.ranking."""

import logging

from services.search.ranking import semantic_rerank


def _fake_embed(mapping, default=(0.0, 1.0)):
    """embed_fn backed by a text->vector dict; records every call's texts."""

    def embed(texts):
        embed.calls.append(list(texts))
        return [list(mapping.get(t, default)) for t in texts]

    embed.calls = []
    return embed


def _rows():
    return [
        {"title": "unrelated cats", "snippet": "furry animals", "url": "https://a.example"},
        {"title": "python guide", "snippet": "how to code", "url": "https://b.example"},
        {"title": "python tutorial", "snippet": "learn python", "url": "https://c.example"},
    ]


def test_orders_by_cosine_descending():
    rows = _rows()
    embed = _fake_embed({
        "python": [1.0, 0.0],
        "unrelated cats furry animals": [0.0, 1.0],   # cos 0
        "python guide how to code": [0.6, 0.8],       # cos 0.6
        "python tutorial learn python": [1.0, 0.0],   # cos 1
    })
    out = semantic_rerank("python", rows, embed)
    assert [r["url"] for r in out] == [
        "https://c.example", "https://b.example", "https://a.example",
    ]
    # query embedded first, then one text per result, formatted f"{title} {snippet}"
    assert embed.calls == [[
        "python",
        "unrelated cats furry animals",
        "python guide how to code",
        "python tutorial learn python",
    ]]


def test_ties_keep_original_order():
    rows = _rows()
    embed = _fake_embed({
        "python": [1.0, 0.0],
        "unrelated cats furry animals": [1.0, 1.0],
        "python guide how to code": [1.0, 1.0],
        "python tutorial learn python": [0.0, 1.0],
    })
    out = semantic_rerank("python", rows, embed)
    assert out == [rows[0], rows[1], rows[2]]


def test_embed_fn_raising_returns_original_order(caplog):
    rows = _rows()

    def boom(texts):
        raise RuntimeError("embedding service down")

    with caplog.at_level(logging.WARNING):
        out = semantic_rerank("python", rows, boom)
    assert out == rows
    assert "semantic_rerank failed" in caplog.text


def test_length_mismatch_returns_original_order():
    rows = _rows()
    out = semantic_rerank("python", rows, lambda texts: [[1.0, 0.0]])
    assert out == rows


def test_dim_mismatch_returns_original_order():
    rows = _rows()

    def embed(texts):
        return [[1.0, 0.0]] + [[1.0, 0.0, 0.0]] * len(rows)

    assert semantic_rerank("python", rows, embed) == rows


def test_zero_norm_returns_original_order():
    rows = _rows()
    embed = _fake_embed({"python": [1.0, 0.0]}, default=[0.0, 0.0])
    assert semantic_rerank("python", rows, embed) == rows
    # zero-norm query vector is also a failure
    embed2 = _fake_embed({"python": [0.0, 0.0]}, default=[1.0, 0.0])
    assert semantic_rerank("python", rows, embed2) == rows


def test_empty_results_returned_as_is():
    def boom(texts):  # must not be called for empty input
        raise AssertionError("embed_fn called on empty results")

    assert semantic_rerank("python", [], boom) == []


def test_rows_missing_keys_and_non_dict_rows_tolerated():
    rows = [
        {"url": "https://bare.example"},                       # no title/snippet
        "not-a-dict row",
        {"title": "python", "url": "https://p.example"},        # no snippet
    ]
    embed = _fake_embed({
        "python": [1.0, 0.0],
        " ": [0.0, 1.0],          # bare row: f"{''} {''}"
        "": [1.0, 0.0],           # non-dict row: text ""
        "python ": [0.8, 0.6],    # snippet missing -> trailing space kept
    })
    out = semantic_rerank("python", rows, embed)
    assert out[0] == "not-a-dict row"          # cos 1.0, row untouched
    assert out[1]["url"] == "https://p.example"
    assert out[2]["url"] == "https://bare.example"


def test_long_texts_truncated_to_1000_chars():
    long_title = "python " + "x" * 5000
    rows = [{"title": long_title, "snippet": "y" * 5000, "url": "https://long.example"}]
    embed = _fake_embed({}, default=[1.0, 0.0])
    out = semantic_rerank("q" * 5000, rows, embed)
    assert out == rows
    (texts,) = embed.calls
    assert all(len(t) <= 1000 for t in texts)
    assert texts[0] == "q" * 1000
    assert texts[1].startswith("python ")


def test_accepts_tuple_and_array_like_vectors():
    rows = _rows()

    def embed(texts):
        vecs = [(1.0, 0.0), (0.0, 1.0), (1.0, 0.0), (0.9, 0.1)]
        return vecs[: len(texts)]

    out = semantic_rerank("python", rows, embed)
    # doc vecs: (0,1) cos 0, (1,0) cos 1, (0.9,0.1) cos ~0.99
    assert out[0] is rows[1]
    assert out[1] is rows[2]
    assert out[-1] is rows[0]
