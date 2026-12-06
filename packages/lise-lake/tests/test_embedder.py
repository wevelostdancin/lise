"""Query embeddings: local hashing, the OpenAI-compatible route, retriever wiring."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping

import pytest

from lise.ingest.errors import TransportError
from lise.models import ValidationError
from lise_lake.embedder import HashedQueryEmbedder, HttpQueryEmbedder
from lise_lake.retriever import LakeRetriever
from lise_lake.store import LakeStore


def _work(work_id: str, title: str, **extra: object) -> dict[str, object]:
    row: dict[str, object] = {
        "work_id": work_id,
        "title": title,
        "abstract": title,
        "year": 2020,
        "is_oa": True,
        "license": "cc-by",
    }
    row.update(extra)
    return row


def test_hashed_embedder_is_deterministic_and_normalised() -> None:
    embedder = HashedQueryEmbedder(dims=32)
    first = embedder.embed_query("Ketogenic diet and tumour volume")
    again = embedder.embed_query("Ketogenic diet and tumour volume")
    assert first == again
    assert len(first) == 32
    assert math.isclose(math.sqrt(sum(value * value for value in first)), 1.0)


def test_hashed_embedder_separates_different_text() -> None:
    embedder = HashedQueryEmbedder(dims=64)
    a = embedder.embed_query("ketogenic diet tumour")
    b = embedder.embed_query("metallurgy of bronze")
    assert a != b


def test_hashed_embedder_keeps_shared_tokens_close() -> None:
    embedder = HashedQueryEmbedder(dims=256)
    a = embedder.embed_query("ketogenic diet tumour volume")
    b = embedder.embed_query("ketogenic diet tumour growth")
    c = embedder.embed_query("bronze casting")
    assert sum(x * y for x, y in zip(a, b, strict=True)) > sum(
        x * y for x, y in zip(a, c, strict=True)
    )


def test_hashed_embedder_refuses_a_bad_size() -> None:
    with pytest.raises(ValueError, match="dims"):
        HashedQueryEmbedder(dims=0)


def test_retriever_computes_the_query_vector_from_the_embedder(lake: LakeStore) -> None:
    lake.upsert_works(
        [
            _work("W_aligned", "ketogenic diet tumour volume"),
            _work("W_opposite", "bronze casting in metallurgy"),
        ]
    )
    embedder = HashedQueryEmbedder(dims=64)
    vectors = {
        work_id: embedder.embed_query(str(row["title"]))
        for work_id, row in lake.get_many(["W_aligned", "W_opposite"]).items()
    }
    lake.upsert_vectors(list(vectors.items()))
    result = LakeRetriever(lake, embedder=embedder).search("ketogenic diet tumour", limit=10)
    assert "W_aligned" in {candidate.work_id for candidate in result.candidates}
    assert result.stats["dense"] >= 1


def test_retriever_without_an_embedder_skips_the_dense_ranker(lake: LakeStore) -> None:
    lake.upsert_works([_work("W1", "ketogenic diet tumour")])
    lake.upsert_vectors([("W1", [1.0, 1.0, 1.0, 1.0])])
    result = LakeRetriever(lake).search("ketogenic diet tumour", limit=10)
    assert result.stats["dense"] == 0


def _transport(status: int, payload: object):
    calls: list[tuple[str, Mapping[str, str], bytes, float]] = []

    def post(url, headers, body, timeout):
        calls.append((url, headers, body, timeout))
        return status, {}, json.dumps(payload).encode("utf-8")

    return post, calls


def test_http_embedder_posts_the_openai_shape_and_parses_the_vector() -> None:
    transport, calls = _transport(200, {"data": [{"embedding": [0.1, 0.2, 0.3]}]})
    embedder = HttpQueryEmbedder(
        "https://example.test/v1",
        "test-embed",
        api_key="secret",
        dims=3,
        transport=transport,
    )
    vector = embedder.embed_query("ketogenic diet")
    assert vector == (0.1, 0.2, 0.3)
    url, headers, body, _timeout = calls[0]
    assert url == "https://example.test/v1/embeddings"
    assert headers["Authorization"] == "Bearer secret"
    sent = json.loads(body)
    assert sent == {"model": "test-embed", "input": "ketogenic diet"}


def test_http_embedder_refuses_a_vector_of_the_wrong_size() -> None:
    transport, _calls = _transport(200, {"data": [{"embedding": [0.1, 0.2]}]})
    embedder = HttpQueryEmbedder("https://example.test/v1", "m", dims=3, transport=transport)
    with pytest.raises(ValidationError, match="dimensions"):
        embedder.embed_query("ketogenic diet")


def test_http_embedder_refuses_a_malformed_response() -> None:
    transport, _calls = _transport(200, {"data": []})
    embedder = HttpQueryEmbedder("https://example.test/v1", "m", dims=3, transport=transport)
    with pytest.raises(ValidationError, match="data"):
        embedder.embed_query("ketogenic diet")


def test_http_embedder_reports_a_transport_failure() -> None:
    transport, _calls = _transport(503, {"error": "overloaded"})
    embedder = HttpQueryEmbedder("https://example.test/v1", "m", dims=3, transport=transport)
    with pytest.raises(TransportError, match="503"):
        embedder.embed_query("ketogenic diet")
