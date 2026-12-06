"""CLI: the plan is printable, a stored run replays without an extractor."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from helpers import FakeExtractor, make_paper

from lise.artifacts import FileArtifactStore
from lise.kernel import SqliteKernel
from lise_lake.retriever import LakeRetriever
from lise_lake.store import LakeStore
from lise_swarm.cli import main
from lise_swarm.engine import ResearchSwarm
from lise_swarm.models import ResearchQuery


def test_plan_command_prints_the_plan(capsys) -> None:
    assert main(["plan", "--question", "Does ketogenic diet reduce tumour volume?"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["domain"] == "biomed"
    assert "tumour" in payload["terms"]


def test_replay_command_reads_a_manifest(tmp_path: Path, capsys) -> None:
    db = tmp_path / "swarm.db"
    artifacts_root = tmp_path / "artifacts"
    artifacts = FileArtifactStore(artifacts_root)
    lake = LakeStore(tmp_path / "lake.db")
    lake.upsert_works(
        [
            {
                "work_id": "W1",
                "doi": "10.1000/cli",
                "title": "ketogenic diet tumour study",
                "abstract": "ketogenic diet tumour study",
                "year": 2020,
            }
        ]
    )
    with SqliteKernel(db) as kernel:
        make_paper(
            kernel,
            artifacts,
            doi="10.1000/cli",
            text="Results: ketogenic diet reduced tumour volume.\n",
        )
        swarm = ResearchSwarm(
            kernel,
            artifacts,
            extractor=FakeExtractor(),
            retriever=LakeRetriever(lake),
            session_id="s1",
        )
        result = asyncio.run(swarm.run(ResearchQuery("ketogenic diet tumour")))
    lake.close()
    assert (
        main(
            [
                "replay",
                "--db",
                str(db),
                "--run-id",
                result.run_id,
            ]
        )
        == 0
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["run_id"] == result.run_id
    assert payload["manifest_sha256"] == result.manifest_sha256
    assert payload["spend_summary"]["extractor_calls"] == 1


class _FakeCompletionTransport:
    """An HTTP transport that answers a chat completion without a socket."""

    def __init__(self) -> None:
        self.calls = 0

    def post(self, url, *, headers, body, timeout):
        import json as _json

        self.calls += 1
        payload = _json.loads(body)
        messages = payload["messages"]
        user = str(messages[-1]["content"])
        lines = [line.strip() for line in user.splitlines() if line.strip()]
        quote = lines[-1] if lines else ""
        content = _json.dumps(
            {
                "claims": [
                    {
                        "text": "The diet reduced tumour volume",
                        "quote": quote,
                        "locator": "Results",
                        "facets": {
                            "system": "mouse, C57BL/6",
                            "intervention": "ketogenic diet",
                            "outcome": "tumour volume",
                            "outcome_class": "tumor_burden",
                            "direction": "decrease",
                            "study_type": "in_vivo",
                        },
                    }
                ]
            }
        )
        answer = {
            "choices": [{"message": {"content": content}}],
            "model": "fake/model",
            "usage": {"prompt_tokens": 7, "completion_tokens": 3},
        }
        return 200, {}, _json.dumps(answer).encode("utf-8")


def test_the_run_command_drives_a_live_client_and_replays(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """Gate 3: CLI + live client + ontology.db -> manifest -> replay."""
    from lise_ontology.builder import build_ontology

    terms = tmp_path / "terms.json"
    terms.write_text(
        json.dumps(
            {
                "ontology": "tst",
                "terms": [
                    {
                        "curie": "TST:1",
                        "label": "tumour",
                        "synonyms": ["tumor"],
                        "ontology": "TST",
                        "entity_type": "phenotype",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    ontology_db = tmp_path / "ontology.db"
    build_ontology([terms], ontology_db)

    lake = LakeStore(tmp_path / "lake.db")
    lake.upsert_works(
        [
            {
                "work_id": "W1",
                "doi": "10.1000/cli-live",
                "title": "ketogenic diet tumour study",
                "abstract": "The ketogenic diet reduced tumour volume.",
                "year": 2020,
                "is_oa": True,
                "license": "cc-by",
            }
        ]
    )
    transport = _FakeCompletionTransport()
    monkeypatch.setenv("LISE_TEST_KEY", "test-key")
    monkeypatch.delenv("LISE_LLM_API_KEY", raising=False)
    monkeypatch.setattr("lise.llm.UrllibTransport", lambda: transport)

    db = tmp_path / "swarm.db"
    argv = [
        "run",
        "--db",
        str(db),
        "--lake",
        str(tmp_path / "lake.db"),
        "--artifacts",
        str(tmp_path / "artifacts"),
        "--question",
        "ketogenic diet tumour",
        "--model",
        "fake/model",
        "--base-url",
        "https://example.test/v1",
        "--llm-cache",
        str(tmp_path / "llm-cache.db"),
        "--ontology",
        str(ontology_db),
        "--api-key-env",
        "LISE_TEST_KEY",
        "--fulltext-root",
        str(tmp_path / "bodies"),
        "--reasoning-effort",
        "low",
        "--timeout",
        "30",
    ]
    assert main(argv) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["run_id"]
    assert len(payload["manifest_sha256"]) == 64
    assert payload["spend_summary"]["extractor_calls"] == 1
    assert transport.calls >= 1
    # The ontology reaches the plan: the term is grounded to a CURIE.
    assert any(str(curie).startswith("TST:") for curie in payload["plan"]["entities"])

    assert main(["replay", "--db", str(db), "--run-id", payload["run_id"]]) == 0
    replayed = json.loads(capsys.readouterr().out)
    assert replayed["manifest_sha256"] == payload["manifest_sha256"]
    assert replayed["run_id"] == payload["run_id"]
    lake.close()


def test_a_model_without_a_key_is_a_clear_refusal(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("LISE_LLM_API_KEY", raising=False)
    code = main(
        [
            "run",
            "--db",
            str(tmp_path / "db.sqlite"),
            "--question",
            "ketogenic diet tumour",
            "--model",
            "fake/model",
        ]
    )
    assert code == 2
