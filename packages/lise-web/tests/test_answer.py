"""Deterministic answer read model: citations, counters and markdown export."""

from __future__ import annotations

import re
from dataclasses import replace
from typing import Any

from fastapi.testclient import TestClient
from web_helpers import complete_run

from lise_web.app import _services, create_app
from lise_web.services import FakeBioProvider, WebServices

_ANSWER_KEYS = {"format", "markdown", "citations", "counts", "coverage", "generated_at"}
_COUNT_KEYS = {"confirmed", "conflicts", "nulls", "risks"}
_CITATION_KEYS = {"claim_id", "paper_id", "locator", "quote_offsets", "quote"}
_TIERS = ("full_text", "table", "supplement", "abstract")
_SECTIONS = (
    "## Question",
    "## Verdict",
    "## Counters",
    "## Conflicts by axis",
    "## Nulls",
    "## Transfer and off-target risks",
    "## What to read",
    "## Limitations",
)
_MARKER = re.compile(r"\[[0-9a-f]{32}\]")
_NUMBER = re.compile(r"\d+")


def _answer(client: TestClient, run_id: str) -> dict[str, Any]:
    response = client.get(f"/api/runs/{run_id}/answer")
    assert response.status_code == 200, response.text
    return response.json()


def test_answer_shape_and_corpus_citations(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    run_id, _ = complete_run(demo_client, demo_services)
    body = _answer(demo_client, run_id)

    assert set(body) == _ANSWER_KEYS
    assert body["format"] == "markdown"
    assert isinstance(body["markdown"], str) and body["markdown"]
    assert set(body["counts"]) == _COUNT_KEYS
    assert all(isinstance(value, int) and value >= 0 for value in body["counts"].values())
    assert isinstance(body["coverage"], dict) and body["coverage"]
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", body["generated_at"])

    citations = body["citations"]
    assert citations, "a demo answer must quote at least one claim"
    record = demo_client.app.state.registry.peek(run_id)
    assert record is not None
    corpus = demo_services.store.corpus()
    for citation in citations:
        assert set(citation) == _CITATION_KEYS
        claim = corpus.get(citation["claim_id"])
        assert claim is not None and claim.kind == "claim"
        assert claim.payload["paper_id"] == citation["paper_id"]
        assert citation["paper_id"] in record.paper_ids
        start, end = citation["quote_offsets"]
        assert 0 <= start < end
        excerpt = demo_client.get(
            f"/api/papers/{citation['paper_id']}/excerpt",
            params={"start": start, "end": end, "pad": 0},
        )
        assert excerpt.status_code == 200, excerpt.text
        assert excerpt.json()["quote"] == citation["quote"]


def test_answer_counts_and_coverage_match_the_read_models(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    run_id, summary = complete_run(demo_client, demo_services)
    body = _answer(demo_client, run_id)
    matrix = demo_client.get(f"/api/runs/{run_id}/matrix").json()
    bio = demo_client.get(f"/api/runs/{run_id}/bio").json()

    assert body["counts"]["conflicts"] == matrix["summary"]["pairs"]
    expected_risks = len(bio["flags"]) if bio["enabled"] else 0
    assert body["counts"]["risks"] == expected_risks
    assert body["coverage"]["included"] == summary["prisma"]["included"]
    assert body["counts"]["conflicts"] == (
        body["coverage"]["contradictions"] + body["coverage"]["conditional_divergences"]
    )


def test_answer_coverage_counts_unique_claims_by_tier(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    run_id, _ = complete_run(demo_client, demo_services)
    body = _answer(demo_client, run_id)
    matrix = demo_client.get(f"/api/runs/{run_id}/matrix").json()
    by_tier: dict[str, set[str]] = {}
    for pair in matrix["pairs"]:
        for side in ("a", "b"):
            ref = pair[side]
            by_tier.setdefault(ref["evidence_tier"], set()).add(ref["claim_id"])

    coverage = body["coverage"]
    for tier in _TIERS:
        assert coverage[f"{tier}_claims"] == len(by_tier.get(tier, set())), tier
    assert sum(coverage[f"{tier}_claims"] for tier in _TIERS) == coverage["compared_claims"]
    assert coverage["contradictions"] == matrix["summary"]["contradiction"]
    assert coverage["conditional_divergences"] == matrix["summary"]["conditional_divergence"]


def test_answer_markdown_is_deterministic(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    run_id, _ = complete_run(demo_client, demo_services)
    first = _answer(demo_client, run_id)
    second = _answer(demo_client, run_id)
    for key in ("format", "markdown", "citations", "counts", "coverage"):
        assert first[key] == second[key], key
    assert first["citations"] == sorted(first["citations"], key=lambda item: item["claim_id"])


def test_answer_markdown_has_all_sections_and_backed_lines(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    run_id, _ = complete_run(demo_client, demo_services)
    body = _answer(demo_client, run_id)
    markdown = body["markdown"]
    for section in _SECTIONS:
        assert section in markdown, section

    real_numbers = {
        int(value)
        for group in (body["counts"], body["coverage"])
        for value in group.values()
        if isinstance(value, int) and not isinstance(value, bool)
    }
    bullets = [line for line in markdown.splitlines() if line.startswith("- ")]
    assert len(bullets) >= len(_SECTIONS)
    for line in bullets:
        has_marker = _MARKER.search(line) is not None
        has_counter = any(int(token) in real_numbers for token in _NUMBER.findall(line))
        assert has_marker or has_counter, line


def test_answer_conflicts_quote_both_sides(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    run_id, _ = complete_run(demo_client, demo_services)
    body = _answer(demo_client, run_id)
    matrix = demo_client.get(f"/api/runs/{run_id}/matrix").json()
    section = body["markdown"].split("## Conflicts by axis", 1)[1].split("## Nulls", 1)[0]
    for pair in matrix["pairs"]:
        for side in ("a", "b"):
            assert pair[side]["quote"] in section
            assert pair[side]["claim_id"] in section


def test_answer_of_a_single_paper_run_has_no_invented_claims(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    run_id, _ = complete_run(
        demo_client, demo_services, paper_ids=[demo_services.demo_paper_ids[0]]
    )
    response = demo_client.get(f"/api/runs/{run_id}/answer")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["citations"] == []
    assert body["counts"]["conflicts"] == 0
    assert all(body["coverage"][f"{tier}_claims"] == 0 for tier in _TIERS)
    assert all(section in body["markdown"] for section in _SECTIONS)
    assert not any(value is None for value in body.values())
    assert "0 conflicts across 0 axis labels." in body["markdown"]
    assert "0 cited claims." in body["markdown"]


def test_answer_md_download(demo_client: TestClient, demo_services: WebServices) -> None:
    run_id, _ = complete_run(demo_client, demo_services)
    markdown = _answer(demo_client, run_id)["markdown"]
    response = demo_client.get(f"/api/runs/{run_id}/answer.md")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/markdown")
    assert f"lise-answer-{run_id}.md" in response.headers["content-disposition"]
    assert response.text == markdown


def test_answer_refuses_an_unverified_run(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    run_id, _ = complete_run(demo_client, demo_services)
    record = demo_client.app.state.registry.peek(run_id)
    assert record is not None
    record.error = "manifest_mismatch"
    record.error_message = "the stored manifest no longer matches its digest"
    for path in ("answer", "answer.md"):
        response = demo_client.get(f"/api/runs/{run_id}/{path}")
        assert response.status_code == 409, response.text
        assert "manifest" in response.json()["detail"]


def test_answer_unknown_run_is_404(demo_client: TestClient) -> None:
    assert demo_client.get("/api/runs/web-missing/answer").status_code == 404
    assert demo_client.get("/api/runs/web-missing/answer.md").status_code == 404


def test_answer_needs_no_model_call(demo_client: TestClient, demo_services: WebServices) -> None:
    run_id, _ = complete_run(demo_client, demo_services)

    def forbidden_factory() -> Any:
        raise AssertionError("the answer must not call a model")

    demo_services.swarm_factory = forbidden_factory
    assert demo_client.get(f"/api/runs/{run_id}/answer").status_code == 200


def test_answer_uses_injected_services(demo_services: WebServices) -> None:
    """The answer endpoints honour dependency_overrides, not a closure."""
    with TestClient(create_app(demo_services)) as client:
        run_id, _ = complete_run(client, demo_services)
        overridden = replace(demo_services, bio=FakeBioProvider(enabled=False))
        client.app.dependency_overrides[_services] = lambda: overridden
        body = _answer(client, run_id)
    assert body["counts"]["risks"] == 0


def test_answer_without_bio_reports_zero_risks(demo_services: WebServices) -> None:
    services = replace(demo_services, bio=FakeBioProvider(enabled=False))
    with TestClient(create_app(services)) as client:
        run_id, _ = complete_run(client, services)
        body = _answer(client, run_id)
    assert body["counts"]["risks"] == 0
    assert "0 bio risk flags" in body["markdown"]


def test_answer_without_falsification_says_so(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    run_id, _ = complete_run(demo_client, demo_services, question="qzxv plmokn")
    assert demo_client.get(f"/api/runs/{run_id}/falsification").json()["available"] is False
    body = _answer(demo_client, run_id)
    assert "falsification unavailable" in body["markdown"]
