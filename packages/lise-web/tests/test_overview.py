"""GET /api/overview: read-only orientation counts over claim_index."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient
from web_helpers import complete_run

from lise_web.services import WebServices

_GROUPS_KEYS = {"domain", "outcome_class", "study_type", "claims"}


def test_overview_reports_totals_and_groups(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    complete_run(demo_client, demo_services)

    response = demo_client.get("/api/overview")

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"papers", "claims", "topics", "groups"}
    corpus = demo_services.store.corpus()
    assert body["papers"] == corpus.count(kind="paper")
    assert body["claims"] == corpus.count(kind="claim")
    with demo_services.store.locked() as conn:
        topics = conn.execute("SELECT COUNT(*) AS n FROM corpus_topics").fetchone()["n"]
    assert body["topics"] == topics
    assert body["claims"] > 0
    for group in body["groups"]:
        assert set(group) == _GROUPS_KEYS
        assert isinstance(group["domain"], str)
        assert group["outcome_class"] is None or isinstance(group["outcome_class"], str)
        assert group["study_type"] is None or isinstance(group["study_type"], str)
    assert sum(group["claims"] for group in body["groups"]) == body["claims"]


def test_overview_is_read_only(demo_client: TestClient, demo_services: WebServices) -> None:
    complete_run(demo_client, demo_services)
    store = demo_services.store
    corpus = store.corpus()
    papers, claims = corpus.count(kind="paper"), corpus.count(kind="claim")
    audits: list[dict[str, Any]] = store.audit_page(limit=1000)

    before = demo_client.get("/api/overview").json()
    again = demo_client.get("/api/overview").json()

    assert again == before
    assert corpus.count(kind="paper") == papers
    assert corpus.count(kind="claim") == claims
    assert store.audit_page(limit=1000) == audits
