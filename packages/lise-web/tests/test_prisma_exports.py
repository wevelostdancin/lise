"""PRISMA log, BibTeX/pack downloads and unknown-topic refusals."""

from __future__ import annotations

import gzip
import io
import json
import tarfile

from fastapi.testclient import TestClient
from web_helpers import complete_run

from lise_swarm.prisma_log import SelectionEntry, record_selection
from lise_web.services import WebServices


def test_prisma_rows_and_summary(demo_client: TestClient, demo_services: WebServices) -> None:
    run_id, _ = complete_run(demo_client, demo_services)
    body = demo_client.get(f"/api/runs/{run_id}/prisma").json()
    assert set(body) == {"summary", "rows"}
    assert body["summary"]["pool"] == 8
    assert body["summary"]["excluded_retracted"] == 1
    assert body["summary"]["excluded_year"] == 1
    assert body["rows"]
    for row in body["rows"]:
        assert {"paper_id", "title", "year", "stage", "reason", "score"} <= set(row)
    assert any(row["stage"] == "excluded_retracted" for row in body["rows"])
    assert any(row["stage"] == "excluded_year" for row in body["rows"])


def test_prisma_view_shows_only_the_latest_version(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    run_id, _ = complete_run(demo_client, demo_services)
    record = demo_client.app.state.registry.peek(run_id)
    assert record is not None and record.swarm_run_id
    before = demo_client.get(f"/api/runs/{run_id}/prisma").json()["rows"]
    original = next(row for row in before if row["stage"] == "pool")
    record_selection(
        demo_services.store,
        record.swarm_run_id,
        [SelectionEntry(original["paper_id"], "pool", score=42.0, reason="latest reason")],
    )
    after = demo_client.get(f"/api/runs/{run_id}/prisma").json()["rows"]
    latest = [
        row for row in after if row["stage"] == "pool" and row["paper_id"] == original["paper_id"]
    ]
    assert len(latest) == 1
    assert latest[0]["reason"] == "latest reason"
    assert latest[0]["score"] == 42.0


def test_bibtex_contains_demo_papers(demo_client: TestClient, demo_services: WebServices) -> None:
    response = demo_client.get(f"/api/topics/{demo_services.demo_topic_id}/bibtex")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    text = response.text
    assert "@article" in text or "@misc" in text
    assert "Nutlin-3a" in text


def test_bibtex_unknown_topic_is_404(demo_client: TestClient) -> None:
    response = demo_client.get("/api/topics/nope/bibtex")
    assert response.status_code == 404


def test_pack_is_a_valid_gzip_archive(demo_client: TestClient, demo_services: WebServices) -> None:
    topic_id = demo_services.demo_topic_id
    response = demo_client.get(f"/api/topics/{topic_id}/pack")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/gzip"
    assert f"{topic_id}.lise-pack.tar.gz" in response.headers["content-disposition"]
    # The body is already a gzip stream; reading it must not raise.
    with gzip.GzipFile(fileobj=io.BytesIO(response.content)) as stream:
        payload = stream.read()
    assert payload
    with tarfile.open(fileobj=io.BytesIO(response.content), mode="r:gz") as tar:
        names = tar.getnames()
        assert "manifest.json" in names
        assert "entities.jsonl" in names
        assert "topics.jsonl" in names
        member = tar.extractfile("manifest.json")
        assert member is not None
        manifest = json.loads(member.read())
    assert manifest["format_version"]


def test_pack_unknown_topic_is_404(demo_client: TestClient) -> None:
    assert demo_client.get("/api/topics/nope/pack").status_code == 404


def test_run_summary_funnel_matches_prisma(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    run_id, summary = complete_run(demo_client, demo_services)
    body = demo_client.get(f"/api/runs/{run_id}/prisma").json()
    prisma = body["summary"]
    funnel = summary["prisma"]
    assert funnel["stages"] == {key: prisma[key] for key in funnel["stages"]}
    for key in ("identified", "screened", "eligible", "included"):
        assert prisma[key] == funnel[key]
    assert prisma["excluded"] == max(0, prisma["identified"] - prisma["included"])
    assert {row["decision"] for row in body["rows"]} <= {"included", "excluded", "screened"}
