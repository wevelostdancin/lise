"""The offline demo stand produces a complete, provenance-rich run."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from web_helpers import complete_run

from lise_web.demo import DemoExtractor, DemoFalsifier, _load_corpus, _run_demo
from lise_web.services import WebServices


def test_demo_data_has_eight_labeled_papers() -> None:
    data = _load_corpus()
    assert len(data["papers"]) == 8
    assert all(paper["local_id"].startswith("demo-") for paper in data["papers"])
    assert all("doi" not in paper and "pmid" not in paper for paper in data["papers"])
    assert sum(1 for paper in data["papers"] if paper["is_retracted"]) == 1
    assert sum(1 for paper in data["papers"] if paper["year"] < data["year_from"]) == 1
    assert any(paper["contexts"] for paper in data["papers"])


def test_demo_data_quotes_are_exact_substrings() -> None:
    data = _load_corpus()
    for paper in data["papers"]:
        for claim in paper["claims"]:
            assert claim["quote"] in paper["artifact"], paper["local_id"]
        for context in paper["contexts"]:
            assert context["quote"] in paper["artifact"], paper["local_id"]


def test_demo_question_mentions_mouse_to_human_transfer() -> None:
    question = _load_corpus()["question"].lower()
    assert "mouse" in question
    assert "human" in question
    assert "dose" in question


def test_demo_services_seed_papers_and_topic(demo_services: WebServices) -> None:
    assert demo_services.demo is True
    assert len(demo_services.demo_paper_ids) == 8
    assert demo_services.store.corpus().get_topic(demo_services.demo_topic_id) is not None
    for paper_id in demo_services.demo_paper_ids:
        paper = demo_services.store.corpus().get(paper_id)
        assert paper is not None and paper.kind == "paper"


def test_demo_run_has_matrix_pairs_contexts_and_falsification(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    run_id, summary = complete_run(demo_client, demo_services)
    assert summary["status"] == "completed"
    matrix = demo_client.get(f"/api/runs/{run_id}/matrix").json()
    assert matrix["summary"]["pairs"] >= 2
    assert matrix["summary"]["contradiction"] >= 1
    assert demo_client.get(f"/api/runs/{run_id}/contexts").json()["contexts"]
    assert demo_client.get(f"/api/runs/{run_id}/falsification").json()["available"] is True
    assert demo_client.get(f"/api/runs/{run_id}/prisma").json()["rows"]


def test_demo_extractor_refuses_unseen_quotes(demo_services: WebServices) -> None:
    from lise.extractor import ExtractionPrompt

    prompt = ExtractionPrompt(
        paper_id="demo-unknown",
        artifact_sha256="0" * 64,
        prompt_version="demo",
        schema_sha256="demo",
        text="A short text the model did not quote.",
        messages=(),
        response_format={},
    )
    extractor = DemoExtractor({"demo-unknown": {"claims": [{"quote": "not in prompt"}]}})
    try:
        extractor.complete(prompt)
    except ValueError:
        pass
    else:
        raise AssertionError("the demo extractor must refuse a quote outside the prompt")


def test_demo_falsifier_returns_valid_json() -> None:
    from lise.extractor import ExtractionPrompt

    prompt = ExtractionPrompt(
        paper_id="",
        artifact_sha256="",
        prompt_version="demo",
        schema_sha256="demo",
        text="claims",
        messages=(),
        response_format={},
    )
    raw = DemoFalsifier().complete(prompt)
    body = json.loads(raw.raw_json)
    assert set(body) == {"counterexamples", "limitation", "test"}
    assert body["counterexamples"][0]["index"] == 0
    assert body["limitation"] is None


def test_demo_refuses_to_reset_a_non_demo_directory(tmp_path: Path) -> None:
    """The reset must never point at .git or .venv just because they are dotted."""
    for name in (".git", ".venv", "src"):
        with pytest.raises(ValueError, match="must contain 'demo'"):
            _run_demo(
                host="127.0.0.1",
                port=0,
                workdir=str(tmp_path / name),
                no_browser=True,
                reset=True,
            )


def test_demo_workdir_is_isolated(demo_services: WebServices) -> None:
    assert demo_services.artifacts.root.is_dir()
    topic = demo_services.store.corpus().get_topic(demo_services.demo_topic_id)
    assert topic is not None and topic["id"] == demo_services.demo_topic_id
