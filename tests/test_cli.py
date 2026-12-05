"""Tests for the lise command-line interface on a real SQLite database."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lise import __version__
from lise.artifacts import FileArtifactStore
from lise.cli import main
from lise.extractor import RawExtraction
from lise.kernel import SCHEMA_VERSION, SqliteKernel
from lise.models import PROMPT_FACET_KEYS, Claim, EntityNode, Paper, ValidationError
from lise.service import (
    add_evidence,
    attach_claim,
    attach_entity,
    attach_paper,
    create_hypothesis,
    update_hypothesis,
)
from lise.store import SqliteCorpusStore
from lise.topics import create_topic, set_session_topic


def _paper(title: str = "Study", pmid: str = "1") -> Paper:
    """A valid paper for the tests."""
    return Paper(title=title, authors=("Ada",), year=2024, pmid=pmid)


def _claim(paper_id: str, facets: dict[str, str] | None = None) -> Claim:
    """A valid claim quoting the first sentence of a source."""
    quote = "The result is clear."
    return Claim(
        text=quote,
        paper_id=paper_id,
        locator="p. 1",
        quote=quote,
        quote_offsets=(0, len(quote)),
        facets=facets,
    )


def test_init_prints_version(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "cli.db"
    assert main(["init", "--db", str(db)]) == 0
    out = capsys.readouterr().out
    assert f"lise {__version__}: {db} (schema v{SCHEMA_VERSION})" in out


def test_topics_prints_topic_and_counts(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "cli.db"
    with SqliteKernel(db) as kernel:
        topic = create_topic(kernel, "My topic", "Question?")
        set_session_topic(kernel, "s1", topic.id)
        paper_id = attach_paper(kernel, _paper(), session_id="s1", topic_id=topic.id)
        attach_claim(
            kernel, _claim(paper_id), session_id="s1", topic_id=topic.id, require_artifact=False
        )
        attach_entity(
            kernel, EntityNode(type="gene", label="TP53"), session_id="s1", topic_id=topic.id
        )
    assert main(["topics", "--db", str(db)]) == 0
    out = capsys.readouterr().out
    assert topic.id[:12] in out
    assert "My topic" in out
    assert "papers=1" in out
    assert "claims=1" in out
    assert "entities=1" in out


def test_topics_empty_database(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "cli.db"
    with SqliteKernel(db):
        pass
    assert main(["topics", "--db", str(db)]) == 0
    assert capsys.readouterr().out.strip() == "no topics yet"


def test_list_prints_rows_and_empty(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "cli.db"
    with SqliteKernel(db):
        pass
    assert main(["list", "--db", str(db)]) == 0
    assert capsys.readouterr().out.strip() == "no entities"

    with SqliteKernel(db) as kernel:
        paper_id = attach_paper(kernel, _paper(), session_id="s1")
    assert main(["list", "--db", str(db), "--session", "s1"]) == 0
    out = capsys.readouterr().out
    assert "paper" in out
    assert paper_id[:12] in out
    assert "Study" in out


def test_list_walks_backwards_with_before_id(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "cli.db"
    with SqliteKernel(db) as kernel:
        older_id = attach_paper(kernel, _paper("Older", pmid="1"), session_id="s1")
        newer_id = attach_paper(kernel, _paper("Newer", pmid="2"), session_id="s1")
    assert (
        main(["list", "--db", str(db), "--session", "s1", "--limit", "1", "--before-id", newer_id])
        == 0
    )
    out = capsys.readouterr().out
    assert older_id[:12] in out
    assert "Newer" not in out


def test_list_filters_by_published_before(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "cli.db"
    with SqliteKernel(db) as kernel:
        attach_paper(
            kernel,
            Paper(title="Old", authors=("Ada",), year=2020, pmid="1", published_at="2019-01-01"),
            session_id="s1",
        )
        attach_paper(
            kernel,
            Paper(title="New", authors=("Ada",), year=2022, pmid="2", published_at="2022-01-01"),
            session_id="s1",
        )
    assert (
        main(["list", "--db", str(db), "--session", "s1", "--published-before", "2020-01-01"]) == 0
    )
    out = capsys.readouterr().out
    assert "Old" in out
    assert "New" not in out


def test_list_refuses_offset_and_before_id_together(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "cli.db"
    with SqliteKernel(db):
        pass
    with pytest.raises(SystemExit):
        main(["list", "--db", str(db), "--offset", "1", "--before-id", "any-id"])


def test_show_prints_json_with_links(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "cli.db"
    with SqliteKernel(db) as kernel:
        paper_id = attach_paper(kernel, _paper(), session_id="s1")
        claim_id = attach_claim(kernel, _claim(paper_id), session_id="s1", require_artifact=False)
    assert main(["show", "--db", str(db), claim_id]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["id"] == claim_id
    assert report["kind"] == "claim"
    assert report["payload"]["paper_id"] == paper_id
    assert any(link["dst_id"] == paper_id for link in report["links"])

    assert main(["show", "--db", str(db), "nope"]) == 1
    assert "unknown entity: nope" in capsys.readouterr().err


def test_bibtex_out_writes_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "cli.db"
    with SqliteKernel(db) as kernel:
        topic = create_topic(kernel, "T", "Q")
        set_session_topic(kernel, "s1", topic.id)
        attach_paper(kernel, _paper(pmid="77"), session_id="s1", topic_id=topic.id)
    out_path = tmp_path / "refs.bib"
    assert main(["bibtex", "--db", str(db), "--topic", topic.id, "--out", str(out_path)]) == 0
    assert "wrote 1 entries to" in capsys.readouterr().out
    assert "@article{pmid77," in out_path.read_text(encoding="utf-8")

    assert main(["bibtex", "--db", str(db), "--session", "missing"]) == 1
    assert "no papers in scope" in capsys.readouterr().err


def test_bibtex_limit_writes_one_entry(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "cli.db"
    with SqliteKernel(db) as kernel:
        topic = create_topic(kernel, "T", "Q")
        attach_paper(kernel, _paper(title="First", pmid="1"), session_id="s1", topic_id=topic.id)
        attach_paper(kernel, _paper(title="Second", pmid="2"), session_id="s1", topic_id=topic.id)
    out_path = tmp_path / "limited.bib"
    assert (
        main(
            ["bibtex", "--db", str(db), "--topic", topic.id, "--limit", "1", "--out", str(out_path)]
        )
        == 0
    )
    assert "wrote 1 entries to" in capsys.readouterr().out
    assert out_path.read_text(encoding="utf-8").count("@article{") == 1


def test_audit_prints_row(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "cli.db"
    with SqliteKernel(db) as kernel:
        kernel.add_audit("agent", "test.action", None, "did something")
    assert main(["audit", "--db", str(db)]) == 0
    out = capsys.readouterr().out
    assert "test.action" in out
    assert "did something" in out


def test_check_returns_one_without_evidence(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "cli.db"
    with SqliteKernel(db) as kernel:
        hypothesis_id = create_hypothesis(kernel, "A hypothesis", session_id="s1")
    assert main(["check", "--db", str(db), hypothesis_id]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is False


def test_check_returns_zero_with_supported_chain(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "cli.db"
    artifacts = tmp_path / "artifacts"
    with SqliteKernel(db) as kernel:
        store = FileArtifactStore(artifacts)
        paper_id = attach_paper(
            kernel,
            _paper(),
            session_id="s1",
            artifact_store=store,
            artifact_text="The result is clear. More words follow.",
        )
        claim_id = attach_claim(kernel, _claim(paper_id), session_id="s1", artifact_store=store)
        hypothesis_id = create_hypothesis(kernel, "A hypothesis", session_id="s1")
        add_evidence(
            kernel,
            hypothesis_id,
            claim_id,
            relation="supports",
            session_id="s1",
            justification="the claim supports the hypothesis",
        )
        update_hypothesis(kernel, hypothesis_id, status="supported", session_id="s1")
    assert main(["check", "--db", str(db), "--artifacts", str(artifacts), hypothesis_id]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is True


def test_check_unknown_hypothesis_returns_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "cli.db"
    with SqliteKernel(db):
        pass
    assert main(["check", "--db", str(db), "nope"]) == 1
    assert "unknown hypothesis: nope" in capsys.readouterr().err


def test_check_accepts_require_edge_provenance(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "cli.db"
    with SqliteKernel(db) as kernel:
        hypothesis_id = create_hypothesis(kernel, "H", session_id="s1")

    assert main(["check", "--db", str(db), hypothesis_id]) == 1
    assert "the hypothesis cites no evidence" in json.loads(capsys.readouterr().out)["problems"]
    assert main(["check", "--db", str(db), "--require-edge-provenance", hypothesis_id]) == 1
    assert "the hypothesis cites no evidence" in json.loads(capsys.readouterr().out)["problems"]


def test_check_refuses_a_metadata_only_chain_unless_it_reads_an_inherited_corpus(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "cli.db"
    with SqliteKernel(db) as kernel:
        paper_id = attach_paper(kernel, _paper(), session_id="s1")
        claim_id = attach_claim(kernel, _claim(paper_id), session_id="s1", require_artifact=False)
        hypothesis_id = create_hypothesis(kernel, "H", session_id="s1")
        add_evidence(
            kernel,
            hypothesis_id,
            claim_id,
            session_id="s1",
            justification="the claim supports the hypothesis",
        )

    # A quote that was never read against a text is not evidence; reading an
    # inherited corpus is the explicit, named relaxation.
    assert main(["check", "--db", str(db), hypothesis_id]) == 1
    report = json.loads(capsys.readouterr().out)
    assert any("without an artifact" in problem for problem in report["problems"])
    assert main(["check", "--db", str(db), "--no-require-artifacts", hypothesis_id]) == 0


def test_list_shows_an_entity_label(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "cli.db"
    with SqliteKernel(db) as kernel:
        attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    assert main(["list", "--db", str(db), "--kind", "entity", "--session", "s1"]) == 0
    assert "TP53" in capsys.readouterr().out


def test_extract_cli_imports_a_batch(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "cli.db"
    artifacts = tmp_path / "artifacts"
    with SqliteKernel(db) as kernel:
        paper_id = attach_paper(
            kernel,
            _paper(),
            session_id="s1",
            artifact_store=FileArtifactStore(artifacts),
            artifact_text="The result is clear. More words follow.",
        )
    batch_path = tmp_path / "batch.json"
    batch_path.write_text(
        json.dumps(
            {
                "version": 1,
                "session_id": "s1",
                "claims": [
                    {
                        "text": "The result is clear.",
                        "paper_id": paper_id,
                        "locator": "p. 1",
                        "quote": "The result is clear.",
                        "quote_offsets": [0, 20],
                    }
                ],
                "entities": [{"type": "concept", "label": "result", "source": "extractor"}],
                "mentions": [{"claim": 0, "entity": 0}],
            }
        ),
        encoding="utf-8",
    )
    assert (
        main(
            ["extract", "--db", str(db), "--input", str(batch_path), "--artifacts", str(artifacts)]
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    assert report["mentions_written"] == 1
    assert len(report["claims"]) == 1


def test_extract_cli_refuses_malformed_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "cli.db"
    with SqliteKernel(db):
        pass
    batch_path = tmp_path / "batch.json"
    batch_path.write_text("{", encoding="utf-8")
    assert main(["extract", "--db", str(db), "--input", str(batch_path)]) == 1
    assert "extract:" in capsys.readouterr().err


def test_mentions_cli_scans_a_session(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "cli.db"
    with SqliteKernel(db) as kernel:
        paper_id = attach_paper(kernel, _paper(), session_id="s1")
        attach_claim(kernel, _claim(paper_id), session_id="s1", require_artifact=False)
        attach_entity(kernel, EntityNode(type="concept", label="result"), session_id="s1")
    assert main(["mentions", "--db", str(db), "--session", "s1"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["mentions_written"] == 1
    assert report["claims_scanned"] == 1


def test_extract_claims_cli_writes_a_manifest_before_the_claims(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "cli.db"
    artifacts_dir = tmp_path / "artifacts"
    text = "ROCK inhibition raised phagocytosis in RPE cells."
    quote = "ROCK inhibition raised phagocytosis"
    with SqliteKernel(db) as kernel:
        paper_id = attach_paper(
            kernel,
            _paper(),
            session_id="s1",
            artifact_store=FileArtifactStore(artifacts_dir),
            artifact_text=text,
        )

    class FakeClient:
        def __init__(self) -> None:
            self.prompts: list[str] = []

        def complete(self, prompt: object) -> RawExtraction:
            self.prompts.append(str(getattr(prompt, "text", "")))
            return RawExtraction(
                raw_json=json.dumps(
                    {
                        "claims": [
                            {
                                "text": "ROCK inhibition raises phagocytosis",
                                "quote": quote,
                                "locator": "p. 1",
                                "facets": {
                                    "system": "RPE cells",
                                    "intervention": "ROCK inhibition",
                                    "outcome": "phagocytosis",
                                    "outcome_class": "immune_response",
                                    "direction": "increase",
                                    "study_type": "in_vitro",
                                },
                            }
                        ]
                    }
                ),
                model="fake-model",
                prompt_tokens=13,
                completion_tokens=7,
                response_sha256="response-digest",
            )

    fake = FakeClient()
    monkeypatch.setattr("lise.cli._build_llm_client", lambda args, cache: fake)
    assert (
        main(
            [
                "extract-claims",
                "--db",
                str(db),
                "--paper",
                paper_id,
                "--session",
                "s1",
                "--run-id",
                "run-cli-1",
                "--model",
                "fake-model",
                "--artifacts",
                str(artifacts_dir),
                "--cache",
                str(tmp_path / "llm-cache.db"),
            ]
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    assert report["run_id"] == "run-cli-1"
    assert report["paper_id"] == paper_id
    assert report["model"] == "fake-model"
    assert report["prompt_tokens"] == 13
    assert report["completion_tokens"] == 7
    assert report["cached"] is False
    assert len(report["claims"]) == 1
    claim_id = report["claims"][0]
    assert quote in fake.prompts[0]

    with SqliteKernel(db) as kernel:
        claim = kernel.corpus().get(claim_id)
        run = kernel.get_run("run-cli-1")
    assert claim is not None and claim.kind == "claim"
    assert run is not None
    assert run["payload"]["paper_id"] == paper_id
    assert run["payload"]["prompt_tokens"] == 13
    assert run["payload"]["completion_tokens"] == 7
    assert run["payload"]["cached"] is False
    assert run["payload"]["response_sha256"] == "response-digest"
    assert run["prompt_version"] == report["prompt_version"]


def test_extract_claims_out_writes_a_loadable_batch(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from lise.extract import apply_extract_batch, load_extract_batch

    db = tmp_path / "cli.db"
    artifacts_dir = tmp_path / "artifacts"
    out = tmp_path / "batch.json"
    text = "ROCK inhibition raised phagocytosis in RPE cells."
    quote = "ROCK inhibition raised phagocytosis"
    with SqliteKernel(db) as kernel:
        paper_id = attach_paper(
            kernel,
            _paper(),
            session_id="s1",
            artifact_store=FileArtifactStore(artifacts_dir),
            artifact_text=text,
        )

    class FakeClient:
        def complete(self, prompt: object) -> RawExtraction:
            return RawExtraction(
                raw_json=json.dumps(
                    {
                        "claims": [
                            {
                                "text": "ROCK raises phagocytosis",
                                "quote": quote,
                                "locator": "p. 1",
                                "facets": {
                                    "system": "RPE cells",
                                    "intervention": "ROCK inhibition",
                                    "outcome": "phagocytosis",
                                    "outcome_class": "immune_response",
                                    "direction": "increase",
                                    "study_type": "in_vitro",
                                },
                            }
                        ]
                    }
                ),
                model="fake-model",
                prompt_tokens=13,
                completion_tokens=7,
                response_sha256="response-digest",
            )

    monkeypatch.setattr("lise.cli._build_llm_client", lambda args, cache: FakeClient())

    code = main(
        [
            "extract-claims",
            "--db",
            str(db),
            "--paper",
            paper_id,
            "--session",
            "s1",
            "--run-id",
            "run-cli-out",
            "--model",
            "fake-model",
            "--artifacts",
            str(artifacts_dir),
            "--cache",
            str(tmp_path / "llm-cache.db"),
            "--out",
            str(out),
        ]
    )

    assert code == 0
    assert json.loads(capsys.readouterr().out)["run_id"] == "run-cli-out"
    batch = load_extract_batch(out)
    assert len(batch.claims) == 1
    assert out.read_text(encoding="utf-8") == json.dumps(
        batch.as_dict(), ensure_ascii=False, indent=2, sort_keys=True
    )
    with SqliteKernel(db) as replay:
        report = apply_extract_batch(replay, batch, artifact_store=FileArtifactStore(artifacts_dir))
    assert len(report.claims) == 1


def test_extract_claims_config_reads_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from argparse import Namespace

    from lise.cli import _llm_config

    monkeypatch.setenv("LISE_LLM_MODEL", "env-model")
    monkeypatch.setenv("LISE_LLM_BASE_URL", "https://env.example.com/v1")
    monkeypatch.setenv("LISE_LLM_API_KEY", "env-key")

    config = _llm_config(Namespace(model=None, base_url=None))

    assert config.model == "env-model"
    assert config.base_url == "https://env.example.com/v1"
    assert config.api_key == "env-key"

    monkeypatch.delenv("LISE_LLM_MODEL")
    with pytest.raises(ValidationError, match="model is required"):
        _llm_config(Namespace(model=None, base_url=None))


def test_extract_claims_config_takes_the_timeout_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from argparse import Namespace

    from lise.cli import _llm_config

    monkeypatch.setenv("LISE_LLM_MODEL", "env-model")
    assert _llm_config(Namespace(model=None, base_url=None, timeout=300.0)).timeout == 300.0
    # A caller that does not pass the flag keeps the documented default.
    assert _llm_config(Namespace(model=None, base_url=None)).timeout == 60.0


def test_extract_claims_config_takes_the_reasoning_effort(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from argparse import Namespace

    from lise.cli import _llm_config

    monkeypatch.setenv("LISE_LLM_MODEL", "env-model")
    assert (
        _llm_config(Namespace(model=None, base_url=None, reasoning_effort="low")).reasoning_effort
        == "low"
    )
    monkeypatch.setenv("LISE_LLM_REASONING_EFFORT", "medium")
    assert _llm_config(Namespace(model=None, base_url=None)).reasoning_effort == "medium"
    # The flag wins over the environment, the way the other settings do.
    assert (
        _llm_config(Namespace(model=None, base_url=None, reasoning_effort="max")).reasoning_effort
        == "max"
    )


def test_extract_claims_unknown_paper_returns_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "cli.db"
    with SqliteKernel(db):
        pass
    calls: list[object] = []

    def refuse(*args: object) -> None:
        calls.append(args)
        raise AssertionError("the model must not be called for an unknown paper")

    monkeypatch.setattr("lise.cli._build_llm_client", refuse)
    assert (
        main(
            [
                "extract-claims",
                "--db",
                str(db),
                "--paper",
                "nope",
                "--session",
                "s1",
                "--model",
                "m",
            ]
        )
        == 1
    )
    err = capsys.readouterr().err
    assert err.startswith("extract-claims: ")
    assert "unknown paper" in err
    assert calls == []


def test_extract_claims_offline_cache_miss_returns_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "cli.db"
    artifacts_dir = tmp_path / "artifacts"
    with SqliteKernel(db) as kernel:
        paper_id = attach_paper(
            kernel,
            _paper(),
            session_id="s1",
            artifact_store=FileArtifactStore(artifacts_dir),
            artifact_text="ROCK inhibition raised phagocytosis in RPE cells.",
        )
    assert (
        main(
            [
                "extract-claims",
                "--db",
                str(db),
                "--paper",
                paper_id,
                "--session",
                "s1",
                "--model",
                "m",
                "--base-url",
                "https://api.example.com/v1",
                "--artifacts",
                str(artifacts_dir),
                "--cache",
                str(tmp_path / "empty-llm-cache.db"),
                "--offline",
            ]
        )
        == 1
    )
    err = capsys.readouterr().err
    assert err.startswith("extract-claims: ")
    assert "not cached" in err


def test_contradictions_prints_a_contradiction_and_exits_zero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "cli.db"
    facets = {
        "system": "rat",
        "intervention": "ROCK inhibition",
        "outcome": "phagocytosis",
        "study_type": "in_vivo",
    }
    with SqliteKernel(db) as kernel:
        hypothesis_id = create_hypothesis(kernel, "H", session_id="s1")
        for pmid, relation, direction in (
            ("1", "supports", "increase"),
            ("2", "refutes", "decrease"),
        ):
            paper_id = attach_paper(kernel, _paper(pmid=pmid), session_id="s1")
            claim_id = attach_claim(
                kernel,
                _claim(paper_id, {**facets, "direction": direction}),
                session_id="s1",
                require_artifact=False,
            )
            add_evidence(
                kernel,
                hypothesis_id,
                claim_id,
                relation=relation,
                session_id="s1",
                justification="the claim bears on the hypothesis",
            )

    assert main(["contradictions", "--db", str(db), "--hypothesis", hypothesis_id]) == 0
    out = capsys.readouterr().out
    assert "contradiction" in out
    report = json.loads(out)
    assert report["hypothesis_id"] == hypothesis_id
    assert len(report["pairs"]) == 1
    assert report["pairs"][0]["verdict"] == "contradiction"
    assert report["summary"]["contradiction"] == 1


def test_contradictions_unknown_hypothesis_returns_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "cli.db"
    with SqliteKernel(db):
        pass
    assert main(["contradictions", "--db", str(db), "--hypothesis", "nope"]) == 1
    err = capsys.readouterr().err
    assert "contradictions:" in err
    assert "unknown hypothesis" in err


def _score_facets_fixtures(tmp_path: Path) -> tuple[Path, Path]:
    """Write one golden case and a produced batch that matches it exactly."""
    quote = "ROCK inhibition raised phagocytosis in RPE cells."
    facets = {
        "system": "RPE cells",
        "intervention": "ROCK inhibition",
        "outcome": "phagocytosis",
        "outcome_class": "immune_response",
        "direction": "increase",
        "study_type": "in_vitro",
        "sample_size": "24 wells",
        "analysis_scope": "primary",
        "timepoint": "day 20",
    }
    golden = tmp_path / "golden.json"
    golden.write_text(
        json.dumps(
            {
                "version": 1,
                "cases": [
                    {
                        "name": "rock",
                        "paper": f"In this study, {quote} Cells were cultured.",
                        "claims": [{"quote": quote, "facets": facets}],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    batch = tmp_path / "batch.json"
    batch.write_text(
        json.dumps(
            {
                "version": 1,
                "session_id": "s1",
                "claims": [
                    {
                        "text": quote,
                        "paper_id": "paper-1",
                        "locator": "p. 1",
                        "quote": quote,
                        "quote_offsets": [0, len(quote)],
                        "facets": facets,
                    }
                ],
                "entities": [],
                "mentions": [],
            }
        ),
        encoding="utf-8",
    )
    return golden, batch


def test_score_facets_matching_batch_prints_clean_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    golden, batch = _score_facets_fixtures(tmp_path)
    assert (
        main(
            [
                "score-facets",
                "--golden",
                str(golden),
                "--case",
                "rock",
                "--batch",
                str(batch),
            ]
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    assert report["name"] == "rock"
    assert report["claims"] == {"expected": 1, "matched": 1, "missed": 0, "extra": 0, "shared": 0}
    assert set(report["facets"]) == set(PROMPT_FACET_KEYS)
    for counts in report["facets"].values():
        assert counts == {"correct": 1, "wrong": 0, "missed": 0, "extra": 0}


def test_score_facets_accepts_quote_matching_and_sampled_gold_flags(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    golden, batch = _score_facets_fixtures(tmp_path)

    assert (
        main(
            [
                "score-facets",
                "--golden",
                str(golden),
                "--case",
                "rock",
                "--batch",
                str(batch),
                "--match-quotes",
                "contains",
                "--coverage",
                "--no-extra",
            ]
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    assert report["claims"] == {"expected": 1, "matched": 1, "missed": 0, "extra": 0, "shared": 0}


def test_score_facets_unknown_case_returns_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    golden, batch = _score_facets_fixtures(tmp_path)
    assert (
        main(
            [
                "score-facets",
                "--golden",
                str(golden),
                "--case",
                "nope",
                "--batch",
                str(batch),
            ]
        )
        == 1
    )
    err = capsys.readouterr().err
    assert err.startswith("score-facets: ")
    assert "unknown case" in err


def test_score_facets_malformed_batch_returns_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    golden, batch = _score_facets_fixtures(tmp_path)
    batch.write_text("{", encoding="utf-8")
    assert (
        main(
            [
                "score-facets",
                "--golden",
                str(golden),
                "--case",
                "rock",
                "--batch",
                str(batch),
            ]
        )
        == 1
    )
    assert capsys.readouterr().err.startswith("score-facets: ")


def test_score_facets_coverage_charges_a_missed_claim(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    first = "ROCK inhibition raised phagocytosis"
    second = "FMT increased alpha diversity"
    golden = tmp_path / "golden.json"
    golden.write_text(
        json.dumps(
            {
                "version": 1,
                "cases": [
                    {
                        "name": "rock",
                        "paper": f"{first}. {second}.",
                        "claims": [
                            {"quote": first, "facets": {"system": "gut"}},
                            {"quote": second, "facets": {"system": "blood"}},
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    batch = tmp_path / "batch.json"
    batch.write_text(
        json.dumps(
            {
                "version": 1,
                "session_id": "s1",
                "claims": [
                    {
                        "text": first,
                        "paper_id": "paper-1",
                        "locator": "p. 1",
                        "quote": first,
                        "quote_offsets": [0, len(first)],
                        "facets": {"system": "gut"},
                    }
                ],
                "entities": [],
                "mentions": [],
            }
        ),
        encoding="utf-8",
    )

    assert (
        main(["score-facets", "--golden", str(golden), "--case", "rock", "--batch", str(batch)])
        == 0
    )
    plain = json.loads(capsys.readouterr().out)
    assert plain["facets"]["system"]["missed"] == 0

    assert (
        main(
            [
                "score-facets",
                "--golden",
                str(golden),
                "--case",
                "rock",
                "--batch",
                str(batch),
                "--coverage",
            ]
        )
        == 0
    )
    strict = json.loads(capsys.readouterr().out)
    assert strict["facets"]["system"]["missed"] == 1


# --- offline eval reports ---


def _eval_fixture(tmp_path: Path) -> tuple[Path, Path]:
    db = tmp_path / "cli.db"
    artifacts_dir = tmp_path / "artifacts"
    artifacts = FileArtifactStore(artifacts_dir)
    text = "The result is clear. More words follow."
    quote = "The result is clear."
    with SqliteKernel(db) as kernel:
        corpus = SqliteCorpusStore(kernel)
        good = attach_paper(
            kernel,
            Paper(
                title="Good",
                authors=("Ada",),
                year=2024,
                pmid="good",
                retraction_checked_at="2026-01-01T00:00:00Z",
            ),
            session_id="s1",
            topic_id="t1",
            artifact_store=artifacts,
            artifact_text=text,
        )
        bad = attach_paper(
            kernel,
            Paper(title="Bad", authors=("Ada",), year=2024, pmid="bad"),
            session_id="s1",
            topic_id="t1",
            artifact_store=artifacts,
            artifact_text=text,
        )
        good_claim = attach_claim(
            kernel,
            Claim(
                text=quote,
                paper_id=good,
                locator="p. 1",
                quote=quote,
                quote_offsets=(0, len(quote)),
            ),
            session_id="s1",
            topic_id="t1",
            artifact_store=artifacts,
        )
        bad_claim = attach_claim(
            kernel,
            Claim(
                text=quote,
                paper_id=bad,
                locator="p. 1",
                quote=quote,
                quote_offsets=(0, len(quote)),
            ),
            session_id="s1",
            topic_id="t1",
            artifact_store=artifacts,
        )
        good_hypothesis = create_hypothesis(kernel, "good", session_id="s1", topic_id="t1")
        bad_hypothesis = create_hypothesis(kernel, "bad", session_id="s1", topic_id="t1")
        add_evidence(
            kernel,
            good_hypothesis,
            good_claim,
            session_id="s1",
            justification="why",
        )
        add_evidence(
            kernel,
            bad_hypothesis,
            bad_claim,
            session_id="s1",
            justification="why",
        )
        payload = dict(corpus.get(bad).payload)
        payload["is_retracted"] = True
        payload["retraction_checked_at"] = "2026-02-01T00:00:00Z"
        corpus.update_payload(bad, payload)
    return db, artifacts_dir


def test_eval_corpus_prints_fidelity_and_retraction(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db, artifacts_dir = _eval_fixture(tmp_path)

    assert (
        main(
            [
                "eval",
                "corpus",
                "--db",
                str(db),
                "--session",
                "s1",
                "--artifacts",
                str(artifacts_dir),
            ]
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    assert report["mode"] == "corpus"
    assert report["scope"] == {"session": "s1"}
    assert report["fidelity"]["claims"] == 2
    assert report["fidelity"]["verified"]["numerator"] == 1
    assert report["fidelity"]["outcomes"]["retracted_paper"] == 1
    assert report["retraction"]["exposed"] == 1
    assert report["retraction"]["clean"] == 1
    assert report["temporal"] is None


def test_eval_corpus_cutoff_adds_temporal_section(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db, artifacts_dir = _eval_fixture(tmp_path)
    argv = [
        "eval",
        "corpus",
        "--db",
        str(db),
        "--topic",
        "t1",
        "--artifacts",
        str(artifacts_dir),
        "--cutoff",
        "2024-01-01",
    ]

    assert main(argv) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["scope"] == {"topic": "t1"}
    assert report["temporal"]["leakage"]["denominator"] == 2

    assert main([*argv[:-2], "--cutoff", "2024-13-01"]) == 1
    assert capsys.readouterr().err.startswith("eval: ")


def test_eval_corpus_requires_a_scope(tmp_path: Path) -> None:
    db, _ = _eval_fixture(tmp_path)

    with pytest.raises(SystemExit) as exc:
        main(["eval", "corpus", "--db", str(db)])

    assert exc.value.code == 2


def test_eval_refuses_the_dead_json_flag(tmp_path: Path) -> None:
    db, _ = _eval_fixture(tmp_path)

    with pytest.raises(SystemExit) as corpus_exit:
        main(["eval", "corpus", "--db", str(db), "--session", "s1", "--json"])
    with pytest.raises(SystemExit) as arena_exit:
        main(
            [
                "eval",
                "arena",
                "--golden",
                str(tmp_path / "golden.json"),
                "--a",
                str(tmp_path / "batches"),
                "--json",
            ]
        )

    assert corpus_exit.value.code == 2
    assert arena_exit.value.code == 2


def _eval_batch(directory: Path, case: str, second: bool) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    first = "The result is clear."
    claims = [
        {
            "text": first,
            "paper_id": "paper-1",
            "locator": "p. 1",
            "quote": first,
            "quote_offsets": [0, len(first)],
            "facets": {"system": "gut", "direction": "increase"},
        }
    ]
    if second:
        claims.append(
            {
                "text": "FMT increased alpha diversity",
                "paper_id": "paper-1",
                "locator": "p. 2",
                "quote": "FMT increased alpha diversity",
                "quote_offsets": [0, 29],
                "facets": {"system": "blood"},
            }
        )
    (directory / f"{case}.json").write_text(
        json.dumps(
            {
                "version": 1,
                "session_id": "s1",
                "claims": claims,
                "entities": [],
                "mentions": [],
                "run_id": f"run-{case}",
            }
        ),
        encoding="utf-8",
    )


def test_eval_arena_prints_a_pair_with_a_winner(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    golden = tmp_path / "golden.json"
    golden.write_text(
        json.dumps(
            {
                "version": 1,
                "cases": [
                    {
                        "name": "rock",
                        "paper": "The result is clear. FMT increased alpha diversity.",
                        "claims": [
                            {
                                "quote": "The result is clear.",
                                "facets": {"system": "gut", "direction": "increase"},
                            },
                            {
                                "quote": "FMT increased alpha diversity",
                                "facets": {"system": "blood"},
                            },
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    dir_a = tmp_path / "a"
    dir_b = tmp_path / "b"
    _eval_batch(dir_a, "rock", second=True)
    _eval_batch(dir_b, "rock", second=False)

    assert (
        main(
            [
                "eval",
                "arena",
                "--golden",
                str(golden),
                "--a",
                str(dir_a),
                "--b",
                str(dir_b),
            ]
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    (pair,) = report["pairs"]
    assert report["cases"] == ["rock"]
    assert pair["wins"]["a"] == 1
    assert pair["micro"]["winner"] == "a"
    assert report["runs"]["a"]["meta"]["run_id"] == "run-rock"


@pytest.mark.parametrize(
    "base",
    [
        ["ingest", "--db", "lise.db", "--id", "pmid:1", "--session", "s1"],
        ["ingest-pmc", "--db", "lise.db", "--limit", "1"],
        ["hydrate", "--db", "lise.db", "--resume", "r1"],
        ["fetch-supplements", "--db", "lise.db", "--all"],
    ],
    ids=["ingest", "ingest-pmc", "hydrate", "fetch-supplements"],
)
def test_licence_gate_parsers_take_allow_unknown_license(base: list[str]) -> None:
    """Every command that builds a licence gate accepts the same flag."""
    from lise.cli import build_parser

    parser = build_parser()
    assert parser.parse_args(base).allow_unknown_license is False
    assert parser.parse_args([*base, "--allow-unknown-license"]).allow_unknown_license is True


def test_hydrate_helpers_pass_unknown_license_to_both_doors() -> None:
    """The hydrate policy helpers read the flag through argparse.Namespace."""
    from argparse import Namespace

    from lise.cli import _hydrate_pmc, _hydrate_policy

    args = Namespace(
        allow_non_commercial=False,
        allow_unknown_license=True,
        no_full_text=True,
        no_retraction_check=True,
    )
    assert _hydrate_policy(args).allow_unknown_license is True
    assert _hydrate_pmc(None, args, None, None)._policy.allow_unknown is True


def test_find_prints_ranked_claims(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "cli.db"
    with SqliteKernel(db) as kernel:
        paper_id = attach_paper(kernel, _paper(), session_id="s1")
        claim_id = attach_claim(kernel, _claim(paper_id), session_id="s1", require_artifact=False)
    assert main(["find", "--db", str(db), "--query", "result", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert [row["id"] for row in report] == [claim_id]
    assert report[0]["kind"] == "claim"
    assert report[0]["paper_id"] == paper_id


def test_find_papers_by_title(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "cli.db"
    with SqliteKernel(db) as kernel:
        paper_id = attach_paper(kernel, _paper(title="Glucose metabolism"), session_id="s1")
    assert main(["find", "--db", str(db), "--query", "glucose", "--kind", "paper", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert [(row["id"], row["title"]) for row in report] == [(paper_id, "Glucose metabolism")]


def test_find_prints_one_line_per_hit(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "cli.db"
    with SqliteKernel(db) as kernel:
        paper_id = attach_paper(kernel, _paper(), session_id="s1")
        attach_claim(kernel, _claim(paper_id), session_id="s1", require_artifact=False)
    assert main(["find", "--db", str(db), "--query", "result"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("1. ") and "The result is clear." in out


def _ontology(tmp_path: Path) -> Path:
    path = tmp_path / "terms.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "terms": [
                    {
                        "name": "HDL-cholesterol",
                        "curie": "CHEBI:39025",
                        "label": "high-density lipoprotein",
                        "ontology": "chebi",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return path


def test_ground_dry_run_writes_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "cli.db"
    with SqliteKernel(db) as kernel:
        entity_id, _ = attach_entity(
            kernel, EntityNode(type="concept", label="HDL-cholesterol"), session_id="s1"
        )
    ontology = _ontology(tmp_path)

    assert (
        main(
            ["ground", "--db", str(db), "--ontology", str(ontology), "--session", "s1", "--dry-run"]
        )
        == 0
    )

    report = json.loads(capsys.readouterr().out)
    assert report["counts"]["would_ground"] == 1
    with SqliteKernel(db) as kernel:
        assert not kernel.corpus().get(entity_id).payload.get("curie")


def test_ground_applies_the_curie(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "cli.db"
    with SqliteKernel(db) as kernel:
        entity_id, _ = attach_entity(
            kernel, EntityNode(type="concept", label="HDL-cholesterol"), session_id="s1"
        )
    ontology = _ontology(tmp_path)

    assert main(["ground", "--db", str(db), "--ontology", str(ontology), "--session", "s1"]) == 0

    report = json.loads(capsys.readouterr().out)
    assert report["counts"]["grounded"] == 1
    assert report["rows"][0]["curie"] == "CHEBI:39025"
    with SqliteKernel(db) as kernel:
        assert kernel.corpus().get(entity_id).payload["curie"] == "CHEBI:39025"


def test_deltas_scans_the_corpus_without_a_hypothesis(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "cli.db"
    facets = {
        "system": "rat",
        "intervention": "ROCK inhibition",
        "outcome": "phagocytosis",
        "study_type": "in_vivo",
        "outcome_class": "immune_response",
    }
    with SqliteKernel(db) as kernel:
        for pmid, direction in (("1", "increase"), ("2", "decrease")):
            paper_id = attach_paper(kernel, _paper(pmid=pmid), session_id="s1")
            attach_claim(
                kernel,
                _claim(paper_id, {**facets, "direction": direction}),
                session_id="s1",
                require_artifact=False,
            )

    assert main(["deltas", "--db", str(db), "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["summary"]["contradiction"] == 1
    assert len(report["pairs"]) == 1

    assert main(["deltas", "--db", str(db), "--format", "table"]) == 0
    assert "contradiction" in capsys.readouterr().out
