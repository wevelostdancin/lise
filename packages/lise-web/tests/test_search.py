"""Corpus search: FTS5 ranking, strict input validation and injection safety."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient
from web_helpers import complete_run

from lise_web.services import WebServices

_RESULT_KEYS = {"id", "kind", "title", "snippet", "score"}


def _search(client: TestClient, **params: Any) -> dict[str, Any]:
    response = client.get("/api/search", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def test_search_finds_a_demo_paper_word(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    body = _search(demo_client, q="viability", kind="papers", limit=20)
    assert set(body) == {"query", "kind", "results", "count"}
    assert body["query"] == "viability"
    assert body["kind"] == "papers"
    assert body["results"]
    assert body["count"] == len(body["results"]) <= 20
    assert any(item["id"] in demo_services.demo_paper_ids for item in body["results"])
    for item in body["results"]:
        assert set(item) == _RESULT_KEYS
        assert item["kind"] == "papers"
        assert isinstance(item["score"], (int, float))


def test_search_finds_claims_from_a_run(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    run_id, _ = complete_run(demo_client, demo_services)
    del run_id
    body = _search(demo_client, q="viability", kind="claims", limit=20)
    assert body["kind"] == "claims"
    assert body["results"]
    assert body["count"] == len(body["results"]) <= 20
    corpus = demo_services.store.corpus()
    for item in body["results"]:
        assert item["kind"] == "claims"
        assert corpus.get(item["id"]) is not None


def test_search_defaults_to_claims(demo_client: TestClient) -> None:
    body = _search(demo_client, q="viability")
    assert body["kind"] == "claims"
    assert body["query"] == "viability"


def test_search_blank_query_is_422(demo_client: TestClient) -> None:
    assert demo_client.get("/api/search").status_code == 422
    assert demo_client.get("/api/search?q=").status_code == 422
    assert demo_client.get("/api/search", params={"q": "   "}).status_code == 422


def test_search_rejects_bad_kind_and_non_integer_limit(demo_client: TestClient) -> None:
    bad_kind = demo_client.get("/api/search", params={"q": "viability", "kind": "wrong"})
    assert bad_kind.status_code == 422
    bad_limit = demo_client.get("/api/search", params={"q": "viability", "limit": "abc"})
    assert bad_limit.status_code == 422


def test_search_limit_is_respected_and_clamped(demo_client: TestClient) -> None:
    body = _search(demo_client, q="viability", kind="papers", limit=1)
    assert body["count"] == len(body["results"]) == 1
    default = _search(demo_client, q="viability", kind="papers")
    assert len(default["results"]) >= 1
    # The wire contract clamps rather than rejecting an out-of-range limit.
    assert _search(demo_client, q="viability", kind="papers", limit=100) == _search(
        demo_client, q="viability", kind="papers", limit=50
    )
    assert _search(demo_client, q="viability", kind="papers", limit=0) == _search(
        demo_client, q="viability", kind="papers", limit=1
    )
    assert _search(demo_client, q="viability", kind="papers", limit=-1) == _search(
        demo_client, q="viability", kind="papers", limit=1
    )


def test_search_quotes_and_injection_are_safe(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    papers_before = demo_services.store.corpus().count(kind="paper")
    operators = ('" OR 1=1 --', "viability' OR '1'='1", "*", "OR", "1=1")
    for query in (*operators, "'; DROP TABLE corpus_entities; --", '"', "["):
        body = _search(demo_client, q=query, kind="papers", limit=7)
        assert body["query"] == query
        assert body["count"] == len(body["results"]) <= 7
        if query in operators:
            assert not body["results"], query
    assert demo_services.store.corpus().count(kind="paper") == papers_before


def test_search_malformed_match_is_an_empty_result(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    """A broken FTS5 index degrades to zero hits, never a 500."""
    with demo_services.store.write_transaction() as conn:
        conn.execute("DROP TABLE corpus_papers_fts")
    body = _search(demo_client, q="viability", kind="papers")
    assert body["results"] == []
    assert body["count"] == 0


def test_search_phrase_quotes_still_find_text(demo_client: TestClient) -> None:
    body = _search(demo_client, q='"Nutlin-3a"', kind="papers")
    assert body["results"]


def test_search_unknown_words_return_empty(demo_client: TestClient) -> None:
    body = _search(demo_client, q="qzxv plmokn", kind="papers")
    assert body["results"] == []
    assert body["count"] == 0


def test_search_results_are_deterministic(demo_client: TestClient) -> None:
    params = {"q": "nutlin", "kind": "papers", "limit": 5}
    assert _search(demo_client, **params) == _search(demo_client, **params)
